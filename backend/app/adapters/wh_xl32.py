"""WH-XL-32 V10.4. Read-only, experimentally characterized register map."""

import asyncio
import logging
import math
import struct
from collections import deque
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep

from serial.tools import list_ports

from app.adapters.base import DeviceAdapter, DeviceInformation, DeviceReading, DeviceStatus
from app.adapters.cadence import SessionCadence
from app.adapters.transports import (
    SerialTransport,
    SerialTransportConfiguration,
    SerialTransportError,
    serial_io,
)


def crc16(data: bytes) -> bytes:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc.to_bytes(2, "little")


def address(channel: int) -> int:
    if not 1 <= channel <= 32:
        raise ValueError("Canal fora de 1–32")
    return 18 + 20 * (channel - 1)


def request(unit: int, start: int, count: int) -> bytes:
    if not 1 <= unit <= 247 or not 1 <= count <= 125:
        raise ValueError("Endereço ou quantidade Modbus inválidos")
    body = struct.pack(">BBHH", unit, 3, start, count)
    return body + crc16(body)


def response(frame: bytes, unit: int, count: int) -> bytes:
    if len(frame) < 5 or frame[0] != unit:
        raise ValueError("Resposta Modbus truncada ou endereço incorreto")
    if crc16(frame[:-2]) != frame[-2:]:
        raise ValueError("CRC Modbus inválido")
    if frame[1] == 0x83 and len(frame) == 5:
        raise ValueError(f"Exceção Modbus {frame[2]:02x}")
    if frame[1:3] != bytes([3, 2 * count]) or len(frame) != 5 + 2 * count:
        raise ValueError("Função, tamanho ou byte count Modbus inesperado")
    return frame[3:-2]


def temperature(raw: bytes) -> tuple[float | None, str]:
    if raw == bytes.fromhex("4f8047c3"):
        return None, "open_sensor"
    (value,) = struct.unpack(">f", raw[2:] + raw[:2])
    if not math.isfinite(value) or not -270 <= value <= 1800:
        return None, "invalid"
    return value, "good"


