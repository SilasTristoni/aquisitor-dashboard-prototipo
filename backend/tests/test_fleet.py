"""Only synthetic data, in a disposable loopback PostgreSQL database."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.database import get_db
from app.fleet import server
from app.fleet.agent import Config, acquire, exchange
from app.fleet.spool import Spool

ROOT = "/api/v1/fleet"


@pytest.fixture(scope="module")
def pg():
    if not os.getenv("THERMOPOWER_TEST_POSTGRES_URL"):
        pytest.skip("Requires an isolated PostgreSQL server")
    url = make_url(os.environ["THERMOPOWER_TEST_POSTGRES_URL"])
    assert url.host in ("127.0.0.1", "localhost")
    name = "synthetic_fleet_" + uuid4().hex
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text("CREATE DATABASE " + name))
    dest = url.set(database=name)
    engine = create_engine(dest)
    try:
        for ini in ("alembic.ini", "fleet.ini"):
            subprocess.run(
                [sys.executable, "-m", "alembic", "-c", ini, "upgrade", "head"],
                env={**os.environ, "THERMOPOWER_DATABASE_URL": dest.render_as_string(False)},
                cwd=Path(__file__).resolve().parents[1],
                check=True,
            )
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text("DROP DATABASE " + name + " WITH (FORCE)"))
        admin.dispose()


@pytest.fixture
def fleet(pg, monkeypatch):
    factory = sessionmaker(bind=pg, autoflush=False, expire_on_commit=False)

    def database():
        with factory() as db:
            yield db

    monkeypatch.setattr(server, "SessionLocal", factory)
    monkeypatch.setitem(server.app.dependency_overrides, get_db, database)
    with TestClient(server.app) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={
                "email": os.environ["THERMOPOWER_DEMO_ADMIN_EMAIL"],
                "password": os.environ["THERMOPOWER_DEMO_ADMIN_PASSWORD"],
            },
        )
        headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        lab = client.post(ROOT + "/labs", json={"name": uuid4().hex}, headers=headers).json()["id"]
        yield client, headers, lab


def register(fleet, tmp_path):
    client, headers, lab = fleet
    equipment = uuid4().hex
    res = client.post(
        ROOT + "/agents",
        headers=headers,
        json=dict(lab=lab, equipment=equipment, protocol="simulator"),
    )
    assert res.status_code == 200, res.text
    cfg = Config(
        uid=res.json()["id"],
        token=res.json()["token"],
        equipment=equipment,
        protocol="simulator",
        server="https://localhost",
    )
    q = Spool(tmp_path / (equipment + ".sqlite"), cfg)
    root = ROOT + f"/agents/{cfg.uid}"
    auth = {"Authorization": "Bearer " + cfg.token.get_secret_value()}
    assert client.post(
        root + "/heartbeat", headers=auth, json=q.status().model_dump(mode="json")
    ).is_success
    return q, root, auth


@pytest.mark.asyncio
async def test_offline_replay_and_exports(fleet, tmp_path):
    client, h, lab = fleet
    q, root, auth = register(fleet, tmp_path)
    response = client.post(root + "/control/start", headers=h, json={"name": "Piloto"})
    assert response.status_code == 200, response.text
    run = response.json()["run"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url="https://localhost", headers=auth
    ) as remote:
        await exchange(q, remote)
        worker = asyncio.create_task(acquire(q))
        try:
            async with asyncio.timeout(8):
                while q.status().pending < 2:
                    await asyncio.sleep(0.1)
        finally:
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker
        batch = q.batch()
        payload = batch.model_dump(mode="json")
        assert (await remote.post(root + "/batches", json=payload)).is_success
        with pytest.raises(ValueError):
            q.confirm(batch, "invalid")
        q.db.close()
        q = Spool(q.path, q.config)
        assert q.status().state == "interrupted"
        assert q.status().pending == 2
        await exchange(q, remote)
        assert q.status().state == "interrupted" and not q.status().pending
        payload["samples"][0]["quality"] = "changed"
        assert (await remote.post(root + "/batches", json=payload)).status_code == 409
        assert client.post(root + "/control/resume", headers=h, json={"name": "Teste"}).is_success
        await exchange(q, remote)
        assert q.status().state == "running"
        assert client.post(root + "/control/stop", headers=h, json={"name": "Teste"}).is_success
        await exchange(q, remote)
        await exchange(q, remote)
        assert q.status().state == "idle"
        rows = client.get(ROOT + f"/runs/{run}/chart", headers=h).json()
        assert [row["watts"] for row in rows] == [s.power_w for s in batch.samples]
        assert [row["celsius"] for row in rows] == [s.temperatures_c[0] for s in batch.samples]
        for kind, magic in [("xlsx", b"PK"), ("pdf", b"%PDF")]:
            response = client.get(ROOT + f"/runs/{run}/{kind}", headers=h)
            assert response.content.startswith(magic), response.content[:200]
        assert client.get(ROOT + f"/labs/{lab}/runs", headers=h).json()[0]["last_seq"] == 2
        q.db.close()


def reading(index=0):
    from datetime import UTC, datetime, timedelta

    from app.adapters.base import DeviceReading

    now = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=index)
    return DeviceReading(
        timestamp=now,
        received_timestamp=now,
        raw_power=index % 100,
        raw_power_unit="W",
        power_w=index % 100,
        temperatures_c=[None, 24.5],
    )


def test_parallel_agents_permissions_and_rollback(fleet, tmp_path, pg):
    from concurrent.futures import ThreadPoolExecutor

    from app.core.security import create_access_token
    from app.models.entities import User

    client, h, lab = fleet
    with sessionmaker(pg)() as db:
        user = User(
            name="Operador",
            email=uuid4().hex + "@example.org",
            password_hash="disabled",
            role="operator",
        )
        db.add(user)
        db.flush()
        member = user.id
        other = {"Authorization": "Bearer " + create_access_token(str(member), "operator")}
        db.commit()
    assert client.get(ROOT + f"/labs/{lab}/agents", headers=other).status_code == 403
    assert client.put(ROOT + f"/labs/{lab}/members/{member}?enabled=true", headers=h).is_success
    assert client.get(ROOT + f"/labs/{lab}/agents", headers=other).is_success
    assert client.post(ROOT + "/labs", json={"name": "Inválido"}, headers=other).status_code == 403
    agents = [register(fleet, tmp_path) for _ in range(7)]

    def begin(pair):
        root, headers = pair
        return client.post(root + "/control/start", headers=headers, json={"name": "Teste"})

    with ThreadPoolExecutor(8) as pool:
        replies = list(
            pool.map(begin, [(root, h) for _, root, _ in agents] + [(agents[0][1], other)])
        )
        assert sorted(r.status_code for r in replies) == [200] * 7 + [409]
        batches = []
        for q, root, auth in agents:
            from app.fleet.wire import Command

            result = client.post(
                root + "/heartbeat", headers=auth, json=q.status().model_dump(mode="json")
            )
            q.apply(Command(**result.json()))
            q.append(reading())
            q.append(reading(1))
            batches.append((root, auth, q.batch().model_dump(mode="json")))
            q.db.close()

        def sync(triple):
            root, headers, payload = triple
            return client.post(root + "/batches", headers=headers, json=payload)

        root, auth, payload = batches[0]
        assert sync((root, batches[1][1], payload)).status_code == 401
        invalid = dict(payload, samples=[payload["samples"][0], dict(payload["samples"][1], seq=3)])
        assert sync((root, auth, invalid)).status_code == 409
        chart = ROOT + "/runs/" + str(payload["run"]) + "/chart"
        assert client.get(chart, headers=other).json() == []
        assert all(r.is_success for r in pool.map(sync, batches * 2))
        assert len(client.get(chart, headers=other).json()) == 2
        assert client.put(
            ROOT + f"/labs/{lab}/members/{member}?enabled=false", headers=h
        ).is_success
        assert client.get(chart, headers=other).status_code == 403
        assert client.post(root + "/credentials/revoke", headers=h).is_success
        assert sync(batches[0]).status_code == 401


def synthetic(tmp_path):
    from app.fleet.wire import Command

    q = Spool(
        tmp_path / "queue.sqlite",
        Config(
            uid=uuid4(),
            token=uuid4().hex,
            server="https://localhost",
            equipment="Virtual",
            protocol="simulator",
        ),
    )
    q.apply(Command(action="start", run=1, generation=1))
    return q


def test_low_disk_corruption_and_lock(tmp_path, monkeypatch):
    from app.fleet.agent import exclusive

    q = synthetic(tmp_path)
    q.append(reading())
    monkeypatch.setattr(q, "space", lambda: 10)
    with pytest.raises(OSError):
        q.append(reading(1))
    assert q.status().state == "storage" and q.status().pending == 1
    with exclusive(tmp_path / "lock"), pytest.raises(OSError), exclusive(tmp_path / "lock"):
        pass
    q.db.execute("UPDATE pending SET hash='broken'")
    with pytest.raises(ValueError, match="corrompida"):
        q.batch()
    q.db.close()


@pytest.mark.parametrize("hours", [20, 24])
def test_offline_virtual_hours(tmp_path, hours):
    from app.fleet.wire import digest

    q = synthetic(tmp_path)
    q.network(False)
    total = hours * 60 + 2
    for i in range(total):
        q.append(reading(i * 60))
    q.db.close()
    q = Spool(q.path, q.config)
    assert q.status().state == "interrupted" and q.status().pending == total
    n = 0
    while batch := q.batch():
        for sample in batch.samples:
            n += 1
            assert (
                sample.seq == n
                and sample.received_timestamp == reading((n - 1) * 60).received_timestamp
            )
        q.confirm(batch, digest(batch.model_dump(mode="json")))
    q.network(True)
    assert n == total and q.status().pending == 0 and q.status().outages == 1
    q.db.close()


def test_forced_exit(tmp_path):
    q = synthetic(tmp_path)
    cfg = q.config.model_dump(mode="json")
    cfg["token"] = q.config.token.get_secret_value()
    q.db.close()
    import json

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os,sys
from pathlib import Path
from app.fleet.agent import Config,Spool
from app.adapters.base import DeviceReading
from app.fleet.wire import Command
q=Spool(Path(sys.argv[1]),Config.model_validate_json(sys.stdin.read()))
q.apply(Command(action="start",run=1,generation=2))
q.append(DeviceReading(raw_power=0,raw_power_unit="W",power_w=0,temperatures_c=[None]))
os._exit(23)
""",
            str(q.path),
        ],
        input=json.dumps(cfg),
        text=True,
        timeout=30,
    )
    assert result.returncode == 23
    q = Spool(q.path, q.config)
    assert q.status().state == "interrupted" and q.batch().samples[0].power_w == 0
    q.db.close()


