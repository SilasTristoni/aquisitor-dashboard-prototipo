import asyncio
import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_pending_persistence import make_pending_service

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models import AlertEvent, AlertRule, Device, ElectricalSample
from app.services.acquisition import AcquisitionService
from app.services.pending_persistence import pending_sample_persistence
from app.services.period_documents import _segments
from app.services.period_reporting import stream_gap_limit


@pytest.mark.parametrize("protocol", ["wh_xl32_modbus", "gpm8213_serial"])
def test_cadence_round_trip_and_preservation(client, auth_headers, protocol):
    response = client.post(
        "/api/v1/devices",
        headers=auth_headers,
        json={
            "name": "Bancada virtual",
            "protocol": protocol,
            "port": "VIRTUAL-TEST",
            "metadata": {"tag": "synthetic"},
        },
    )
    assert response.status_code == 201, response.text
    device_id = response.json()["id"]
    for seconds in [1, 2, 3, 5]:
        url = f"/api/v1/devices/{device_id}/cadence/{seconds}"
        assert client.patch(url).status_code == 401
        saved = client.patch(url, headers=auth_headers)
        assert saved.status_code == 200
        assert saved.json()["metadata"]["tag"] == "synthetic"
        with SessionLocal() as db:
            adapter = AcquisitionService()._adapter_for(db.get(Device, device_id))
            assert adapter.expected_interval_seconds == seconds
    assert (
        client.patch(f"/api/v1/devices/{device_id}/cadence/0", headers=auth_headers).status_code
        == 422
    )


def test_slow_sampling_does_not_redefine_expected_cadence_or_change_visual_values():
    at = datetime(2026, 11, 25, tzinfo=UTC)
    session = {
        "devices": [{"protocol": "wh_xl32_modbus", "role": "temperature", "cadence_ms": 1000}]
    }
    rows = [
        {"timestamp": at + timedelta(seconds=i * 11), "v": v}
        for i, v in enumerate([0, None, -5, 210, 100])
    ]
    assert stream_gap_limit(rows, session, "thermal") == 2.6
    assert _segments(rows, "v") == [[rows[0], rows[2], rows[3], rows[4]]]


@pytest.mark.asyncio
async def test_blocked_commit_keeps_reader_live_until_bounded_queue_and_drains_in_order(
    client, monkeypatch
):
    service, ids, session_id = make_pending_service()
    device_id = ids[0]
    runtime = service.runtimes[device_id]
    base = runtime.buffer[0]
    runtime.buffer.clear()
    full = asyncio.Event()
    entered = threading.Event()
    release = threading.Event()
    produced = []
    written = service._write_batch
    monkeypatch.setattr(get_settings(), "measurement_batch_size", 2)

    def wait_for_disk(*args):
        entered.set()
        assert release.wait(10)
        written(*args)

    class Source:
        async def start_reading(self):
            for i in range(12):
                when = base.received_timestamp + timedelta(seconds=i)
                produced.append(i)
                if i == 7:
                    full.set()
                yield base.model_copy(update={"received_timestamp": when, "power_w": float(i)})
                await asyncio.sleep(0)

    runtime.adapter = Source()
    monkeypatch.setattr(service, "_write_batch", wait_for_disk)
    with SessionLocal() as db:
        db.add(
            AlertRule(
                device_id=device_id, metric="power", operator=">", threshold=5, cooldown_seconds=60
            )
        )
        db.commit()
    async with pending_sample_persistence(service):
        producer = asyncio.create_task(service._read_loop(device_id, runtime))
        try:
            await asyncio.wait_for(full.wait(), 3)
            assert await asyncio.to_thread(entered.wait, 3)
            assert len(produced) == len(runtime.buffer) == 8
            assert runtime.last_publish_at is not None and runtime.persisted_count == 0
        finally:
            release.set()
        await asyncio.wait_for(producer, 5)
        await service._flush(device_id, runtime)
    with SessionLocal() as db:
        rows = list(
            db.scalars(
                select(ElectricalSample)
                .where(ElectricalSample.session_id == session_id)
                .order_by(ElectricalSample.sequence)
            )
        )
        assert [row.active_power_w for row in rows] == list(range(12))
        assert [row.sequence for row in rows] == list(range(1, 13))
        alert = db.scalars(select(AlertEvent).where(AlertEvent.session_id == session_id)).one()
        assert alert.measured_value == 6
        assert alert.timestamp == rows[6].received_timestamp
    assert runtime.buffer == []


def test_workbook_chart_joins_only_finite_observations_within_each_session():
    from openpyxl import Workbook
    from openpyxl.utils.cell import range_boundaries

    from app.services.period_workbook import _add_curve_chart

    wb = Workbook()
    sheet = wb.active
    sheet.append(["session", "elapsed", "electrical", "thermal", "W", "T25"])
    for session_id in (3, 4):
        for second, power, temperature in [(0, 0, -25), (3, None, None), (20, 195, 210)]:
            sheet.append([session_id, second / 86400, second, second, power, temperature])
    _add_curve_chart(sheet, [25], "H1", "synchronized", True)
    data = wb.worksheets[1]
    ranges = []
    for chart in sheet._charts[0]._charts:
        assert chart.scatterStyle == "lineMarker" and not chart.visible_cells_only
        for series in chart.series:
            assert series.smooth is False
            ref = series.yVal.numRef.f.split("!")[-1]
            col, first, _, last = range_boundaries(ref)
            ranges.append([data.cell(row, col).value for row in range(first, last + 1)])
    assert ranges == [[-25, 210], [-25, 210], [0, 195], [0, 195]]
    assert sheet.cell(3, 5).value is None and sheet.cell(3, 6).value is None
