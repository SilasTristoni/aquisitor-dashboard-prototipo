"""Accelerated outages. Use only an isolated loopback PostgreSQL test instance."""

import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))


async def exercise(directory):
    import httpx
    from fastapi.testclient import TestClient

    from app.adapters.base import DeviceReading
    from app.core.database import SessionLocal, engine
    from app.fleet.agent import Config, Spool, exchange
    from app.fleet.server import app
    from app.models.entities import MeasurementSession

    total = 86401
    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={
                "email": "pilot@example.org",
                "password": os.environ["THERMOPOWER_DEMO_ADMIN_PASSWORD"],
            },
        )
        client.headers["Authorization"] = "Bearer " + login.json()["access_token"]
        base = "/api/v1/fleet"
        lab = client.post(base + "/labs", json={"name": "Synthetic"}).json()["id"]
        profile = dict(equipment="Virtual", protocol="simulator", interval_ms=1000)
        key = client.post(base + "/agents", json=dict(profile, lab=lab)).json()
        cfg = Config(
            **profile, uid=key["id"], token=key["token"], server="https://localhost"
        )
        q = Spool(directory / "queue.sqlite", cfg)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=cfg.server,
            headers={"Authorization": "Bearer " + key["token"]},
        ) as remote:
            await exchange(q, remote)
            path = base + "/agents/" + key["id"] + "/control/"
            run = client.post(path + "start", json={"name": "24h offline"}).json()[
                "run"
            ]
            await exchange(q, remote)
            start = datetime.now(UTC) - timedelta(seconds=total + 2)
            with SessionLocal() as db:
                db.get(MeasurementSession, run).started_at = start
                db.commit()
            q.network(False)
            clock = time.monotonic()
            for i in range(total):
                stamp = start + timedelta(seconds=i)
                q.append(
                    DeviceReading(
                        timestamp=stamp,
                        received_timestamp=stamp,
                        raw_power=i % 1500,
                        raw_power_unit="W",
                        power_w=i % 1500,
                        temperatures_c=[float(i % 200)],
                    )
                )
                if i in (72000, 86400):
                    assert q.status().pending == i + 1
                    print("pendentes", i + 1, flush=True)
            seconds = time.monotonic() - clock
            q.db.close()
            q = Spool(q.path, cfg)
            assert q.status().state == "interrupted"
            clock = time.monotonic()
            while q.status().pending:
                await exchange(q, remote)
                if q.status().pending % 10000 == 1:
                    print("restantes", q.status().pending, flush=True)
            elapsed = time.monotonic() - clock
            assert client.post(path + "stop", json={"name": "Fim"}).is_success
            await exchange(q, remote)
            await exchange(q, remote)
            assert q.status().state == "idle"
            q.db.close()
            with SessionLocal() as db:
                row = db.execute(
                    text("""SELECT count(*),count(distinct e.sequence),
                    min(e.received_timestamp),max(e.received_timestamp),
                    sum(e.active_power_w),sum(c.temperature_c)
                    FROM electrical_samples e JOIN temperature_samples t
                    ON t.sequence=e.sequence AND t.session_id=e.session_id
                    JOIN temperature_channel_values c ON c.sample_id=t.id
                    WHERE e.session_id=:run"""),
                    {"run": run},
                ).one()
                assert row[:2] == (total, total)
                assert row[2] == start and row[3] == start + timedelta(
                    seconds=total - 1
                )
                assert row[4] == sum(i % 1500 for i in range(total))
                assert row[5] == sum(i % 200 for i in range(total))
                print(
                    json.dumps(
                        dict(
                            confirmed=row[0],
                            distinct=row[1],
                            seconds_offline=total - 1,
                            write_seconds=seconds,
                            sync_seconds=elapsed,
                        )
                    )
                )
    engine.dispose()


def main():
    url = make_url(os.environ["THERMOPOWER_TEST_POSTGRES_URL"])
    if url.host not in {"127.0.0.1", "localhost"}:
        raise RuntimeError("Somente PostgreSQL local de testes")
    name = "synthetic_soak_" + uuid4().hex
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text("CREATE DATABASE " + name))
    try:
        os.environ.update(
            THERMOPOWER_DATABASE_URL=url.set(database=name).render_as_string(False),
            THERMOPOWER_JWT_SECRET=secrets.token_hex(32),
            THERMOPOWER_ENVIRONMENT="test",
            THERMOPOWER_DEMO_ADMIN_EMAIL="pilot@example.org",
            THERMOPOWER_DEMO_ADMIN_PASSWORD=secrets.token_hex(20),
        )
        for ini in ("alembic.ini", "fleet.ini"):
            subprocess.run(
                [sys.executable, "-m", "alembic", "-c", ini, "upgrade", "head"],
                cwd=BACKEND,
                check=True,
            )
        with tempfile.TemporaryDirectory() as folder:
            asyncio.run(exercise(Path(folder)))
    finally:
        with admin.connect() as conn:
            conn.execute(text("DROP DATABASE " + name + " WITH (FORCE)"))
        admin.dispose()


if __name__ == "__main__":
    main()
