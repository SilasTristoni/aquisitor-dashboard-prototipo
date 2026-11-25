import asyncio
import struct

import pytest

from app.adapters.wh_xl32 import WhXl32Adapter, address, crc16, request, response, temperature


def test_capture():
    assert request(1, 0, 1) == bytes.fromhex("010300000001840a")
    assert response(bytes.fromhex("01030200023985"), 1, 1) == b"\x00\x02"
    assert [address(i) for i in (1, 25, 32)] == [18, 498, 638]
    assert temperature(bytes.fromhex("315741b8")) == (23.024091720581055, "good")
    assert temperature(bytes.fromhex("a9dc41b8")) == (23.08293914794922, "good")
    assert temperature(bytes.fromhex("4f8047c3")) == (None, "open_sensor")


@pytest.mark.parametrize(
    "frame",
    ["018402098097", "01830210f09c", "018302c0f1", "01030200028539", "010302", "0103020002398500"],
)
def test_reject_malformed(frame):
    with pytest.raises(ValueError):
        response(bytes.fromhex(frame), 1, 1)


def words(value):
    raw = struct.pack(">f", value)
    return raw[2:] + raw[:2]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite(value):
    assert temperature(words(value)) == (None, "invalid")


class Instrument:
    def __init__(self, **kwargs):
        self.is_open = True
        self.pending = bytearray()
        self.received = []
        self.all_open = False
        self.reject = False

    @property
    def in_waiting(self):
        return len(self.pending)

    def write(self, cmd):
        unit, function, start, count = struct.unpack(">BBHH", cmd[:6])
        assert function == 3 and cmd[-2:] == crc16(cmd[:6])
        self.received.append((start, count))
        data = bytearray(2 * count)
        for channel in range(1, 33):
            offset = 2 * (address(channel) - start)
            if 0 <= offset <= len(data) - 4:
                value = (
                    bytes.fromhex("4f8047c3")
                    if self.all_open or channel < 25
                    else words(channel - 50 if channel == 25 else channel * 10)
                )
                data[offset : offset + 4] = value
        body = bytes([unit, 3, len(data)]) + data
        self.pending.extend(body + (b"00" if self.reject else crc16(body)))
        return len(cmd)

    def read(self, count):
        count = min(count, 3)
        data = self.pending[:count]
        del self.pending[:count]
        return data

    def close(self):
        self.is_open = False


@pytest.mark.parametrize("grouped", [False, True])
def test_serial_sweep(grouped):
    async def run():
        adapter = WhXl32Adapter("COM-TEST", unit=7, grouped=grouped, serial_factory=Instrument)
        await adapter.connect()
        try:
            result = await adapter.sweep()
            assert result.temperatures_c == [None] * 24 + [-25] + [10 * c for c in range(26, 33)]
            assert result.power_w is None and result.device_timestamp is None
            metrics = adapter.last_scan_metrics
            assert metrics["scans_complete"] == 1 and metrics["valid_channels"] == 8
            assert metrics["open_channels"] == 24 and metrics["scan_p95_ms"] > 0
            port = adapter.transport.connection
            port.all_open = True
            assert (await adapter.sweep()).channel_quality == ["open_sensor"] * 32
            port.reject = True
            with pytest.raises(ValueError, match="CRC"):
                await adapter.sweep()
            assert adapter.last_scan_metrics["invalid_crc"] == 1
            assert adapter.last_scan_metrics["scans_partial"] == 0
        finally:
            await adapter.disconnect()
        assert not port.is_open

    asyncio.run(run())