class WhXl32Adapter(SessionCadence, DeviceAdapter):
    expected_interval_seconds = 1.0

    def __init__(
        self, port, baud_rate=19200, unit=1, *, grouped=False, serial_factory=None, usb=None
    ):
        if not port:
            raise ValueError("Associe a porta do WH-XL-32 antes de conectar")
        self.usb = usb or {}
        self.port = port
        self.unit = unit
        self.grouped = grouped
        self.transport = SerialTransport(
            SerialTransportConfiguration(port, baud_rate or 19200, 8, "N", 1, 2, 0.02),
            serial_factory,
        )
        self.silence = max(0.002, 3.5 * 11 / (baud_rate or 19200))
        self.connection_state = "disconnected"
        self.recovery_status = {}
        self.scans = self.complete_scans = self.failed_scans = self.successful_queries = 0
        self.partial_scans = 0
        self.timeouts = self.crc_errors = self.reopens = 0
        self.scan_ms = deque(maxlen=120)
        self.open_count = self.good_count = 0
        self.last_scan_metrics = {}
        self.cycle_timing = {}
        self.last_queries = []
        self.last = None
        self.errors = 0
        self.running = False
        self.lock = asyncio.Lock()

    def _query(self, start, count):
        serial = self.transport.connection
        sleep(self.silence)
        if serial.in_waiting:
            raise ValueError("Bytes residuais antes da consulta Modbus")
        cmd = request(self.unit, start, count)
        if serial.write(cmd) != len(cmd):
            raise OSError("Escrita serial incompleta")
        deadline = monotonic() + 2
        frame = bytearray()
        expected = 5 + 2 * count
        while len(frame) < expected and monotonic() < deadline:
            chunk = serial.read(max(1, min(expected - len(frame), serial.in_waiting)))
            if frame and not chunk:
                raise ValueError("Resposta Modbus parcial após silêncio da porta")
            frame.extend(chunk)
            if len(frame) >= 2 and frame[1] & 0x80:
                expected = 5
        sleep(self.silence)
        if serial.in_waiting:
            raise ValueError("Resposta concatenada ou bytes adicionais")
        if not frame:
            raise TimeoutError("Timeout na resposta Modbus")
        return response(bytes(frame), self.unit, count)

    def _associated_port(self):
        key = next((k for k in ("serial_number", "location") if self.usb.get(k)), None)
        if key is None:
            return self.port
        matches = [
            item.device
            for item in list_ports.comports()
            if getattr(item, key, None) == self.usb[key]
            and all(
                self.usb.get(k) is None or getattr(item, k, None) == self.usb[k]
                for k in ("vid", "pid")
            )
        ]
        if len(matches) != 1:
            raise OSError("Associação USB ausente ou ambígua. Confira o WH-XL-32 na descoberta.")
        return matches[0]

    async def connect(self):
        async with self.lock:
            try:
                resolved = await serial_io(self._associated_port)
                if resolved != self.port:
                    self.transport.configuration = replace(
                        self.transport.configuration, port=resolved
                    )
                    self.port = resolved
                await self.transport.open()
                await serial_io(self._query, address(1), 2)
            except SerialTransportError as exc:
                await self.transport.close()
                if exc.code == "port_busy" and exc.__cause__:
                    cause = str(exc.__cause__).casefold()
                    if "denied" in cause or "permission" in cause:
                        raise SerialTransportError(
                            "access_denied",
                            "Acesso negado à COM. Confira permissões e uso exclusivo.",
                        ) from exc
                raise
            except BaseException:
                await self.transport.close()
                raise
            logging.getLogger(__name__).info(
                "WH-XL-32 Modbus RTU port=%s baud=%d unit=%d FC=03",
                self.port,
                self.transport.configuration.baud_rate,
                self.unit,
            )
            self.connection_state = "connected"
            self.recovery_status = {}

    async def disconnect(self):
        self.running = False
        async with self.lock:
            await self.transport.close()
            self.connection_state = "disconnected"

    async def stop_reading(self):
        self.running = False

    def parse_message(self, raw):
        # A complete sweep contains only validated four-byte register pairs.
        if not isinstance(raw, bytes) or len(raw) != 128:
            raise ValueError("Varredura térmica incompleta")
        pairs = [temperature(raw[i : i + 4]) for i in range(0, 128, 4)]
        now = datetime.now(UTC)
        return DeviceReading(
            timestamp=now,
            received_timestamp=now,
            raw_power=None,
            raw_power_unit="W",
            power_w=None,
            temperatures_c=[v for v, _ in pairs],
            channel_quality=[q for _, q in pairs],
        )

    async def sweep(self):
        async with self.lock:
            self.scans += 1
            started = monotonic()
            try:
                reading = await serial_io(self._sweep_serial)
            except (ValueError, OSError, RuntimeError) as exc:
                self.failed_scans += 1
                self.partial_scans += bool(self.last_queries)
                self.timeouts += isinstance(exc, TimeoutError)
                self.crc_errors += "CRC" in str(exc)
                raise
            else:
                self.cycle_timing.update(
                    transaction_started_at=reading.raw_payload["scan_started_at"],
                    transaction_finished_at=reading.received_timestamp.isoformat(),
                    worker_to_loop_ms=(
                        datetime.now(UTC) - reading.received_timestamp
                    ).total_seconds()
                    * 1000,
                )
                self.complete_scans += 1
                self.scan_ms.append(1000 * (monotonic() - started))
                self.good_count = reading.channel_quality.count("good")
                self.open_count = reading.channel_quality.count("open_sensor")
                return reading
            finally:
                self.successful_queries += len(self.last_queries)
                self.last_scan_metrics = self.scan_metrics()

    def scan_metrics(self):
        times = sorted(self.scan_ms)
        return {
            **self.cycle_timing,
            "scans_started": self.scans,
            "scans_complete": self.complete_scans,
            "scans_partial": self.partial_scans,
            "scans_aborted": self.failed_scans,
            "successful_queries": self.successful_queries,
            "timeouts": self.timeouts,
            "invalid_crc": self.crc_errors,
            "retries": self.reopens,
            "open_channels": self.open_count,
            "valid_channels": self.good_count,
            "scan_mean_ms": sum(times) / len(times) if times else None,
            "scan_max_ms": times[-1] if times else None,
            "scan_p95_ms": times[math.ceil(0.95 * len(times)) - 1] if times else None,
        }

    def _sweep_serial(self):
        # Keep the port exclusively owned until all 32 requests finish, including on cancellation.
        raw = bytearray()
        stride = 5 if self.grouped else 1
        self.last_queries = []
        begin = datetime.now(UTC)
        for first in range(1, 33, stride):
            channels = min(stride, 33 - first)
            started = monotonic()
            count = 20 * (channels - 1) + 2
            block = self._query(address(first), count)
            self.last_queries.append(
                {
                    "start": address(first),
                    "registers": count,
                    "bytes": len(block) + 5,
                    "crc_ok": True,
                    "latency_ms": round(1000 * (monotonic() - started), 2),
                }
            )
            for i in range(channels):
                raw.extend(block[40 * i : 40 * i + 4])
        reading = self.parse_message(bytes(raw))
        reading.raw_payload = {
            "scan_started_at": begin.isoformat(),
            "strategy": "grouped" if self.grouped else "individual",
        }
        return reading

    async def start_reading(self):
        self.running = True
        failures = 0
        scheduled = datetime.now(UTC)
        while self.running:
            started = monotonic()
            actual = datetime.now(UTC)
            self.cycle_timing = {
                "scheduled_at": scheduled.isoformat(),
                "started_at": actual.isoformat(),
            }
            try:
                if not self.transport.is_open:
                    self.reopens += 1
                    await self.connect()
                reading = await self.sweep()
            except (ValueError, OSError, RuntimeError) as exc:
                self.errors += 1
                failures += 1
                if failures == 1 or failures % 120 == 0:
                    logging.getLogger(__name__).warning(
                        "WH-XL-32 port=%s unit=%s failures=%d error=%s",
                        self.port,
                        self.unit,
                        failures,
                        exc,
                    )
                self.grouped = False
                self.connection_state = "recovering"
                self.recovery_status = {"message": str(exc), "attempt": failures}
                await self.transport.close()
                backoff = min(8, 2 ** min(3, failures))
                scheduled = datetime.now(UTC) + timedelta(seconds=backoff)
                await asyncio.sleep(backoff)
                continue
            failures = 0
            self.last = reading.timestamp
            scheduled = actual + timedelta(seconds=self.expected_interval_seconds)
            yield reading
            await self.wait_for_next_cycle(started)

    async def get_status(self):
        return DeviceStatus(
            state=self.connection_state,
            connected=self.transport.is_open,
            reading=self.running and self.transport.is_open,
            read_errors=self.errors,
            last_message_at=self.last,
        )

    async def get_device_information(self):
        return DeviceInformation(
            adapter="wh_xl32_modbus",
            model="WH-XL-32",
            capabilities={
                "channels": 32,
                "unit": self.unit,
                "identity_status": "manual_association",
            },
        )