@pytest.mark.asyncio
async def test_usb_move_and_ambiguity():
    from types import SimpleNamespace

    from app.adapters.transports import SerialTransportError
    from app.adapters.usb_identity import UsbIdentityResolver

    identity = dict(vid=20, pid=1, serial_number="Synthetic")
    ports = []
    resolver = UsbIdentityResolver(identity, provider=lambda: ports)
    with pytest.raises(SerialTransportError):
        await resolver.resolve("COM1", recovering=True)
    ports.append(SimpleNamespace(**identity, device="COM9"))
    assert await resolver.resolve("COM1", recovering=True) == "COM9"
    ports.append(SimpleNamespace(**identity, device="COM10"))
    with pytest.raises(SerialTransportError):
        await resolver.resolve("COM9", recovering=True)


def test_archive_dry_run_preserves_source_and_ids(pg, fleet, tmp_path):
    import sqlite3

    from app.core.database import Base
    from app.fleet.archive import file_digest, migrate
    from app.models.entities import (
        Device,
        ElectricalSample,
        MeasurementSession,
        TemperatureChannelValue,
        TemperatureSample,
        User,
    )
    from app.services.company_identity import CompanyIdentity

    client, h, lab = fleet
    path = tmp_path / "archive.sqlite"
    source = create_engine("sqlite:///" + path.as_posix())
    Base.metadata.create_all(source)
    with source.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE alembic_version(version_num text)")
        conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('0015_session_recovery')")
    with sessionmaker(source)() as db:
        db.add(
            User(
                id=80,
                name="Operador",
                email="test@example.org",
                role="operator",
                password_hash="disabled",
            )
        )
        db.add(Device(id=81, name="Dispositivo"))
        db.add(CompanyIdentity(id=1, company_name="Laboratório", logo=b"synthetic"))
        db.flush()
        db.add(
            MeasurementSession(
                id=83,
                name="Origem",
                device_id=81,
                user_id=80,
                status="completed",
                started_at=reading().timestamp,
                ended_at=reading(5).timestamp,
            )
        )
        db.flush()
        db.add(
            TemperatureSample(
                id=77,
                received_timestamp=reading().received_timestamp,
                device_id=81,
                session_id=83,
                channels=[TemperatureChannelValue(channel=1, temperature_c=11.5)],
            )
        )
        db.add(
            ElectricalSample(
                id=88,
                received_timestamp=reading().received_timestamp,
                device_id=81,
                session_id=83,
                active_power_w=0,
            )
        )
        db.commit()
    source.dispose()
    import json

    before = file_digest(path)
    cli = subprocess.run(
        [sys.executable, "-m", "app.fleet.archive", str(path), "--lab", str(lab)],
        env={**os.environ, "THERMOPOWER_DATABASE_URL": pg.url.render_as_string(False)},
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert cli.returncode == 0 and json.loads(cli.stdout)["status"] == "validated"
    assert migrate(path, lab, pg)["status"] == "validated"
    with pg.connect() as conn:
        assert not conn.scalar(text(f"SELECT to_regnamespace('archive_{lab}')"))
    report = migrate(path, lab, pg, True)
    assert report["counts"]["temperature_channel_values"] == 1
    assert migrate(path, lab, pg, True)["status"] == "already_imported"
    assert file_digest(path) == before
    route = ROOT + f"/labs/{lab}/archive"
    assert client.get(route, headers=h).json()[0]["name"] == "Origem"
    assert client.get(route + "/83/xlsx", headers=h).content.startswith(b"PK")
    with pg.connect() as conn:
        assert (
            conn.scalar(text(f"SELECT user_id FROM archive_{lab}.measurement_sessions WHERE id=83"))
            == 80
        )
        assert (
            conn.scalar(text(f"SELECT active_power_w FROM archive_{lab}.electrical_samples")) == 0
        )
    with sqlite3.connect(path) as db:
        db.execute("UPDATE users SET name='Other'")
    with pytest.raises(ValueError, match="Conflito"):
        migrate(path, lab, pg, True)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE measurement_sessions SET user_id=999")
    with pytest.raises(ValueError, match="Relacionamento"):
        migrate(path, lab, pg)
