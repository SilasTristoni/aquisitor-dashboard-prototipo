import asyncio
import errno
import threading
import time
from pathlib import Path
from urllib.parse import quote

import pytest
from sqlalchemy import select
from test_pending_persistence import make_pending_service, sample_counts
from test_period_reports import _payload, _seed_period_data

from app.core.database import SessionLocal
from app.core.security import create_access_token
from app.models import Report, User
from app.services import report_files
from app.services.pending_persistence import pending_sample_persistence
from app.services.websocket import WebSocketHub


@pytest.mark.parametrize(
    ("name", "wanted"),
    [
        ("Ensaio tÃ©rmico - Secador 127V", "Ensaio tÃ©rmico - Secador 127V"),
        ("CON.pdf.pdf", "_CON"),
        ("Lpt1.txt", "_Lpt1.txt"),
        (" . ", "sessao-88"),
        ("../a:b", "-a-b"),
        ("..", "sessao-88"),
        ("Teste  .", "Teste"),
    ],
)
def test_windows_filename(name, wanted):
    assert report_files.filename(name, "pdf", 88) == wanted + ".pdf"
    assert len(report_files.filename("é•·" * 240, "pdf").encode()) < 255


@pytest.mark.parametrize(
    "route",
    [
        "pdf",
        "xlsx",
        "csv",
        "chart.png",
        "chart.jpeg",
        "executive.pdf",
        "executive.png",
        "executive.jpeg",
    ],
)
def test_local_and_browser_outputs(client, auth_headers, monkeypatch, tmp_path, route):
    monkeypatch.setenv("THERMOPOWER_REPORT_OUTPUT_DIRECTORY", str(tmp_path))
    start, end, ids = _seed_period_data()
    payload = {
        **_payload(start, end),
        "session_ids": ids[:1],
        "channels": [1],
        "output_name": "Ensaio tÃ©rmico",
        "include_power": False,
    }
    url = "/api/v1/reports/period/" + route
    ext = route.split(".")[-1]
    expected = f"Ensaio tÃ©rmico.{ext}"
    download = client.post(url, json=payload, headers=auth_headers)
    assert (
        download.status_code == 200 and quote(expected) in download.headers["content-disposition"]
    )
    saved = client.post(url, json={**payload, "destination": "local"}, headers=auth_headers)
    assert saved.status_code == 200, saved.text
    file = Path(saved.json()["path"])
    assert file.is_relative_to(tmp_path) and file.name == expected
    assert file.stat().st_size and file.read_bytes()[:4] == download.content[:4]
    if ext == "csv":
        assert file.read_bytes() == download.content


def test_atomic_collision_and_disk_error(tmp_path, monkeypatch):
    monkeypatch.setenv("THERMOPOWER_REPORT_OUTPUT_DIRECTORY", str(tmp_path))
    a = report_files.save(b"first", "Teste.csv")
    b = report_files.save(b"second", "Teste.csv")
    assert a.read_bytes() == b"first" and b.name == "Teste (2).csv"

    def full(*args):
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(report_files.os, "fsync", full)
    with pytest.raises(OSError):
        report_files.save(b"incomplete", "Outro.csv")
    assert {p.name for p in a.parent.iterdir()} == {a.name, b.name}


def test_local_save_role_and_io_errors(client, auth_headers, monkeypatch):
    start, end, ids = _seed_period_data()
    payload = {**_payload(start, end), "session_ids": ids[:1], "destination": "local"}
    with SessionLocal() as db:
        user = User(
            name="Viewer",
            email="viewer-hotfix@example.invalid",
            password_hash="fixture",
            role="viewer",
        )
        db.add(user)
        db.commit()
        token = create_access_token(str(user.id), user.role)
    url = "/api/v1/reports/period/csv"
    assert (
        client.post(url, json=payload, headers={"Authorization": "Bearer " + token}).status_code
        == 403
    )
    for code, expected in [(errno.ENOSPC, 507), (errno.EACCES, 503), (errno.ENAMETOOLONG, 422)]:

        def fail(*args, code=code):
            raise OSError(code, "fixture write error")

        monkeypatch.setattr(report_files, "save", fail)
        assert client.post(url, json=payload, headers=auth_headers).status_code == expected
        with SessionLocal() as db:
            assert db.scalar(select(Report.status).order_by(Report.id.desc()).limit(1)) == "failed"


@pytest.mark.asyncio
async def test_slow_commit_and_multiple_subscribers(client, monkeypatch):
    service, ids, _ = make_pending_service()
    runtime = service.runtimes[ids[0]]
    write = service._write_batch

    def slow(*args):
        time.sleep(0.20)
        write(*args)

    monkeypatch.setattr(service, "_write_batch", slow)
    hub = WebSocketHub()
    hub.queue_size = 1

    class Socket:
        async def accept(self):
            pass

    for _ in range(3):
        await hub.connect(Socket())
    async with pending_sample_persistence(service):
        task = asyncio.create_task(service._flush(ids[0], runtime))
        await asyncio.sleep(0.05)
        assert not task.done()
        for i in range(4):
            await hub.publish("test", {"seq": i})
        await task
    assert runtime.persisted_count and not runtime.buffer
    assert runtime.persist_ms >= 190
    assert hub.queue_metrics() == {"ws_clients": 3, "ws_queue_max": 1, "ws_drops": 9}


@pytest.mark.asyncio
async def test_cancel_during_commit_then_detach_preserves_sequences(client, monkeypatch):
    service, ids, _ = make_pending_service()
    device_id = ids[0]
    runtime = service.runtimes[device_id]
    entered, release = threading.Event(), threading.Event()
    write = service._write_batch

    def slow(*args):
        entered.set()
        assert release.wait(5)
        write(*args)

    monkeypatch.setattr(service, "_write_batch", slow)
    async with pending_sample_persistence(service):
        commit = asyncio.create_task(service._flush(device_id, runtime))
        assert await asyncio.to_thread(entered.wait, 2)
        commit.cancel()
        detach = asyncio.create_task(service.detach_session(device_id))
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await commit
        await detach
    assert sample_counts()[0] == runtime.persisted_count == 2
    assert runtime.session_id is None and not runtime.buffer