def test_combined_session_persists_wh_channels(client, auth_headers, monkeypatch):
    from sqlalchemy import select
    from test_partial_combined_acquisition import PhysicalStreamFixtureAdapter

    from app.core.database import SessionLocal
    from app.models import ElectricalSample, TemperatureChannelValue, TemperatureSample
    from app.services.acquisition import acquisition_service

    factory = acquisition_service._adapter_for

    def adapter_for(device):
        if device.protocol == "gpm8213_serial":
            return PhysicalStreamFixtureAdapter("electrical")
        adapter = factory(device)
        adapter.transport.serial_factory = Instrument
        return adapter

    monkeypatch.setattr(acquisition_service, "_adapter_for", adapter_for)
    devices = client.get("/api/v1/devices", headers=auth_headers).json()
    electrical = next(d["id"] for d in devices if d["protocol"] == "gpm8213_serial")
    payload = {
        "name": "Termômetro sintético",
        "protocol": "wh_xl32_modbus",
        "port": "COM-TEST",
        "metadata": {"modbus_address": 13},
    }
    created = client.post("/api/v1/devices", headers=auth_headers, json=payload)
    assert created.status_code == 201
    device = created.json()
    assert device["baud_rate"] == 19200 and device["model"] == "WH-XL-32"
    thermal = device["id"]
    diag = client.post(f"/api/v1/devices/{thermal}/test", headers=auth_headers)
    assert diag.json()["detected_channels"] == 32
    started = client.post(
        "/api/v1/sessions",
        headers=auth_headers,
        json={
            "name": "R7 sintético",
            "temperature_device_id": thermal,
            "electrical_device_id": electrical,
        },
    )
    assert started.status_code == 201, started.text
    sid = started.json()["id"]
    import time

    time.sleep(1.4)
    live = client.get("/api/v1/acquisition/combined-status", headers=auth_headers).json()
    assert live["thermal"]["device_id"] == thermal
    assert live["thermal"]["last_reading"]["temperatures_c"][24] == -25
    assert live["electrical"]["last_reading"]["power_w"] == pytest.approx(17.688)
    assert client.post(f"/api/v1/sessions/{sid}/finish", headers=auth_headers).status_code == 200
    with SessionLocal() as db:
        sample = db.scalar(select(TemperatureSample).where(TemperatureSample.session_id == sid))
        values = db.scalars(
            select(TemperatureChannelValue)
            .where(TemperatureChannelValue.sample_id == sample.id)
            .order_by(TemperatureChannelValue.channel)
        ).all()
        assert [v.temperature_c for v in values] == [None] * 24 + [-25] + [
            10 * c for c in range(26, 33)
        ]
        assert db.scalar(select(ElectricalSample).where(ElectricalSample.session_id == sid))


def test_failed_group_reopens_individual_without_emitting_bad_sample():
    class RejectBlock(Instrument):
        def write(self, cmd):
            self.reject = int.from_bytes(cmd[4:6], "big") > 2
            return super().write(cmd)

    async def run():
        adapter = WhXl32Adapter("COM-TEST", grouped=True, serial_factory=RejectBlock)
        await adapter.connect()
        stream = adapter.start_reading()
        try:
            first = await asyncio.wait_for(anext(stream), 6)
            assert first.raw_payload["strategy"] == "individual"
            assert first.temperatures_c[24] == -25 and adapter.errors == 1
        finally:
            await stream.aclose()
            await adapter.disconnect()

    asyncio.run(run())


def test_bench_read_32_registers_and_exception_framing():
    frame = bytes.fromhex(
        "01034000020000000000013FF6461C3FF6461CFF5CC479FF5CC4790000000000000000"
        "000000004F8047C300020000000000013FF6461C3FF6461CFF5CC479FF5CC47900D4"
    )
    data = response(frame, 1, 32)
    assert len(data) == 64 and data[36:40] == bytes.fromhex("4f8047c3")
    for raw in ("018402098097", "01830210f09c"):
        observed = bytes.fromhex(raw)
        assert crc16(observed[:-2]) == observed[-2:]
        with pytest.raises(ValueError):
            response(observed, 1, 2)


@pytest.mark.parametrize("unit,function,count", [(2,3,4),(1,4,4),(1,3,2)])
def test_crc_alone_does_not_validate_response(unit, function, count):
    body = bytes([unit, function, count, 0, 0, 0, 0])
    with pytest.raises(ValueError):
        response(body + crc16(body), 1, 2)


def test_unit_and_channel_boundaries():
    for unit in (0, 248):
        with pytest.raises(ValueError):
            request(unit, 18, 2)
    for channel in (0, 33):
        with pytest.raises(ValueError):
            address(channel)
