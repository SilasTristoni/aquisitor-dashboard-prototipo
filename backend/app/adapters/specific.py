"""Reviewed AT4532 and GPM-8213 serial integrations.

Commands remain vendor documented. Response handling also covers the physically observed GPM
SCPI abbreviation and the AT4532 TCP-32 CP936 frame without lossy decoding. Final homologation of
values on the client instruments remains an explicit engineering step.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
from asyncio import Lock
from collections import OrderedDict
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from app.adapters.base import DeviceAdapter, DeviceInformation, DeviceReading, DeviceStatus
from app.adapters.transports import (
    At4532SerialTransport,
    Gpm8213SerialTransport,
    SerialTransport,
    SerialTransportConfiguration,
    SerialTransportError,
)

logger = logging.getLogger(__name__)

AT4532_MANUAL_URL = "https://www.anbai.cn/app_file/products/AT4532/ug_en_AT4532.pdf"
GPM8213_MANUAL_URL = "https://www.gwinstek.com/en-US/download/downloadFile/11551"
AT4532_PHYSICAL_FRAME_BYTES = 694
AT4532_SERIAL_BITS_PER_BYTE = 10
AT4532_CONTINUOUS_READ_GUARD_SECONDS = 1.0
AT4532_TRIGGER_INTERVAL = 5.0
AT4532_FRAME_TIMEOUT = 4.0


class ProtocolDocumentationRequired(RuntimeError):
    """Retained for callers that surface a precise documentation gap."""

    code = "protocol_documentation_required"


class ProtocolResponseError(ValueError):
    code = "unexpected_protocol_response"


class UnexpectedResponseTypeError(ProtocolResponseError):
    code = "unexpected_response_type"

    def __init__(
        self,
        *,
        expected: str,
        actual: str,
        command: str,
        previous_command: str | None,
        raw_response: bytes,
    ) -> None:
        self.details = {
            "expected_for_command": expected,
            "actual_response_type": actual,
            "raw_response": raw_response.decode("ascii", "backslashreplace")
            .replace("\r", "\\r")
            .replace("\n", "\\n"),
            "previous_command": previous_command,
            "possible_stale_response": actual == "identity_response",
        }
        super().__init__(
            f"Resposta incompatível com {command}: esperado {expected}, recebido {actual}."
        )


@dataclass(frozen=True)
class DocumentedCommand:
    name: str
    request: bytes
    response_terminator: bytes
    source: str
    section: str
    purpose: str
    vendor_documented: bool = True
    expected_response_type: str | None = None


class At4532Protocol:
    documentation_status = "vendor_documented_physical_validation_pending"
    identity = DocumentedCommand(
        name="identity",
        request=b"*IDN?\n",
        response_terminator=b"\n",
        source=AT4532_MANUAL_URL,
        section="9.1 e 9.5.5",
        expected_response_type="identity_response",
        purpose="Identificar modelo, revisão, número de série e fabricante.",
    )
    temperatures = DocumentedCommand(
        name="temperatures",
        request=b"SYST:UNIT CEL\n",
        response_terminator=b"\n",
        source=AT4532_MANUAL_URL,
        section="9.5.2.3; repeated-celsius physical evidence 2026-10-06",
        expected_response_type="temperature_measurement",
        purpose="Configurar Celsius e receber TCP-32; trigger validado na bancada Britânia.",
    )
    celsius = DocumentedCommand(
        name="configure_celsius",
        request=b"SYST:UNIT CEL\n",
        response_terminator=b"\n",
        source=AT4532_MANUAL_URL,
        section="9.5.2.3",
        purpose="Configurar explicitamente a unidade de temperatura como Celsius.",
    )

    def command(self, name: str) -> DocumentedCommand:
        commands = {
            "identity": self.identity,
            "read": self.temperatures,
            "temperatures": self.temperatures,
        }
        try:
            return commands[name]
        except KeyError as exc:
            raise ProtocolDocumentationRequired(f"Comando AT4532 não documentado: {name}") from exc


class Gpm8213Protocol:
    documentation_status = "vendor_documented_physical_validation_pending"
    item_functions = ("U", "I", "P", "S", "FU", "LAMBDA", "Q", "FI")
    identity = DocumentedCommand(
        name="identity",
        request=b"*IDN?\r\n",
        response_terminator=b"\r\n",
        source=GPM8213_MANUAL_URL,
        section="Remote Control, p. 65-72; *IDN, p. 75",
        purpose="Identificar fabricante, modelo, número de série e firmware.",
        expected_response_type="identity_response",
    )
    measurements = DocumentedCommand(
        name="measurements",
        request=b":NUMERIC:NORMAL:VALUE?\r\n",
        response_terminator=b"\r\n",
        source=GPM8213_MANUAL_URL,
        section="NUMeric Commands, p. 96-102",
        purpose="Consultar os itens numéricos configurados.",
        expected_response_type="numeric_measurement",
    )
    number_set = DocumentedCommand(
        name="configure_item_count",
        request=b":NUMERIC:NORMAL:NUMBER 8\r\n",
        response_terminator=b"\r\n",
        source=GPM8213_MANUAL_URL,
        section="NUMeric NUMBer, p. 97",
        purpose="Solicitar oito itens na saída numérica.",
    )
    number_query = DocumentedCommand(
        name="query_item_count",
        request=b":NUMERIC:NORMAL:NUMBER?\r\n",
        response_terminator=b"\r\n",
        source=GPM8213_MANUAL_URL,
        section="NUMeric NUMBer, p. 97",
        purpose="Confirmar a quantidade de itens aceita pelo equipamento.",
        expected_response_type="item_count",
    )
    items = tuple(
        DocumentedCommand(
            name=f"configure_{index}_{function.casefold()}",
            request=f":NUMERIC:NORMAL:ITEM{index} {function}\r\n".encode("ascii"),
            response_terminator=b"\r\n",
            source=GPM8213_MANUAL_URL,
            section="NUMeric ITEM<x>, p. 97-99",
            purpose=f"Configurar o item {index} como {function}.",
        )
        for index, function in enumerate(item_functions, 1)
    )
    header_query = DocumentedCommand(
        name="query_headers",
        request=b":NUMERIC:NORMAL:HEADER?\r\n",
        response_terminator=b"\r\n",
        source=GPM8213_MANUAL_URL,
        section="NUMeric HEADer, p. 102",
        purpose="Confirmar os nomes e a ordem dos itens numéricos configurados.",
        expected_response_type="header_list",
    )
    configuration = (number_set, number_query, *items, header_query)

    def command(self, name: str) -> DocumentedCommand:
        commands = {
            "identity": self.identity,
            "read": self.measurements,
            "measurements": self.measurements,
        }
        try:
            return commands[name]
        except KeyError as exc:
            raise ProtocolDocumentationRequired(
                f"Comando GPM-8213 não documentado: {name}"
            ) from exc


def _single_line_body(payload: bytes, terminator: bytes) -> bytes:
    if not payload.endswith(terminator):
        raise ProtocolResponseError("Resposta parcial: terminador oficial não recebido.")
    body = payload[: -len(terminator)]
    # The guide specifies LF. Some serial stacks expose a preceding CR; accept
    # that transport variation without accepting additional frames.
    if terminator == b"\n" and body.endswith(b"\r"):
        body = body[:-1]
    if b"\r" in body or b"\n" in body:
        raise ProtocolResponseError("Foram recebidos múltiplos frames em uma única resposta.")
    if any(byte < 0x20 and byte != 0x09 for byte in body):
        raise ProtocolResponseError("Resposta contém caractere de controle inválido.")
    return body


def _single_ascii_line(payload: bytes, terminator: bytes) -> str:
    body = _single_line_body(payload, terminator)
    try:
        return body.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise ProtocolResponseError("Resposta não é ASCII, como exige o protocolo.") from exc


def _wire_diagnostics(payload: bytes) -> dict[str, Any]:
    if payload.endswith(b"\r\n"):
        terminator = "CRLF (0x0D 0x0A)"
    elif payload.endswith(b"\n"):
        terminator = "LF (0x0A)"
    elif payload.endswith(b"\r"):
        terminator = "CR (0x0D)"
    else:
        terminator = "none"
    frame_count = payload.count(b"\n")
    if payload and not payload.endswith(b"\n"):
        frame_count += 1
    return {"observed_terminator": terminator, "frame_count": frame_count}


AT4532_CHANNEL_COUNT = 32
AT4532_TCP32_FIELD_COUNT = 69
AT4532_TCP32_CHANNEL_START = 3
AT4532_DEVICE_TIMEZONE = ZoneInfo("America/Sao_Paulo")
_AT4532_TCP32_TIMESTAMP = re.compile(r"T:(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})")


@dataclass(frozen=True)
class At4532ChannelToken:
    position: int
    raw_token: str
    temperature_c: float | None
    quality: str
    thermocouple_type: str | None = None
    unit: str | None = None


@dataclass(frozen=True)
class At4532ParsedFrame(Sequence[float | None]):
    """Lossless, structurally validated representation of one AT4532 response frame."""

    values: tuple[float | None, ...]
    channels: tuple[At4532ChannelToken, ...]
    raw_bytes: bytes
    raw_text: str
    wire_encoding: str
    frame_type: str
    field_count: int
    metadata_fields_raw: tuple[str, ...] = ()
    device_timestamp_raw: str | None = None
    device_timestamp: datetime | None = None
    ambient_temperature_raw: str | None = None
    ambient_temperature_c: float | None = None
    auxiliary_fields_raw: tuple[str, ...] = ()

    def __len__(self) -> int:
        return len(self.values)

    def __getitem__(self, index: int | slice) -> float | None | tuple[float | None, ...]:
        return self.values[index]

    @property
    def raw_hex(self) -> str:
        return self.raw_bytes.hex(" ").upper()


class At4532Parser:
    @staticmethod
    def decode_line(payload: bytes) -> tuple[str, str]:
        """Decode strictly, allowing CP936 only for an unambiguous TCP-32 candidate."""

        body = _single_line_body(payload, b"\n")
        try:
            return body.decode("ascii"), "ascii"
        except UnicodeDecodeError as ascii_error:
            if not body.startswith(b"TCP-32,"):
                raise ProtocolResponseError(
                    "Resposta simples do AT4532 deve usar ASCII estrito."
                ) from ascii_error
            try:
                return body.decode("cp936"), "cp936"
            except UnicodeDecodeError as cp936_error:
                raise ProtocolResponseError(
                    "Frame TCP-32 não pode ser decodificado estritamente como CP936."
                ) from cp936_error

    def parse_identity(self, payload: bytes) -> dict[str, str]:
        fields = [field.strip() for field in _single_ascii_line(payload, b"\n").split(",")]
        if len(fields) != 4 or fields[0].casefold() != "at4532":
            raise ProtocolResponseError("A resposta de identidade não identifica um AT4532.")
        return {
            "model": fields[0],
            "revision": fields[1],
            "serial_number": fields[2],
            "manufacturer": fields[3],
        }

    def classify(self, payload: bytes) -> str:
        try:
            self.parse_identity(payload)
            return "identity_response"
        except ProtocolResponseError:
            pass
        try:
            self.parse(payload)
            return "temperature_measurement"
        except ProtocolResponseError:
            return "unknown_response"

    def parse(self, payload: bytes, *, allow_all_open: bool = False) -> At4532ParsedFrame:
        line, wire_encoding = self.decode_line(payload)
        if line.lstrip().startswith("TCP-32,"):
            return self._parse_tcp32(payload, line, wire_encoding, allow_all_open=allow_all_open)
        return self._parse_simple(payload, line, wire_encoding)

    def _parse_simple(self, payload: bytes, line: str, wire_encoding: str) -> At4532ParsedFrame:
        fields = line.strip().split(",")
        if not 1 <= len(fields) <= 32:
            raise ProtocolResponseError("FETCH? deve retornar entre 1 e 32 campos.")
        values: list[float | None] = []
        channels: list[At4532ChannelToken] = []
        for position, field in enumerate(fields, 1):
            raw_token = field
            try:
                value = float(field.strip())
            except ValueError:
                value = None
            normalized = value if value is not None and math.isfinite(value) else None
            values.append(normalized)
            channels.append(
                At4532ChannelToken(
                    position=position,
                    raw_token=raw_token,
                    temperature_c=normalized,
                    quality="good" if normalized is not None else "unknown_unavailable",
                )
            )
        if not any(value is not None for value in values):
            raise ProtocolResponseError(
                "FETCH? simples deve conter ao menos uma temperatura numérica finita."
            )
        return At4532ParsedFrame(
            values=tuple(values),
            channels=tuple(channels),
            raw_bytes=payload,
            raw_text=line,
            wire_encoding=wire_encoding,
            frame_type="simple",
            field_count=len(fields),
        )

    def _parse_tcp32(
        self, payload: bytes, line: str, wire_encoding: str, *, allow_all_open: bool = False
    ) -> At4532ParsedFrame:
        fields = line.split(",")
        if len(fields) != AT4532_TCP32_FIELD_COUNT:
            raise ProtocolResponseError(
                "Frame TCP-32 deve conter exatamente 69 campos conceituais."
            )
        if fields[0].strip() != "TCP-32":
            raise ProtocolResponseError("Prefixo do frame TCP-32 inválido.")

        device_timestamp_raw = fields[1].strip()
        timestamp_match = _AT4532_TCP32_TIMESTAMP.fullmatch(device_timestamp_raw)
        if not timestamp_match:
            raise ProtocolResponseError("Timestamp estrutural do frame TCP-32 inválido.")
        try:
            local_timestamp = datetime.strptime(
                timestamp_match.group(1), "%Y/%m/%d %H:%M:%S"
            ).replace(tzinfo=AT4532_DEVICE_TIMEZONE)
        except ValueError as exc:
            raise ProtocolResponseError("Timestamp do frame TCP-32 não é uma data válida.") from exc
        device_timestamp = local_timestamp.astimezone(UTC)

        ambient_temperature_raw = fields[2].strip()
        try:
            ambient_temperature_c = float(ambient_temperature_raw)
        except ValueError as exc:
            raise ProtocolResponseError(
                "Metadado ambiente do frame TCP-32 não é numérico."
            ) from exc
        if not math.isfinite(ambient_temperature_c):
            raise ProtocolResponseError("Metadado ambiente do frame TCP-32 não é finito.")

        primary_fields = fields[
            AT4532_TCP32_CHANNEL_START : AT4532_TCP32_CHANNEL_START + AT4532_CHANNEL_COUNT
        ]
        if len(primary_fields) != AT4532_CHANNEL_COUNT:
            raise ProtocolResponseError("Bloco primário TCP-32 não contém 32 canais.")

        channels: list[At4532ChannelToken] = []
        values: list[float | None] = []
        valid_channels = 0
        for position, raw_token in enumerate(primary_fields, 1):
            token_fields = raw_token.split("|")
            if len(token_fields) != 3:
                raise ProtocolResponseError(
                    f"Token TCP-32 CH{position:02d} não possui valor, tipo e unidade."
                )
            value_text, thermocouple_type, unit = (item.strip() for item in token_fields)
            if thermocouple_type != "K":
                raise ProtocolResponseError(
                    f"Token TCP-32 CH{position:02d} não usa o tipo de termopar K comprovado."
                )
            if unit != "℃":
                raise ProtocolResponseError(
                    f"Token TCP-32 CH{position:02d} não informa a unidade Celsius comprovada."
                )
            if value_text.casefold() == "open":
                value = None
                quality = "open_sensor"
            else:
                try:
                    value = float(value_text)
                except ValueError as exc:
                    raise ProtocolResponseError(
                        f"Valor TCP-32 CH{position:02d} não é numérico nem Open."
                    ) from exc
                if not math.isfinite(value):
                    raise ProtocolResponseError(f"Valor TCP-32 CH{position:02d} não é finito.")
                quality = "good" if -200 <= value <= 1800 else "invalid_out_of_range"
                if quality == "good":
                    valid_channels += 1
            values.append(value)
            channels.append(
                At4532ChannelToken(
                    position=position,
                    raw_token=raw_token,
                    temperature_c=value,
                    quality=quality,
                    thermocouple_type=thermocouple_type,
                    unit=unit,
                )
            )
        if valid_channels < 1 and not (
            allow_all_open and all(channel.quality == "open_sensor" for channel in channels)
        ):
            raise ProtocolResponseError(
                "Frame TCP-32 deve conter ao menos uma temperatura numérica válida."
            )

        return At4532ParsedFrame(
            values=tuple(values),
            channels=tuple(channels),
            raw_bytes=payload,
            raw_text=line,
            wire_encoding=wire_encoding,
            frame_type="TCP-32",
            field_count=len(fields),
            metadata_fields_raw=tuple(fields[:AT4532_TCP32_CHANNEL_START]),
            device_timestamp_raw=device_timestamp_raw,
            device_timestamp=device_timestamp,
            ambient_temperature_raw=ambient_temperature_raw,
            ambient_temperature_c=ambient_temperature_c,
            auxiliary_fields_raw=tuple(fields[AT4532_TCP32_CHANNEL_START + AT4532_CHANNEL_COUNT :]),
        )


class Gpm8213Parser:
    header_keys = {
        "u": "voltage",
        "urms": "voltage",
        "i": "current",
        "irms": "current",
        "p": "power",
        "s": "apparent_power",
        "q": "reactive_power",
        "pf": "power_factor",
        "lambda": "power_factor",
        "λ": "power_factor",
        "fu": "voltage_frequency",
        "fi": "current_frequency",
    }
    units = {
        "voltage": "V",
        "current": "A",
        "power": "W",
        "apparent_power": "VA",
        "reactive_power": "VAR",
        "power_factor": "PF",
        "voltage_frequency": "Hz",
        "current_frequency": "Hz",
    }

    def parse_identity(self, payload: bytes) -> dict[str, str]:
        fields = [field.strip() for field in _single_ascii_line(payload, b"\r\n").split(",")]
        if len(fields) != 4 or fields[1].casefold() != "gpm-8213":
            raise ProtocolResponseError("A resposta de identidade não identifica um GPM-8213.")
        return {
            "manufacturer": fields[0],
            "model": fields[1],
            "serial_number": fields[2],
            "firmware_version": fields[3],
        }

    def classify(self, payload: bytes) -> str:
        line = _single_ascii_line(payload, b"\r\n")
        fields = [field.strip() for field in line.split(",")]
        if len(fields) == 4 and fields[1].casefold() == "gpm-8213":
            return "identity_response"
        if self._parse_count_text(line) is not None:
            return "item_count"
        if fields and all(field.casefold() in self.header_keys for field in fields):
            return "header_list"
        if fields and all(self._is_numeric_field(field) for field in fields):
            return "numeric_measurement"
        return "unknown_response"

    @staticmethod
    def _is_numeric_field(field: str) -> bool:
        if field.casefold() == "nan":
            return True
        try:
            return math.isfinite(float(field))
        except ValueError:
            return False

    @staticmethod
    def _parse_count_text(line: str) -> int | None:
        match = re.fullmatch(
            r"(?:(?::NUMERIC:NORMAL:NUMBER|:NUM:NORM:NUMB)\s+)?(\d+)",
            line,
            re.IGNORECASE,
        )
        if not match:
            return None
        value = int(match.group(1))
        return value if 1 <= value <= 34 else None

    def parse_item_count(self, payload: bytes) -> int:
        line = _single_ascii_line(payload, b"\r\n")
        value = self._parse_count_text(line)
        if value is None:
            raise ProtocolResponseError("NUMBER? não retornou uma quantidade válida de 1 a 34.")
        return value

    def parse_headers(self, payload: bytes, expected_count: int) -> list[str]:
        line = _single_ascii_line(payload, b"\r\n")
        reported = [field.strip() for field in line.split(",")]
        if len(reported) != expected_count:
            raise ProtocolResponseError(
                f"HEADER? retornou {len(reported)} itens; NUMBER? informou {expected_count}."
            )
        canonical: list[str] = []
        for header in reported:
            key = self.header_keys.get(header.casefold())
            if key is None:
                raise ProtocolResponseError(f"HEADER? retornou item não mapeado: {header}")
            canonical.append(key)
        if len(set(canonical)) != len(canonical):
            raise ProtocolResponseError("HEADER? retornou itens duplicados.")
        return canonical

    def parse(self, payload: bytes, headers: Sequence[str]) -> Mapping[str, float | None]:
        line = _single_ascii_line(payload, b"\r\n")
        fields = [field.strip() for field in line.split(",")]
        if len(fields) != len(headers):
            raise ProtocolResponseError(
                f"VALUE? retornou {len(fields)} valores; HEADER? informou {len(headers)} itens."
            )
        values: dict[str, float | None] = {}
        for key, field in zip(headers, fields, strict=True):
            if field.casefold() == "nan":
                values[key] = None
                continue
            try:
                value = float(field)
            except ValueError as exc:
                raise ProtocolResponseError(f"Item {key} não é numérico.") from exc
            if not math.isfinite(value):
                raise ProtocolResponseError(f"Item {key} não é finito.")
            values[key] = value
        return values


class At4532Normalizer:
    def normalize(
        self,
        values: At4532ParsedFrame | Sequence[float | None],
        raw_payload: bytes | None = None,
    ) -> DeviceReading:
        received_timestamp = datetime.now(UTC)
        if not 1 <= len(values) <= 32:
            raise ValueError("O AT4532 deve fornecer de 1 a 32 canais decodificados.")
        parsed_frame = values if isinstance(values, At4532ParsedFrame) else None
        if parsed_frame is not None:
            raw_payload = parsed_frame.raw_bytes
            source_channels = list(parsed_frame.channels)
            raw_tokens = [channel.raw_token for channel in source_channels]
        else:
            source_channels = []
            raw_tokens: list[str] = []
            if raw_payload:
                try:
                    candidate_tokens = _single_ascii_line(raw_payload, b"\n").split(",")
                    if len(candidate_tokens) == len(values):
                        raw_tokens = candidate_tokens
                except ProtocolResponseError:
                    pass
            if not raw_tokens:
                raw_tokens = ["" if value is None else str(value) for value in values]
            source_channels = [
                At4532ChannelToken(
                    position=index,
                    raw_token=raw_token,
                    temperature_c=value,
                    quality="good" if value is not None else "unknown_unavailable",
                )
                for index, (value, raw_token) in enumerate(zip(values, raw_tokens, strict=True), 1)
            ]

        temperatures: list[float | None] = []
        qualities: list[str] = []
        channels: list[dict[str, Any]] = []
        unknown_tokens: list[dict[str, Any]] = []
        open_channels: list[str] = []
        for source_channel in source_channels:
            index = source_channel.position
            value = source_channel.temperature_c
            channel_name = f"CH{index:02d}"
            if value is None:
                normalized = None
                quality = source_channel.quality
                if quality == "open_sensor":
                    open_channels.append(channel_name)
                else:
                    quality = "unknown_unavailable"
                    unknown_tokens.append(
                        {"channel": channel_name, "raw_token": source_channel.raw_token}
                    )
            elif -200 <= value <= 1800:
                normalized = float(value)
                quality = "good"
            else:
                # The AT45xx manual does not define the open-sensor sentinel.
                normalized = None
                quality = "invalid_out_of_range"
            temperatures.append(normalized)
            qualities.append(quality)
            channels.append(
                {
                    "channel": channel_name,
                    "position": index,
                    "raw_token": source_channel.raw_token,
                    "temperature_c": normalized,
                    "quality": quality,
                    "thermocouple_type": source_channel.thermocouple_type,
                    "unit": source_channel.unit,
                }
            )
        missing = 32 - len(temperatures)
        temperatures.extend([None] * missing)
        qualities.extend(["missing"] * missing)
        for index in range(len(channels) + 1, 33):
            channels.append(
                {
                    "channel": f"CH{index:02d}",
                    "position": index,
                    "raw_token": None,
                    "temperature_c": None,
                    "quality": "missing",
                    "thermocouple_type": None,
                    "unit": None,
                }
            )
        valid_channels = sum(value is not None for value in temperatures)
        payload = raw_payload or b""
        if parsed_frame is not None:
            response_text = payload.decode(parsed_frame.wire_encoding)
            wire_encoding = parsed_frame.wire_encoding
        else:
            try:
                response_text = payload.decode("ascii")
                wire_encoding = "ascii"
            except UnicodeDecodeError:
                response_text = payload.decode("ascii", "backslashreplace")
                wire_encoding = "undecodable"
        raw_data = {
            "response_ascii": response_text,
            "response_text": response_text,
            "response_bytes": list(payload),
            "raw_bytes": list(payload),
            "response_hex": payload.hex(" ").upper(),
            "raw_hex": payload.hex(" ").upper(),
            "wire_encoding": wire_encoding,
            "frame_type": parsed_frame.frame_type if parsed_frame else "simple",
            "total_fields": parsed_frame.field_count if parsed_frame else len(values),
            "metadata_fields_raw": list(parsed_frame.metadata_fields_raw) if parsed_frame else [],
            "device_timestamp_raw": parsed_frame.device_timestamp_raw if parsed_frame else None,
            "device_timestamp_iso": parsed_frame.device_timestamp.isoformat()
            if parsed_frame and parsed_frame.device_timestamp
            else None,
            "device_timestamp_timezone_assumption": "America/Sao_Paulo"
            if parsed_frame and parsed_frame.device_timestamp
            else None,
            "ambient_temperature_raw": parsed_frame.ambient_temperature_raw
            if parsed_frame
            else None,
            "ambient_temperature_c": parsed_frame.ambient_temperature_c if parsed_frame else None,
            "primary_channel_fields_raw": raw_tokens,
            "auxiliary_fields_raw": list(parsed_frame.auxiliary_fields_raw) if parsed_frame else [],
            "channel_count_requested": 32,
            "channel_count_received": len(values),
            "token_count": len(raw_tokens),
            "tokens": raw_tokens,
            "valid_channels": valid_channels,
            "unavailable_channels": 32 - valid_channels,
            "open_channels": open_channels,
            "channels": channels,
            "valid_channel_results": {
                channel["channel"]: channel
                for channel in channels
                if channel["temperature_c"] is not None
            },
            "unknown_tokens": unknown_tokens,
            "open_sensor_encoding": (
                "verified_tcp32_open_token"
                if parsed_frame and parsed_frame.frame_type == "TCP-32"
                else "protocol_documentation_required"
            ),
            **_wire_diagnostics(payload),
        }
        return DeviceReading(
            timestamp=(
                parsed_frame.device_timestamp
                if parsed_frame and parsed_frame.device_timestamp
                else received_timestamp
            ),
            device_timestamp=(parsed_frame.device_timestamp if parsed_frame else None),
            received_timestamp=received_timestamp,
            raw_power=None,
            raw_power_unit="W",
            power_w=None,
            temperatures_c=temperatures,
            channel_quality=qualities,
            ambient_temperature_c=(parsed_frame.ambient_temperature_c if parsed_frame else None),
            quality="good" if valid_channels else "unavailable",
            raw_payload=raw_data,
        )


class Gpm8213Normalizer:
    def normalize(
        self,
        values: Mapping[str, float | None],
        units: Mapping[str, str],
        raw_payload: Mapping[str, Any] | None = None,
    ) -> DeviceReading:
        received_timestamp = datetime.now(UTC)
        power = values.get("power")
        raw_power_unit = units["power"]
        factor = {"mW": 0.001, "W": 1.0, "kW": 1000.0}.get(raw_power_unit)
        if factor is None:
            raise ProtocolResponseError(f"Unidade de potência inesperada: {raw_power_unit}")
        return DeviceReading(
            timestamp=received_timestamp,
            received_timestamp=received_timestamp,
            raw_power=float(power) if power is not None else None,
            raw_power_unit=raw_power_unit,
            power_w=float(power) * factor if power is not None else None,
            temperatures_c=[],
            voltage_v=_optional_float(values, "voltage"),
            current_a=_optional_float(values, "current"),
            apparent_power_va=_optional_float(values, "apparent_power"),
            reactive_power_var=_optional_float(values, "reactive_power"),
            power_factor=_optional_float(values, "power_factor"),
            voltage_frequency_hz=_optional_float(values, "voltage_frequency"),
            current_frequency_hz=_optional_float(values, "current_frequency"),
            raw_values=dict(values),
            raw_units=dict(units),
            raw_payload=dict(raw_payload or {}),
            quality="missing" if any(value is None for value in values.values()) else "good",
        )


def _optional_float(values: Mapping[str, float | None], key: str) -> float | None:
    value = values.get(key)
    return float(value) if value is not None else None


class _DocumentedProtocolAdapter(DeviceAdapter):
    equipment: str
    manufacturer: str
    model: str
    expected_interval_seconds: float
    protocol: Any
    parser: Any
    normalizer: Any

    def __init__(
        self, port: str | None, baud_rate: int | None, transport: SerialTransport | None = None
    ) -> None:
        self.port = port
        self.baud_rate = baud_rate
        self.transport = transport
        self.last_message_at: datetime | None = None
        self.read_errors = 0
        self._reading = False
        self._identity: dict[str, str] = {}
        self.transactions: list[dict[str, Any]] = []
        self._connected_at = 0.0
        self._read_count = 0
        self.serial_open_boundary: dict[str, Any] = {}
        self.identity_status = "not_attempted"
        self.protocol_status = "not_verified"
        self.identity_error: dict[str, Any] | None = None
        self._command_sequences: dict[str, int] = {}
        self._last_command_tx_monotonic: dict[str, float] = {}
        self._last_command_rx_monotonic: dict[str, float] = {}

    def _configuration(self) -> SerialTransportConfiguration:
        raise NotImplementedError

    def _transport(self, configuration: SerialTransportConfiguration) -> SerialTransport:
        raise NotImplementedError

    async def _transaction(self, command: DocumentedCommand, *, expect_response: bool) -> bytes:
        if not command.vendor_documented:
            raise ProtocolDocumentationRequired(command.name)
        if not self.transport:
            raise SerialTransportError("disconnected", "O equipamento foi desconectado.")
        if len(self.transactions) >= 256:
            del self.transactions[:-255]
        timestamp = datetime.now(UTC)
        transaction_started = monotonic()
        previous_command = self.transactions[-1]["command_name"] if self.transactions else None
        sequence = self._command_sequences.get(command.name, 0) + 1
        self._command_sequences[command.name] = sequence
        previous_tx = self._last_command_tx_monotonic.get(command.name)
        previous_rx = self._last_command_rx_monotonic.get(command.name)
        log_transaction = logger.debug if command.name == "measurements" else logger.info
        log_transaction("protocol TX equipment=%s command=%s", self.equipment, command.name)
        try:
            if expect_response:
                response, elapsed_ms = await self.transport.query(
                    command.request, command.response_terminator
                )
            else:
                _, elapsed_ms = await self.transport.write(command.request)
                response = b""
        except SerialTransportError as exc:
            elapsed_ms = (monotonic() - transaction_started) * 1000
            boundary = dict(getattr(self.transport, "last_query_boundary", {}))
            tx_monotonic = float(boundary.get("tx_monotonic", transaction_started))
            tx_sent = boundary.get("tx_sent", True)
            if tx_sent:
                self._last_command_tx_monotonic[command.name] = tx_monotonic
            transaction = {
                "command_name": command.name,
                "vendor_documented": True,
                "source": command.source,
                "section": command.section,
                "tx_ascii": command.request.decode("ascii")
                .replace("\r", "\\r")
                .replace("\n", "\\n"),
                "tx_hex": command.request.hex(" ").upper(),
                "timestamp_tx": boundary.get("timestamp_tx", timestamp.isoformat())
                if tx_sent
                else None,
                "tx_sent": tx_sent,
                "rx_ascii": "",
                "rx_bytes": boundary.get("received_bytes", []),
                "rx_hex": boundary.get("received_hex", ""),
                "timestamp_rx": boundary.get("timestamp_rx", datetime.now(UTC).isoformat()),
                "elapsed_ms": round(elapsed_ms, 3),
                "query_duration_ms": round(float(boundary.get("query_duration_ms", elapsed_ms)), 3),
                "bytes_received": boundary.get("bytes_received", 0),
                "sample_sequence": sequence if command.name == "temperatures" else None,
                "interval_since_previous_tx_ms": (
                    round((tx_monotonic - previous_tx) * 1000, 3)
                    if previous_tx is not None and tx_sent
                    else None
                ),
                "interval_since_previous_rx_ms": (
                    round((tx_monotonic - previous_rx) * 1000, 3)
                    if previous_rx is not None and tx_sent
                    else None
                ),
                "buffer_pending_before_tx_bytes": boundary.get("buffer_pending_before_tx_bytes", 0),
                "buffer_drained_bytes": boundary.get("buffer_drained_bytes", 0),
                "timeout": exc.code == "protocol_timeout",
                "previous_command": previous_command,
                "transaction_boundary": boundary,
                "expected_for_command": command.expected_response_type,
                "actual_response_type": "no_response",
                "observed_terminator": "none",
                "frame_count": 0,
                "error": {"code": exc.code, "message": str(exc)},
            }
            self.transactions.append(transaction)
            logger.warning(
                "protocol timeout/error equipment=%s command=%s sample_sequence=%s "
                "code=%s elapsed_ms=%.2f interval_tx_ms=%s interval_rx_ms=%s "
                "buffer_pending=%s buffer_drained=%s",
                self.equipment,
                command.name,
                transaction["sample_sequence"],
                exc.code,
                elapsed_ms,
                transaction["interval_since_previous_tx_ms"],
                transaction["interval_since_previous_rx_ms"],
                transaction["buffer_pending_before_tx_bytes"],
                transaction["buffer_drained_bytes"],
            )
            raise
        log_transaction(
            "protocol RX equipment=%s command=%s length=%s elapsed_ms=%.2f",
            self.equipment,
            command.name,
            len(response),
            elapsed_ms,
        )
        boundary = (
            dict(getattr(self.transport, "last_query_boundary", {})) if expect_response else {}
        )
        tx_monotonic = float(boundary.get("tx_monotonic", transaction_started))
        rx_monotonic = float(boundary.get("rx_monotonic", monotonic()))
        self._last_command_tx_monotonic[command.name] = tx_monotonic
        if expect_response:
            self._last_command_rx_monotonic[command.name] = rx_monotonic
        transaction = {
            "command_name": command.name,
            "vendor_documented": True,
            "source": command.source,
            "section": command.section,
            "tx_ascii": command.request.decode("ascii").replace("\r", "\\r").replace("\n", "\\n"),
            "tx_hex": command.request.hex(" ").upper(),
            "timestamp_tx": boundary.get("timestamp_tx", timestamp.isoformat()),
            "rx_ascii": response.decode("ascii", "backslashreplace")
            .replace("\r", "\\r")
            .replace("\n", "\\n"),
            "rx_bytes": list(response),
            "rx_hex": response.hex(" ").upper(),
            "timestamp_rx": boundary.get("timestamp_rx", datetime.now(UTC).isoformat()),
            "elapsed_ms": round(elapsed_ms, 3),
            "query_duration_ms": round(float(boundary.get("query_duration_ms", elapsed_ms)), 3),
            "bytes_received": len(response),
            "sample_sequence": sequence if command.name == "temperatures" else None,
            "interval_since_previous_tx_ms": (
                round((tx_monotonic - previous_tx) * 1000, 3) if previous_tx is not None else None
            ),
            "interval_since_previous_rx_ms": (
                round((tx_monotonic - previous_rx) * 1000, 3) if previous_rx is not None else None
            ),
            "buffer_pending_before_tx_bytes": boundary.get("buffer_pending_before_tx_bytes", 0),
            "buffer_drained_bytes": boundary.get("buffer_drained_bytes", 0),
            "timeout": False,
            "previous_command": previous_command,
            **_wire_diagnostics(response),
            **self._wire_response_diagnostics(response),
        }
        if expect_response:
            transaction["transaction_boundary"] = boundary
            actual_response_type = self._response_type(response)
            transaction["expected_for_command"] = command.expected_response_type
            transaction["actual_response_type"] = actual_response_type
            parser_error = getattr(self, "_last_response_parser_error", None)
            if parser_error:
                transaction["parser_error"] = parser_error
            log_transaction(
                "response classification equipment=%s command=%s expected=%s actual=%s",
                self.equipment,
                command.name,
                command.expected_response_type,
                actual_response_type,
            )
            if boundary.get("pending_before_tx_bytes", 0):
                logger.warning(
                    "stale RX drained equipment=%s command=%s bytes=%s",
                    self.equipment,
                    command.name,
                    boundary["pending_before_tx_bytes"],
                )
        else:
            actual_response_type = None
        self.transactions.append(transaction)
        if (
            command.expected_response_type
            and actual_response_type != command.expected_response_type
        ):
            transaction["possible_stale_response"] = actual_response_type == "identity_response"
            logger.error(
                "response classification error equipment=%s command=%s expected=%s actual=%s",
                self.equipment,
                command.name,
                command.expected_response_type,
                actual_response_type,
            )
            raise UnexpectedResponseTypeError(
                expected=command.expected_response_type,
                actual=actual_response_type or "unclassified_response",
                command=command.name,
                previous_command=previous_command,
                raw_response=response,
            )
        return response

    def _response_type(self, payload: bytes) -> str | None:
        return None

    def _wire_response_diagnostics(self, payload: bytes) -> dict[str, Any]:
        return {}

    async def connect(self) -> None:
        if not self.port:
            raise SerialTransportError("port_not_found", "Porta serial não associada.")
        configuration = self._configuration()
        self.transport = self.transport or self._transport(configuration)
        elapsed_ms = await self.transport.open()
        self.serial_open_boundary = dict(getattr(self.transport, "open_boundary", {}))
        self._connected_at = monotonic()
        logger.info(
            "COM open equipment=%s port=%s serial_parameters=%s "
            "pending_input_bytes=%s elapsed_ms=%.2f",
            self.equipment,
            self.port,
            configuration.public_dict(),
            self.serial_open_boundary.get("pending_input_bytes", 0),
            elapsed_ms,
        )
        try:
            self._identity = {}
            self.identity_status = "not_attempted"
            self.protocol_status = "not_verified"
            self.identity_error = None
            try:
                payload = await self._transaction(self.protocol.identity, expect_response=True)
                self._identity = self.parser.parse_identity(payload)
                self.identity_status = "confirmed"
                self.protocol_status = "identity_verified"
                logger.info("parser success equipment=%s command=identity", self.equipment)
            except SerialTransportError as exc:
                self.identity_status = "unconfirmed"
                self.identity_error = {"code": exc.code, "message": str(exc)}
                if not await self._continue_after_identity_error(exc):
                    raise
                logger.warning(
                    "identity unconfirmed; documented measurement verification allowed "
                    "equipment=%s port=%s",
                    self.equipment,
                    self.port,
                )
            await self._after_identity()
        except Exception:
            logger.exception("parser/protocol error equipment=%s command=identity", self.equipment)
            await self.disconnect()
            raise

    async def _continue_after_identity_error(self, exc: SerialTransportError) -> bool:
        return False

    async def _after_identity(self) -> None:
        return None

    async def disconnect(self) -> None:
        self._reading = False
        if self.transport:
            await self.transport.close()
        logger.info("COM close equipment=%s port=%s", self.equipment, self.port)

    async def stop_reading(self) -> None:
        self._reading = False

    async def _read_once(self) -> DeviceReading:
        raise NotImplementedError

    async def read_once(self) -> DeviceReading:
        """Execute one documented query without starting the polling loop."""
        reading = await self._read_once()
        self.last_message_at = reading.received_timestamp
        self._read_count += 1
        return reading

    async def start_reading(self) -> AsyncIterator[DeviceReading]:
        self._reading = True
        logger.info("acquisition started equipment=%s", self.equipment)
        try:
            while self._reading:
                started = monotonic()
                try:
                    reading = await self._read_once()
                except SerialTransportError as exc:
                    self.read_errors += 1
                    logger.warning(
                        "disconnect equipment=%s code=%s; reconnect scheduled",
                        self.equipment,
                        exc.code,
                    )
                    if not self._reading:
                        break
                    try:
                        if self.transport:
                            await self.transport.close()
                        await asyncio.sleep(1)
                        if self._reading:
                            await self.connect()
                            logger.info("reconnect equipment=%s port=%s", self.equipment, self.port)
                    except Exception:
                        logger.exception("reconnect failed equipment=%s", self.equipment)
                        await asyncio.sleep(1)
                    continue
                except Exception:
                    self.read_errors += 1
                    logger.exception("parser error equipment=%s", self.equipment)
                    raise
                self.last_message_at = reading.received_timestamp
                self._read_count += 1
                yield reading
                if not getattr(self, "polling_managed_by_read_once", False):
                    remaining = self.expected_interval_seconds - (monotonic() - started)
                    if remaining > 0:
                        await asyncio.sleep(remaining)
        finally:
            logger.info("acquisition stopped equipment=%s", self.equipment)

    def parse_message(self, raw: bytes | str) -> DeviceReading:
        payload = raw.encode("ascii") if isinstance(raw, str) else raw
        return self._normalize_payload(payload)

    def _normalize_payload(self, payload: bytes) -> DeviceReading:
        raise NotImplementedError

    async def get_status(self) -> DeviceStatus:
        connected = bool(self.transport and self.transport.is_open)
        elapsed = monotonic() - self._connected_at if self._connected_at else 0
        return DeviceStatus(
            state="connected" if connected else "disconnected",
            connected=connected,
            reading=self._reading,
            last_message_at=self.last_message_at,
            messages_per_second=self._read_count / elapsed if elapsed else 0,
            read_errors=self.read_errors,
        )

    async def get_device_information(self) -> DeviceInformation:
        return DeviceInformation(
            adapter=type(self).__name__,
            manufacturer=self._identity.get("manufacturer", self.manufacturer),
            model=self._identity.get("model", self.model),
            serial_number=self._identity.get("serial_number"),
            firmware_version=self._identity.get("firmware_version")
            or self._identity.get("revision"),
            capabilities={
                "port": self.port,
                "baud_rate": self.baud_rate,
                "expected_interval_seconds": self.expected_interval_seconds,
                "protocol_status": "vendor_documented",
                "connection_protocol_status": self.protocol_status,
                "identity_status": self.identity_status,
                "identity_error": self.identity_error,
                "physical_validation": "pending",
                "source": self.protocol.identity.source,
            },
        )


class At4532SerialAdapter(_DocumentedProtocolAdapter):
    equipment = "Applent AT4532"
    manufacturer = "Applent Instruments"
    model = "AT4532"
    expected_interval_seconds = AT4532_TRIGGER_INTERVAL
    continuous_read_guard_seconds = AT4532_CONTINUOUS_READ_GUARD_SECONDS
    polling_managed_by_read_once = True
    protocol = At4532Protocol()
    parser = At4532Parser()
    normalizer = At4532Normalizer()

    def __init__(
        self,
        port: str | None,
        baud_rate: int | None,
        transport: SerialTransport | None = None,
        *,
        allow_identity_fallback: bool = False,
        association_source: str | None = None,
        post_rx_guard_seconds: float = AT4532_CONTINUOUS_READ_GUARD_SECONDS,
        trigger_interval_seconds: float | None = None,
    ) -> None:
        super().__init__(port, baud_rate, transport)
        from app.core.config import get_settings

        interval = (get_settings().at4532_trigger_interval_seconds
                    if trigger_interval_seconds is None else trigger_interval_seconds)
        if not math.isfinite(interval) or interval < AT4532_TRIGGER_INTERVAL:
            raise ValueError("Intervalo Celsius deve ser de pelo menos 5 s até nova bancada.")
        self.expected_interval_seconds = interval
        self.engine_state = "READY"
        self.allow_identity_fallback = allow_identity_fallback
        self.association_source = association_source
        if not math.isfinite(post_rx_guard_seconds) or post_rx_guard_seconds < 1.0:
            raise ValueError("A guarda pós-RX do AT4532 deve ser de pelo menos 1 s.")
        self.continuous_read_guard_seconds = post_rx_guard_seconds
        self._consumed_frames: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._latest_device_timestamp: datetime | None = None
        self._measurement_validated = False
        self.duplicate_frames = 0
        self._primed_reading: DeviceReading | None = None
        self._last_fetch_started_monotonic: float | None = None
        self._last_fetch_completed_monotonic: float | None = None
        from app.adapters.acquisition_diagnostics import FetchDiagnostics

        self.fetch_diagnostics = FetchDiagnostics(trigger_interval_seconds=interval)
        from app.core.physical_trace import AtTrace

        self.diagnostic_context = lambda: {}
        self.trace = AtTrace(port, baud_rate, self._trace_context)
        self._sample_evidence: OrderedDict[tuple[str, str], dict] = OrderedDict()
        self._stop_requested = False
        self.connection_state = "disconnected"
        self._fetch_lock = Lock()
        self._reconnecting = False

    def _set_engine_state(self, state):
        previous = self.engine_state
        self.engine_state = state
        if previous != state:
            self.trace.emit("AT_STATE", previous_state=previous, current_state=state)

    def _trace_context(self):
        metrics = self.fetch_diagnostics
        return {"current_state": getattr(self, "_connection_state", None),
                "engine_state": self.engine_state,
                "trigger_interval_seconds": self.expected_interval_seconds,
                "frame_timeout_seconds": AT4532_FRAME_TIMEOUT,
                "trigger_attempt": metrics.fetch_attempts,
                "fetch_attempt": metrics.fetch_attempts, "timeout_count": metrics.fetch_timeouts,
                "reconnect_count": metrics.reconnect_count,
                "queue_size": len(getattr(self.transport, "recovered_frames", [])),
                **self.diagnostic_context()}

    @property
    def connection_state(self):
        return self._connection_state

    @connection_state.setter
    def connection_state(self, value):
        previous = getattr(self, "_connection_state", None)
        self._connection_state = value
        if previous != value:
            self.trace.emit("AT_STATE", previous_state=previous, current_state=value)

    def _trace_payload(self, event, payload, **fields):
        from app.core.physical_trace import frame_fields

        self.trace.emit(event, **frame_fields(payload), **fields)

    def record_published(self, reading, session_id):
        digest = hashlib.sha256(bytes(reading.raw_payload.get("raw_bytes", []))).hexdigest()
        evidence = self._sample_evidence.get((digest, reading.received_timestamp.isoformat()), {})
        self.trace.emit("AT_SAMPLE_PUBLISHED", session_id=session_id,
                        received_timestamp=reading.received_timestamp.isoformat(),
                        device_timestamp_original=reading.raw_payload.get("device_timestamp_raw"),
                        frame_sha256=digest,
                        first_byte_monotonic=evidence.get("first_byte_monotonic"),
                        last_byte_monotonic=evidence.get("last_byte_monotonic"),
                        first_byte_utc=evidence.get("first_byte_utc"),
                        last_byte_utc=evidence.get("last_byte_utc"),
                        command=evidence.get("command"), tx_sent=evidence.get("tx_sent"),
                        frame_length=len(reading.raw_payload.get("raw_bytes", [])),
                        response_source=reading.raw_payload.get("response_source"),
                        temperatures_c=reading.temperatures_c, dedupe_result="accepted")

    def _configuration(self) -> SerialTransportConfiguration:
        if self.baud_rate != 19200:
            raise ValueError("O AT4532 LAB deve usar o baud 19200 confirmado no instrumento.")
        return SerialTransportConfiguration(
            port=self.port or "",
            baud_rate=19200,
            data_bits=8,
            parity="N",
            stop_bits=1,
            timeout_s=1,
            read_timeout_s=AT4532_FRAME_TIMEOUT,
            line_terminator="LF (0x0A)",
            framing="SCPI ASCII TX; ASCII simple or TCP-32 CP936 RX",
        )

    def _transport(self, configuration: SerialTransportConfiguration) -> SerialTransport:
        return At4532SerialTransport(configuration)

    def _response_type(self, payload: bytes) -> str | None:
        self._last_response_parser_error = None
        try:
            self.parser.parse_identity(payload)
            return "identity_response"
        except ProtocolResponseError:
            pass
        try:
            self.parser.parse(
                payload,
                allow_all_open=self.fetch_diagnostics.successful_fetches > 0
                and not self._reconnecting,
            )
            return "temperature_measurement"
        except ProtocolResponseError as exc:
            self._last_response_parser_error = {"code": exc.code, "message": str(exc)}
            return "unknown_response"

    def _wire_response_diagnostics(self, payload: bytes) -> dict[str, Any]:
        try:
            decoded, encoding = self.parser.decode_line(payload)
        except ProtocolResponseError as exc:
            return {
                "wire_encoding": "undecodable",
                "wire_decode_error": {"code": exc.code, "message": str(exc)},
            }
        return {
            "wire_encoding": encoding,
            "rx_text": decoded.replace("\r", "\\r").replace("\n", "\\n"),
        }

    async def _continue_after_identity_error(self, exc: SerialTransportError) -> bool:
        return self.allow_identity_fallback and exc.code == "protocol_timeout"

    def _normalize_payload(self, payload: bytes) -> DeviceReading:
        parsed = self.parser.parse(
            payload,
            allow_all_open=self.fetch_diagnostics.successful_fetches > 0
            and not self._reconnecting,
        )
        key = self._frame_key(parsed, payload)
        if parsed.frame_type == "TCP-32" and key in self._consumed_frames:
            self.duplicate_frames += 1
            self._trace_payload("AT_FRAME_DUPLICATE", payload, dedupe_result="duplicate",
                                device_timestamp_original=parsed.device_timestamp_raw)
            raise SerialTransportError("duplicate_frame", "Frame AT4532 já consumido.")
        if (
            parsed.device_timestamp is not None
            and self._latest_device_timestamp is not None
            and parsed.device_timestamp < self._latest_device_timestamp
        ):
            self._trace_payload("AT_FRAME_REJECTED", payload, dedupe_result="stale",
                                device_timestamp_original=parsed.device_timestamp_raw)
            raise SerialTransportError("stale_frame", "Frame AT4532 anterior à última medição.")
        reading = self.normalizer.normalize(parsed, payload)
        boundary = getattr(self.transport, "last_query_boundary", {})
        if boundary.get("timestamp_rx"):
            reading.received_timestamp = datetime.fromisoformat(boundary["timestamp_rx"])
        reading.raw_payload["response_source"] = boundary.get("response_source", "query")
        if parsed.frame_type == "TCP-32":
            self._consumed_frames[key] = None
            if len(self._consumed_frames) > 256:
                self._consumed_frames.popitem(last=False)
        if parsed.device_timestamp is not None:
            self._latest_device_timestamp = parsed.device_timestamp
        if parsed.frame_type == "TCP-32":
            self._measurement_validated = True
        self._sample_evidence[(key[1], reading.received_timestamp.isoformat())] = {
            "first_byte_monotonic": self.trace.first_rx,
            "last_byte_monotonic": self.trace.last_rx,
            "first_byte_utc": self.trace.first_rx_utc, "last_byte_utc": self.trace.last_rx_utc,
            "command": self.trace.command, "tx_sent": self.trace.tx_sent,
        }
        if len(self._sample_evidence) > 4096:
            self._sample_evidence.popitem(last=False)
        self._trace_payload("AT_FRAME_ACCEPTED", payload, dedupe_result="accepted",
                            device_timestamp_original=parsed.device_timestamp_raw,
                            received_timestamp=reading.received_timestamp.isoformat(),
                            temperatures_c=reading.temperatures_c)
        return reading

    @staticmethod
    def _frame_key(parsed: At4532ParsedFrame, payload: bytes) -> tuple[str, str]:
        return str(parsed.device_timestamp), hashlib.sha256(payload).hexdigest()

    def _accept_recovered_frame(self, payload: bytes) -> bool:
        try:
            parsed = self.parser.parse(
                payload,
                allow_all_open=(
                    self.fetch_diagnostics.successful_fetches > 0 and not self._reconnecting
                ),
            )
        except ProtocolResponseError:
            self._trace_payload("AT_FRAME_REJECTED", payload, reason="recovered_parser_rejected")
            return False
        if self._frame_key(parsed, payload) in self._consumed_frames:
            self.duplicate_frames += 1
            self._trace_payload("AT_FRAME_DUPLICATE", payload, dedupe_result="duplicate",
                                device_timestamp_original=parsed.device_timestamp_raw)
            return False
        return (
            self._latest_device_timestamp is None
            or parsed.device_timestamp is not None
            and parsed.device_timestamp >= self._latest_device_timestamp
        )

    async def _transaction(self, command: DocumentedCommand, *, expect_response: bool) -> bytes:
        previous_tx = self._last_command_tx_monotonic.get(command.name)
        try:
            response = await super()._transaction(command, expect_response=expect_response)
        except (SerialTransportError, ProtocolResponseError) as exc:
            boundary = getattr(self.transport, "last_query_boundary", {})
            payload = bytes(boundary.get("received_bytes", []))
            self._trace_payload(
                                "AT_TIMEOUT" if exc.code == "protocol_timeout"
                                else "AT_FRAME_REJECTED", payload, reason=exc.code,
                                command=command.request.decode("ascii").strip(),
                                tx_sent=boundary.get("tx_sent", False))
            raise
        boundary = getattr(self.transport, "last_query_boundary", {})
        if expect_response:
            self.transactions[-1]["tx_sent"] = boundary.get("tx_sent", True)
        if expect_response and boundary.get("response_source") == "recovered_frame":
            self.transactions[-1].update({
                "timestamp_tx": None, "tx_sent": False, "response_source": "recovered_frame",
                "interval_since_previous_tx_ms": None, "interval_since_previous_rx_ms": None,
            })
            if previous_tx is None:
                self._last_command_tx_monotonic.pop(command.name, None)
            else:
                self._last_command_tx_monotonic[command.name] = previous_tx
        return response

    async def _after_identity(self) -> None:
        self._primed_reading = None
        self._last_fetch_started_monotonic = None
        self._last_fetch_completed_monotonic = None

        if self.identity_status == "unconfirmed":
            reading = await self._query_reading()
            received = reading.raw_payload["channel_count_received"]
            valid = reading.raw_payload["valid_channels"]
            if received != 32 or valid < 1:
                raise ProtocolResponseError(
                    "Fallback de identidade exige TCP-32 após Celsius válido "
                    "com 32 canais e ao menos "
                    "uma temperatura numérica."
                )
            self.protocol_status = "verified_by_measurement"
            self._primed_reading = reading

    async def _query_reading(self) -> DeviceReading:
        # One bounded logical retry also serves connect/read/full probes. The continuous
        # reader retains its watchdog for persistent silence and physical failures.
        for attempt in range(2):
            try:
                return await self._query_reading_attempt()
            except SerialTransportError as exc:
                if (attempt or exc.code not in {
                    "protocol_timeout", "incomplete_frame", "incomplete_late_frame",
                    "duplicate_frame", "stale_frame",
                } or not self.transport or not self.transport.is_open):
                    raise
                if self.fetch_diagnostics.last_failure:
                    self.fetch_diagnostics.last_failure["recovery_reason"] = (
                        "isolated_trigger_timeout" if exc.code == "protocol_timeout"
                        else "logical_frame_recovery"
                    )
                if self.fetch_diagnostics.recovery_started is None:
                    self.fetch_diagnostics.recovery_started = (
                        self.fetch_diagnostics.last_rx
                        if self.fetch_diagnostics.last_rx is not None else self._connected_at
                    )
                self.trace.emit("AT_RECOVERY", reason=exc.code, recovery_kind="logical_retry")
                await self._wait_until_next_fetch_window()
        raise AssertionError("Unreachable logical retry")

    async def _query_reading_attempt(self) -> DeviceReading:
        metrics = self.fetch_diagnostics
        started = monotonic()
        if not isinstance(self.transport, At4532SerialTransport):
            self._set_engine_state("WAITING_FRAME")
        metrics.fetch_attempts += 1
        try:
            reading = await self._query_and_normalize()
        except (SerialTransportError, ProtocolResponseError) as exc:
            metrics.discarded_fetches += 1
            metrics.consecutive_fetch_failures += 1
            if isinstance(exc, UnexpectedResponseTypeError):
                metrics.unknown_responses += int(
                    exc.details["actual_response_type"] == "unknown_response"
                )
            if exc.code == "protocol_timeout":
                metrics.fetch_timeouts += 1
                metrics.consecutive_fetch_timeouts += 1
                self.trace.emit("AT_TIMEOUT", stage="trigger_attempt", reason=exc.code)
            transaction = self.transactions[-1] if self.transactions else {}
            metrics.last_failure = {
                "command": "SYST:UNIT CEL",
                "tx": transaction.get("tx_hex"),
                "rx": transaction.get("rx_hex"),
                "timestamp_tx": transaction.get("timestamp_tx"),
                "timestamp_rx": transaction.get("timestamp_rx"),
                "elapsed_ms": (monotonic() - started) * 1000,
                "bytes_received": transaction.get("bytes_received", 0),
                "error_code": exc.code,
                "port_open": bool(self.transport and self.transport.is_open),
                "attempt": metrics.fetch_attempts,
            }
            logger.warning(
                "AT4532 Celsius failure port=%s details=%s", self.port, metrics.last_failure
            )
            self.connection_state = "degraded"
            raise
        else:
            boundary = getattr(self.transport, "last_query_boundary", {})
            received = float(boundary.get("rx_monotonic", monotonic()))
            if metrics.last_rx is not None:
                metrics.maximum_gap_ms = max(
                    metrics.maximum_gap_ms, (received - metrics.last_rx) * 1000
                )
            if metrics.first_rx is None:
                metrics.first_rx = received
            metrics.last_rx = received
            metrics.successful_fetches += 1
            if metrics.recovery_started is not None:
                reading.raw_payload["communication_gap"] = {
                    "duration_ms": (received - metrics.recovery_started) * 1000,
                    "discarded_fetches_total": metrics.discarded_fetches,
                    "reconnects_total": metrics.reconnect_count,
                }
                metrics.recovery_started = None
            metrics.consecutive_reconnect_failures = 0
            metrics.consecutive_fetch_failures = 0
            self.connection_state = "connected"
            metrics.consecutive_fetch_timeouts = 0
            metrics.last_successful_fetch_at = reading.received_timestamp.isoformat()
            return reading
        finally:
            metrics.input_boundary_metrics = dict(
                getattr(self.transport, "synchronization_metrics", {})
            )
            self._set_engine_state("READY")
            # Failed cycles retain their TX anchor; wait before attempting another trigger.
            boundary = getattr(self.transport, "last_query_boundary", {})
            self._last_fetch_started_monotonic = boundary.get("tx_monotonic", started)
            self._last_fetch_completed_monotonic = monotonic()
            if boundary.get("tx_sent", True):
                metrics.last_tx = boundary.get("tx_monotonic", started)
                if metrics.first_tx is None:
                    metrics.first_tx = metrics.last_tx
            metrics.query_duration_ms += boundary.get(
                "query_duration_ms", (monotonic() - started) * 1000
            )

    async def _query_and_normalize(self) -> DeviceReading:
        payload = await self._transaction(self.protocol.temperatures, expect_response=True)
        if not payload.startswith(b"TCP-32,"):
            self._trace_payload("AT_FRAME_REJECTED", payload, reason="tcp32_required")
            raise ProtocolResponseError("O perfil Celsius exige frame TCP-32 completo.")
        reading = self._normalize_payload(payload)
        self._last_fetch_started_monotonic = self._last_command_tx_monotonic.get(
            self.protocol.temperatures.name
        )
        self._last_fetch_completed_monotonic = monotonic()
        raw = reading.raw_payload
        if raw["channel_count_received"] == 32 and raw["valid_channels"] >= 1:
            self.protocol_status = "verified_by_measurement"
        self.transactions[-1].update(
            {
                "wire_encoding": raw["wire_encoding"],
                "rx_text": raw["response_text"].replace("\r", "\\r").replace("\n", "\\n"),
                "frame_type": raw["frame_type"],
                "total_fields": raw["total_fields"],
                "parsed_channels": raw["channel_count_received"],
            }
        )
        self.transactions[-1]["parsed"] = {
            "channel_count_requested": 32,
            "channel_count_received": raw["channel_count_received"],
            "token_count": raw["token_count"],
            "tokens": raw["tokens"],
            "valid_channels": raw["valid_channels"],
            "unavailable_channels": raw["unavailable_channels"],
            "open_channels": raw["open_channels"],
            "channels": raw["channels"],
            "valid_channel_results": raw["valid_channel_results"],
            "unknown_tokens": raw["unknown_tokens"],
            "wire_encoding": raw["wire_encoding"],
            "frame_type": raw["frame_type"],
            "total_fields": raw["total_fields"],
            "metadata_fields_raw": raw["metadata_fields_raw"],
            "device_timestamp_raw": raw["device_timestamp_raw"],
            "device_timestamp_iso": raw["device_timestamp_iso"],
            "ambient_temperature_raw": raw["ambient_temperature_raw"],
            "ambient_temperature_c": raw["ambient_temperature_c"],
            "primary_channel_fields_raw": raw["primary_channel_fields_raw"],
            "auxiliary_fields_raw": raw["auxiliary_fields_raw"],
            "raw_bytes": raw["raw_bytes"],
            "raw_hex": raw["raw_hex"],
            "observed_terminator": raw["observed_terminator"],
            "frame_count": raw["frame_count"],
            "normalized_reading": reading.model_dump(mode="json"),
        }
        transaction = self.transactions[-1]
        logger.info(
            "AT4532 Celsius diagnostic sample=%s tx=%s rx=%s interval_tx_ms=%s "
            "interval_rx_ms=%s duration_ms=%s bytes=%s buffer_pending=%s "
            "buffer_drained=%s frame=%s encoding=%s parsed_channels=%s timeout=%s",
            transaction.get("sample_sequence"),
            transaction.get("timestamp_tx"),
            transaction.get("timestamp_rx"),
            transaction.get("interval_since_previous_tx_ms"),
            transaction.get("interval_since_previous_rx_ms"),
            transaction.get("query_duration_ms"),
            transaction.get("bytes_received"),
            transaction.get("buffer_pending_before_tx_bytes"),
            transaction.get("buffer_drained_bytes"),
            transaction.get("frame_type"),
            transaction.get("wire_encoding"),
            transaction.get("parsed_channels"),
            transaction.get("timeout"),
        )
        return reading

    async def _wait_until_next_fetch_window(self) -> None:
        if isinstance(self.transport, At4532SerialTransport):
            # The real AT transport owns the atomic RX/guard/TX boundary. It may
            # deliver a queued reading immediately without waiting or sending Celsius.
            return
        if (
            self._last_fetch_started_monotonic is None
            or self._last_fetch_completed_monotonic is None
        ):
            return
        next_fetch_at = max(
            self._last_fetch_started_monotonic + self.expected_interval_seconds,
            self._last_fetch_completed_monotonic + self.continuous_read_guard_seconds,
        )
        remaining = next_fetch_at - monotonic()
        if remaining > 0:
            logger.info(
                "AT4532 cadence wait anchor=max(previous_fetch_started+interval,"
                "previous_fetch_completed+guard) measurement_interval_s=%.3f "
                "post_rx_guard_s=%.3f wait_s=%.3f",
                self.expected_interval_seconds,
                self.continuous_read_guard_seconds,
                remaining,
            )
            await asyncio.sleep(remaining)

    def watchdog_windows(self) -> tuple[float, float]:
        # Include configured polling, wire time and the observed instrument latency.
        metrics = self.fetch_diagnostics
        observed = metrics.query_duration_ms / max(metrics.fetch_attempts, 1) / 1000
        wire = AT4532_PHYSICAL_FRAME_BYTES * AT4532_SERIAL_BITS_PER_BYTE / 19200
        cycle = max(
            self.expected_interval_seconds,
            wire + self.continuous_read_guard_seconds,
            observed + self.continuous_read_guard_seconds,
        )
        return max(5.0, cycle * 2), max(15.0, cycle * 6)

    async def connect(self) -> None:
        self.connection_state = "recovering" if self._reconnecting else "connecting"
        self.transport = self.transport or self._transport(self._configuration())
        if isinstance(self.transport, At4532SerialTransport):
            self.transport.trace = self.trace
            self.transport.post_rx_guard_s = self.continuous_read_guard_seconds
            self.transport.trigger_interval_s = self.expected_interval_seconds
            self.transport.on_trigger_write = lambda: self._set_engine_state("WAITING_FRAME")
            self.transport.accept_recovered_frame = self._accept_recovered_frame
        try:
            if self._reconnecting and self._measurement_validated:
                await self.transport.open()
                self._connected_at = monotonic()
                self._primed_reading = None
                self._primed_reading = await self._query_reading()
            else:
                await super().connect()
        except (SerialTransportError, ProtocolResponseError):
            self.connection_state = "recovering" if self._reconnecting else "disconnected"
            raise
        self.connection_state = "connected"

    async def disconnect(self) -> None:
        # Failed recovery handshakes must not release the port lease or stop retries.
        if self._reconnecting:
            if self.transport:
                await self._close_for_recovery()
            return
        await super().disconnect()
        self.connection_state = "disconnected"

    async def _close_for_recovery(self) -> None:
        if isinstance(self.transport, SerialTransport):
            await self.transport.close(release=False)
        elif self.transport:
            await self.transport.close()

    async def _read_once(self) -> DeviceReading:
        # Cadence and the complete transaction share one lock, including diagnostic callers.
        async with self._fetch_lock:
            if self._primed_reading is not None:
                reading = self._primed_reading
                self._primed_reading = None
                return reading
            await self._wait_until_next_fetch_window()
            return await self._query_reading()

    async def stop_reading(self) -> None:
        self._stop_requested = True
        await super().stop_reading()

    async def _recover_connection(self) -> None:
        metrics = self.fetch_diagnostics
        self._reconnecting = True
        self.connection_state = "recovering"
        try:
            while not self._stop_requested:
                # Capped exponential backoff; keep the runtime and session even after
                # persistent failure. The same instrument can return without operator action.
                await asyncio.sleep(min(30, 2 ** min(metrics.consecutive_reconnect_failures, 5)))
                if self._stop_requested:
                    return
                metrics.reconnect_count += 1
                self.trace.emit("AT_RECONNECT", outcome="attempt")
                try:
                    await self._close_for_recovery()
                    await self.connect()
                    # A successful open/IDN is not proof of acquisition recovery.
                    if self._primed_reading is None:
                        self._primed_reading = await self._read_once()
                    self._reading = not self._stop_requested
                    self.trace.emit("AT_RECONNECT", outcome="measurement_recovered")
                    return
                except (SerialTransportError, ProtocolResponseError) as exc:
                    metrics.reconnect_failures += 1
                    metrics.consecutive_reconnect_failures += 1
                    self.trace.emit("AT_RECONNECT", outcome="failed", reason=exc.code)
                    self.connection_state = "recovering"
                    logger.warning(
                        "AT4532 automatic recovery failed port=%s attempt=%s error=%s",
                        self.port,
                        metrics.reconnect_count,
                        exc,
                    )
        finally:
            self._reconnecting = False

    async def start_reading(self) -> AsyncIterator[DeviceReading]:
        """One persistent reader; bad frames never terminate the acquisition session."""
        self._reading = True
        self._stop_requested = False
        try:
            while self._reading and not self._stop_requested:
                try:
                    reading = await self._read_once()
                except (SerialTransportError, ProtocolResponseError) as exc:
                    self.read_errors += 1
                    if self._stop_requested:
                        break
                    metrics = self.fetch_diagnostics
                    last_valid = (
                        metrics.last_rx if metrics.last_rx is not None else self._connected_at
                    )
                    if metrics.recovery_started is None:
                        metrics.recovery_started = last_valid
                    gap = monotonic() - last_valid
                    metrics.maximum_gap_ms = max(metrics.maximum_gap_ms, gap * 1000)
                    _, hard = self.watchdog_windows()
                    port_open = bool(self.transport and self.transport.is_open)
                    physical_loss = not port_open or (
                        isinstance(exc, SerialTransportError)
                        and exc.code not in {
                            "protocol_timeout", "incomplete_frame", "incomplete_late_frame",
                            "duplicate_frame", "stale_frame",
                        }
                    )
                    # A single delayed query is not physical loss, even after a long
                    # scheduling gap. Retry through transport resync before reopening.
                    exhausted = gap >= hard and metrics.consecutive_fetch_failures >= 3
                    reason = (
                        "port_closed"
                        if not port_open
                        else (
                            "physical_serial_error"
                            if physical_loss
                            else "watchdog_expired"
                            if exhausted
                            else "isolated_trigger_timeout"
                            if exc.code == "protocol_timeout"
                            else "invalid_frame"
                        )
                    )
                    if metrics.last_failure:
                        metrics.last_failure["recovery_reason"] = reason
                    self.trace.emit("AT_RECOVERY", reason=reason, recovery_kind="watchdog",
                                    physical_loss=physical_loss, exhausted=exhausted)
                    self.connection_state = (
                        "recovering" if physical_loss or exhausted else "degraded"
                    )
                    if physical_loss or exhausted:
                        await self._recover_connection()
                    continue
                self.connection_state = "connected"
                self.last_message_at = reading.received_timestamp
                self._read_count += 1
                yield reading
        finally:
            self._reading = False
            logger.info(
                "AT4532 acquisition stopped port=%s metrics=%s",
                self.port,
                self.fetch_diagnostics.snapshot(monotonic()),
            )

    async def get_status(self) -> DeviceStatus:
        self.fetch_diagnostics.input_boundary_metrics = dict(
            getattr(self.transport, "synchronization_metrics", {})
        )
        status = await super().get_status()
        active = self.connection_state in {"connected", "degraded", "recovering"}
        return status.model_copy(update={"state": self.connection_state, "connected": active})

    def input_boundary_diagnostics(self) -> dict:
        if isinstance(self.transport, At4532SerialTransport):
            return {**self.transport.input_boundary_diagnostics(),
                    "duplicate_frames": self.duplicate_frames}
        return {}

    async def get_device_information(self) -> DeviceInformation:
        information = await super().get_device_information()
        information.capabilities.update(
            {
                "identity_fallback_allowed": self.allow_identity_fallback,
                "association_source": self.association_source,
                "polling_anchor": "actual_celsius_tx_with_frame_boundary_and_post_rx_guard",
                "trigger_command": "SYST:UNIT CEL",
                "trigger_interval_seconds": self.expected_interval_seconds,
                "frame_timeout_seconds": AT4532_FRAME_TIMEOUT,
                "engine_state": self.engine_state,
                "continuous_read_guard_seconds": self.continuous_read_guard_seconds,
                "physical_frame_bytes": AT4532_PHYSICAL_FRAME_BYTES,
            }
        )
        return information


class Gpm8213UsbSerialAdapter(_DocumentedProtocolAdapter):
    equipment = "GW Instek GPM-8213"
    manufacturer = "GW Instek"
    model = "GPM-8213"
    expected_interval_seconds = 1.0
    protocol = Gpm8213Protocol()
    parser = Gpm8213Parser()
    normalizer = Gpm8213Normalizer()

    def __init__(
        self, port: str | None, baud_rate: int | None, transport: SerialTransport | None = None,
        *, usb_identity: dict | None = None,
    ) -> None:
        super().__init__(port, baud_rate, transport)
        from app.adapters.usb_identity import UsbIdentityResolver

        self.usb_resolver = UsbIdentityResolver(usb_identity)
        self._injected_transport = transport is not None
        self._stop_requested = False
        self._reconnecting = False
        self.connection_state = "disconnected"
        self.recovery_status = {"attempts": 0, "consecutive_failures": 0, "cause": None,
                                "port_available": None, "last_valid_at": None}
        self._last_recovery_log = 0.0
        self.number_requested = 8
        self.number_reported: int | None = None
        self.headers_requested = list(self.protocol.item_functions)
        self.headers_reported: list[str] = []
        self._headers: list[str] = []

    async def connect(self) -> None:
        if not self._injected_transport:
            try:
                port = await self.usb_resolver.resolve(
                    self.port or "", recovering=self._reconnecting,
                )
            finally:
                self.recovery_status["port_available"] = self.usb_resolver.last_available
            if port != self.port:
                if self.transport:
                    await self.transport.close()
                self.transport = None
                self.port = port
            self.recovery_status["port"] = self.port
        await super().connect()
        # Identity/configuration success alone is not a new measurement.
        self.connection_state = "recovering" if self._reconnecting else "connected"

    async def disconnect(self) -> None:
        if not self._reconnecting:
            self._stop_requested = True
        await super().disconnect()
        self.connection_state = "disconnected"

    async def stop_reading(self) -> None:
        self._stop_requested = True
        await super().stop_reading()

    def _record_recovery_failure(self, exc):
        metrics = self.recovery_status
        metrics["consecutive_failures"] += 1
        code = getattr(exc, "code", "protocol_response_invalid")
        changed = metrics["cause"] != code
        metrics.update(cause=code, port=self.port, message=str(exc)[:256])
        self.connection_state = "recovering"
        if changed or monotonic() - self._last_recovery_log >= 60:
            logger.warning("GPM recovery port=%s cause=%s attempts=%s available=%s last_valid=%s",
                           self.port, code, metrics["attempts"], metrics["port_available"],
                           metrics["last_valid_at"])
            self._last_recovery_log = monotonic()

    async def start_reading(self) -> AsyncIterator[DeviceReading]:
        self._reading = True
        self._stop_requested = False
        needs_connect = False
        scheduled = datetime.now(UTC)
        try:
            while not self._stop_requested:
                started = monotonic()
                actual = datetime.now(UTC)
                self.cycle_timing = {
                    "scheduled_at": scheduled.isoformat(),
                    "started_at": actual.isoformat(),
                }
                try:
                    if needs_connect:
                        delay = min(30, 2 ** min(self.recovery_status["consecutive_failures"], 5))
                        self.recovery_status["next_attempt_delay_seconds"] = delay
                        await asyncio.sleep(delay)
                        if self._stop_requested:
                            break
                        self.recovery_status["attempts"] += 1
                        self._reconnecting = True
                        try:
                            await self.connect()
                        finally:
                            self._reconnecting = False
                        self._reading = True
                    self.cycle_timing["transaction_started_at"] = datetime.now(UTC).isoformat()
                    reading = await self._read_once()
                    self.cycle_timing["transaction_finished_at"] = (
                        reading.received_timestamp.isoformat()
                    )
                    self.cycle_timing["result"] = "ok"
                except (SerialTransportError, ProtocolResponseError) as exc:
                    self.cycle_timing["result"] = type(exc).__name__
                    self.read_errors += 1
                    self._record_recovery_failure(exc)
                    if self.transport:
                        try:
                            await self.transport.close()
                        except SerialTransportError as close_exc:
                            self._record_recovery_failure(close_exc)
                    needs_connect = True
                    continue
                needs_connect = False
                self.connection_state = "connected"
                self.last_message_at = reading.received_timestamp
                self.recovery_status.update(
                    consecutive_failures=0,
                    cause=None,
                    message=None,
                    last_valid_at=reading.received_timestamp.isoformat(),
                    next_attempt_delay_seconds=0,
                )
                self._read_count += 1
                scheduled = actual + timedelta(seconds=self.expected_interval_seconds)
                yield reading
                remaining = self.expected_interval_seconds - (monotonic() - started)
                if remaining > 0:
                    await asyncio.sleep(remaining)
        finally:
            self._reading = False

    async def get_status(self) -> DeviceStatus:
        status = await super().get_status()
        return status.model_copy(update={"state": self.connection_state,
            "reading": self._reading and self.connection_state == "connected"})

    def _configuration(self) -> SerialTransportConfiguration:
        # USB is documented as CDC and does not expose a baud setting in the USB table.
        # 9600 is the documented RS-232 default and is only a host API placeholder for CDC.
        host_baud = self.baud_rate or 9600
        return SerialTransportConfiguration(
            port=self.port or "",
            baud_rate=host_baud,
            data_bits=8,
            parity="N",
            stop_bits=1,
            timeout_s=1,
            read_timeout_s=2,
            line_terminator="CR+LF (0x0D 0x0A)",
            framing="SCPI ASCII over USB CDC",
        )

    def _transport(self, configuration: SerialTransportConfiguration) -> SerialTransport:
        return Gpm8213SerialTransport(configuration)

    async def _after_identity(self) -> None:
        await self._transaction(self.protocol.number_set, expect_response=False)
        count_payload = await self._transaction(self.protocol.number_query, expect_response=True)
        self.number_reported = self.parser.parse_item_count(count_payload)
        self.transactions[-1]["parsed"] = {
            "number_requested": self.number_requested,
            "number_reported": self.number_reported,
            "headers_requested": self.headers_requested,
        }
        if self.number_reported != self.number_requested:
            raise ProtocolResponseError(
                f"Quantidade NUMERIC não aceita: requested={self.number_requested}, "
                f"reported={self.number_reported}."
            )
        for command in self.protocol.items:
            await self._transaction(command, expect_response=False)
        header_payload = await self._transaction(self.protocol.header_query, expect_response=True)
        self.headers_reported = [
            field.strip() for field in _single_ascii_line(header_payload, b"\r\n").split(",")
        ]
        self._headers = self.parser.parse_headers(header_payload, self.number_reported)
        self.transactions[-1]["parsed"] = {
            "number_requested": self.number_requested,
            "number_reported": self.number_reported,
            "headers_requested": self.headers_requested,
            "headers_reported": self.headers_reported,
            "canonical_headers": self._headers,
        }

    def _response_type(self, payload: bytes) -> str | None:
        return self.parser.classify(payload)

    def _normalize_payload(self, payload: bytes) -> DeviceReading:
        if not self._headers:
            raise ProtocolResponseError("HEADER? deve ser validado antes de VALUE?.")
        parsed = self.parser.parse(payload, self._headers)
        raw_fields = [field.strip() for field in _single_ascii_line(payload, b"\r\n").split(",")]
        raw_values = dict(zip(self.headers_reported, raw_fields, strict=True))
        parsed_values = {
            "Vrms": parsed.get("voltage"),
            "Irms": parsed.get("current"),
            "P": parsed.get("power"),
            "VA": parsed.get("apparent_power"),
            "VHz": parsed.get("voltage_frequency"),
            "PF": parsed.get("power_factor"),
            "VAR": parsed.get("reactive_power"),
            "IHz": parsed.get("current_frequency"),
        }
        return self.normalizer.normalize(
            parsed,
            self.parser.units,
            {
                "response_ascii": payload.decode("ascii", "backslashreplace"),
                "response_hex": payload.hex(" ").upper(),
                "number_requested": self.number_requested,
                "number_reported": self.number_reported,
                "headers_requested": self.headers_requested,
                "headers_reported": self.headers_reported,
                "raw_values": raw_values,
                "parsed_values": parsed_values,
            },
        )

    async def _read_once(self) -> DeviceReading:
        payload = await self._transaction(self.protocol.measurements, expect_response=True)
        reading = self._normalize_payload(payload)
        self.transactions[-1]["parsed"] = {
            "number_requested": self.number_requested,
            "number_reported": self.number_reported,
            "headers_requested": self.headers_requested,
            "headers_reported": self.headers_reported,
            "raw_values": reading.raw_payload["raw_values"],
            "parsed_values": reading.raw_payload["parsed_values"],
            "normalized_reading": reading.model_dump(mode="json"),
        }
        values = reading.raw_payload["parsed_values"]
        logger.debug(
            "GPM measurement Vrms=%s Irms=%s P=%s VA=%s VHz=%s PF=%s VAR=%s IHz=%s",
            values["Vrms"],
            values["Irms"],
            values["P"],
            values["VA"],
            values["VHz"],
            values["PF"],
            values["VAR"],
            values["IHz"],
        )
        logger.debug("parser success equipment=%s command=measurements", self.equipment)
        return reading


At4532Adapter = At4532SerialAdapter
Gpm8213Adapter = Gpm8213UsbSerialAdapter


def transport_configuration_from_metadata(
    port: str, baud_rate: int, metadata: Mapping[str, Any]
) -> SerialTransportConfiguration | None:
    serial_settings = metadata.get("serial", {})
    required = ("data_bits", "parity", "stop_bits", "timeout_s", "read_timeout_s")
    if any(serial_settings.get(key) is None for key in required):
        return None
    return SerialTransportConfiguration(
        port=port,
        baud_rate=baud_rate,
        data_bits=int(serial_settings["data_bits"]),
        parity=str(serial_settings["parity"]),
        stop_bits=float(serial_settings["stop_bits"]),
        timeout_s=float(serial_settings["timeout_s"]),
        read_timeout_s=float(serial_settings["read_timeout_s"]),
        line_terminator=serial_settings.get("line_terminator"),
        framing=serial_settings.get("framing"),
    )
