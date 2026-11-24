"""Exercise real historical migrations and compare populated application tables."""

import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from alembic.config import Config
from app.core.migration_backup import prepare_migration_backup
from app.models.entities import (
    Device,
    MeasurementSession,
    TemperatureChannelValue,
    TemperatureSample,
    User,
)
from app.windows_launcher import _validate_portable_database


@pytest.mark.parametrize("revision", ["0014_source_availability", "0015_session_recovery"])
def test_upgrade_preserves_history_and_backup(tmp_path, revision):
    path = tmp_path / "Dados R7" / "data" / "thermopower.db"
    path.parent.mkdir(parents=True)
    url = f"sqlite:///{path.as_posix()}"
    backend = Path(__file__).resolve().parents[1]

    def upgrade(target):
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", target],
            cwd=backend,
            env={**os.environ, "THERMOPOWER_DATABASE_URL": url},
            capture_output=True,
            check=True,
        )

    upgrade(revision)
    engine = create_engine(url)
    with Session(engine) as db:
        device = Device(
            name="Termômetro antigo", protocol="at4532_serial", metadata_json={"fixture": 23}
        )
        user = User(name="Operador", email="test@example.invalid", password_hash="fixture")
        db.add_all([device, user])
        db.flush()
        session = MeasurementSession(device_id=device.id, user_id=user.id, name="Ensaio salvo")
        db.add(session)
        db.flush()
        sample = TemperatureSample(
            session_id=session.id,
            device_id=device.id,
            received_timestamp=datetime.now(UTC),
            sequence=91,
        )
        db.add(sample)
        db.flush()
        db.add(TemperatureChannelValue(sample_id=sample.id, channel=32, temperature_c=-3.25))
        db.commit()
    engine.dispose()

    def snapshot(filename):
        with sqlite3.connect(filename) as db:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            return [
                db.execute(f"SELECT * FROM {table}").fetchall()
                for table in (
                    "users",
                    "devices",
                    "measurement_sessions",
                    "temperature_samples",
                    "temperature_channel_values",
                )
            ]

    before = snapshot(path)
    _validate_portable_database(path)
    cfg = Config()
    cfg.set_main_option("script_location", str(backend / "alembic"))
    backup = prepare_migration_backup(cfg, url)
    if revision.startswith("0014"):
        assert backup and snapshot(backup) == before
    else:
        assert backup is None
    upgrade("head")
    _validate_portable_database(path)
    assert snapshot(path) == before
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0015_session_recovery",
        )
