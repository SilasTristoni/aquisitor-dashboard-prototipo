import asyncio
from time import monotonic

import pytest
from pydantic import ValidationError

from app.adapters.cadence import SessionCadence
from app.schemas.contracts import SessionCreate
from app.services.acquisition import AcquisitionService, DeviceRuntime


@pytest.mark.asyncio
async def test_switching_connected_instrument_wakes_old_deadline_and_restores_idle():
    service = AcquisitionService()
    adapter = SessionCadence()
    adapter.expected_interval_seconds = 60
    runtime = DeviceRuntime(adapter=adapter)
    service.runtimes[7] = runtime
    started = monotonic()
    cycle = asyncio.create_task(adapter.wait_for_next_cycle(started))
    await asyncio.sleep(0)
    service.prepare_interval(7, 250)
    await asyncio.wait_for(cycle, 2)
    assert monotonic() - started >= 0.25
    runtime.session_id = 13
    service.finish_interval_preparation([7])
    assert adapter.expected_interval_seconds == 0.25
    await service.detach_session(7)
    assert adapter.expected_interval_seconds == 60
    service.prepare_interval(7, 2000)
    service.finish_interval_preparation([7])
    assert adapter.expected_interval_seconds == 60


def test_source_interval_contract_keeps_omission_and_rejects_invalid_periods():
    assert "sample_interval_ms" not in SessionCreate(device_id=1, name="test").model_fields_set
    for ms in [250, 500, 1000, 2000, 3000, 5000, 10000, 15000, 30000, 60000]:
        session = SessionCreate(
            device_id=1, name="test", electrical_interval_ms=ms, thermal_interval_ms=3000
        )
        assert (session.electrical_interval_ms, session.thermal_interval_ms) == (ms, 3000)
    with pytest.raises(ValidationError):
        SessionCreate(device_id=1, name="test", thermal_interval_ms=1)
