"""Portable preflight must preserve committed data on every success and failure path."""

import logging
import os
import sqlite3
import stat
import subprocess
import sys
import threading
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import URL, create_engine

from app import windows_launcher
from app.core.portable_database import StartupError, validate_portable_database
from app.services.instance_guard import InstanceGuard


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "Dados R7" / "data" / "thermopower.db"
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db:
        for table in ("measurement_sessions", "devices", "users", "temperature_samples"):
            db.execute(f"CREATE TABLE {table}(id integer primary key, value blob)")
        db.execute("CREATE TABLE alembic_version(version_num text)")
        db.execute("INSERT INTO alembic_version VALUES ('0015_session_recovery')")
        db.executemany(
            "INSERT INTO temperature_samples VALUES (?,zeroblob(4000))", [(i,) for i in range(100)]
        )
        db.commit()
    return path


def interrupt_writer(path):
    program = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute('PRAGMA synchronous=FULL')
db.execute('PRAGMA cache_size=5')
db.execute('BEGIN IMMEDIATE')
db.execute('UPDATE temperature_samples SET value=randomblob(4000)')
os._exit(23)
"""
    result = subprocess.run([sys.executable, "-c", program, str(path)], timeout=30)
    assert result.returncode == 23
    journal = Path(str(path) + "-journal")
    assert any(journal.read_bytes()[:8])
    return journal


def assert_committed(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute(
            "SELECT COUNT(*) FROM temperature_samples WHERE value=zeroblob(4000)"
        ).fetchone() == (100,)


def test_hot_journal_and_successive_starts(database, caplog):
    interrupt_writer(database)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        with pytest.raises(sqlite3.OperationalError) as failure:
            db.execute("SELECT * FROM alembic_version").fetchall()
        assert failure.value.sqlite_errorcode == sqlite3.SQLITE_READONLY_ROLLBACK
    with caplog.at_level(logging.INFO):
        validate_portable_database(database)
        assert "quick_check=ok" in caplog.text
        caplog.clear()
        validate_portable_database(database)
        assert "quick_check=not_required" in caplog.text
    assert_committed(database)


@pytest.mark.skipif(os.name != "nt", reason="Windows read-only attribute")
@pytest.mark.parametrize("sidecar", [False, True])
def test_read_only_storage(database, sidecar):
    restricted = interrupt_writer(database) if sidecar else database
    restricted.chmod(stat.S_IREAD)
    try:
        with pytest.raises(StartupError):
            validate_portable_database(database)
    finally:
        restricted.chmod(stat.S_IWRITE | stat.S_IREAD)
    validate_portable_database(database)
    assert_committed(database)


@pytest.mark.parametrize("release_lock", [True, False])
def test_writer_contention(database, release_lock):
    with closing(sqlite3.connect(database, check_same_thread=False)) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        if release_lock:
            timer = threading.Timer(0.55, writer.rollback)
            timer.start()
            try:
                validate_portable_database(database)
            finally:
                timer.join()
        else:
            with pytest.raises(StartupError, match="Banco ocupado"):
                validate_portable_database(database)
    assert_committed(database)


def test_competing_instance_cannot_begin_recovery(database, monkeypatch):
    engine = create_engine(URL.create("sqlite", database=str(database)))
    guard = InstanceGuard(engine)
    monkeypatch.setenv("THERMOPOWER_PORTABLE_EXISTING", "1")
    journal = interrupt_writer(database)
    guard.acquire()
    try:
        with pytest.raises(StartupError, match="instância"):
            windows_launcher._prepare_database(database.parent, database.parents[1])
        assert journal.exists()
    finally:
        guard.release()
        engine.dispose()
    validate_portable_database(database)
    assert_committed(database)


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (sqlite3.SQLITE_FULL, "Espaço insuficiente"),
        (sqlite3.SQLITE_IOERR_WRITE, "entrada ou saída"),
    ],
)
def test_storage_failure_rolls_back(database, monkeypatch, code, message):
    connect = sqlite3.connect

    class FailedWrite(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql.startswith("PRAGMA user_version="):
                error = sqlite3.OperationalError("injected storage failure")
                error.sqlite_errorcode = code
                raise error
            return super().execute(sql, *args)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, **kw, factory=FailedWrite))
        with pytest.raises(StartupError, match=message):
            validate_portable_database(database)
    assert_committed(database)


def test_invalid_path_preserves_original(tmp_path):
    path = tmp_path / "missing.db"
    with pytest.raises(StartupError, match="inacessível"):
        validate_portable_database(path)
    assert not path.exists()
    content = b"not a database" * 128
    path.write_bytes(content)
    with pytest.raises(StartupError, match="integridade"):
        validate_portable_database(path)
    assert path.read_bytes() == content
