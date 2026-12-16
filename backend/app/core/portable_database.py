"""Validate an existing portable database using SQLite's native recovery."""

import errno
import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path

logger = logging.getLogger(__name__)


class StartupError(RuntimeError):
    """Safe, actionable message for the operator."""


def storage_message(exc: Exception) -> str:
    code = getattr(exc, "sqlite_errorcode", 0) & 255
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return "Banco ocupado. Feche a outra aplicação que utiliza Dados-R7 e tente novamente."
    if code in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM) or isinstance(exc, PermissionError):
        return (
            "Acesso de escrita negado. Verifique a proteção da mídia e as permissões "
            "do banco, da pasta e do journal."
        )
    if code == sqlite3.SQLITE_FULL or getattr(exc, "errno", None) == errno.ENOSPC:
        return "Espaço insuficiente. Libere espaço no volume de Dados-R7 e tente novamente."
    if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return "O banco falhou na verificação de integridade. Preserve Dados-R7 e acione o suporte."
    if code == sqlite3.SQLITE_CANTOPEN or isinstance(exc, FileNotFoundError | NotADirectoryError):
        return "Caminho de dados inacessível. Confira a unidade, a pasta Dados-R7 e as permissões."
    return (
        "Falha de entrada ou saída no armazenamento. Verifique a mídia e preserve "
        "o banco e os arquivos auxiliares."
    )


def validate_portable_database(path: Path) -> None:
    started = time.monotonic()
    path = path.resolve()
    try:
        size = path.stat().st_size
        if not path.is_file() or size < 100:
            raise StartupError("Banco portátil vazio ou inválido. Confira o caminho de Dados-R7.")
        sidecars = {s: Path(str(path) + s).is_file() for s in ("-journal", "-wal", "-shm")}
        check_integrity = sidecars["-wal"]
        if sidecars["-journal"]:
            try:
                with Path(str(path) + "-journal").open("rb") as journal:
                    # A persistent cold journal may have a zeroed header.
                    check_integrity |= any(journal.read(8))
            except FileNotFoundError:
                pass  # A concurrent transaction finished before inspection.
        logger.info(
            "Preflight path=%s sqlite=%s bytes=%d sidecars=%s recovery_check=%s",
            path,
            sqlite3.sqlite_version,
            size,
            sidecars,
            check_integrity,
        )
        for attempt in range(1, 5):
            try:
                with closing(
                    sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.35)
                ) as db:
                    try:
                        db.execute("BEGIN IMMEDIATE")
                        mode = db.execute("PRAGMA journal_mode").fetchone()[0]
                        logger.info(
                            "Native recovery/open completed journal_mode=%s attempt=%d",
                            mode,
                            attempt,
                        )
                        tables = {
                            r[0]
                            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                        }
                        if (
                            not {
                                "alembic_version",
                                "measurement_sessions",
                                "devices",
                                "users",
                                "temperature_samples",
                            }
                            <= tables
                        ):
                            raise StartupError(
                                "Banco portátil incompleto. Confira a base em Dados-R7."
                            )
                        revisions = db.execute("SELECT version_num FROM alembic_version").fetchall()
                        if revisions not in (
                            [("0014_source_availability",)],
                            [("0015_session_recovery",)],
                        ):
                            raise StartupError(
                                "Banco incompatível. Selecione uma base ThermoPower R5/R6/R7."
                            )
                        if check_integrity:
                            if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                                raise StartupError(
                                    "Falha de integridade. Preserve Dados-R7 e acione o suporte."
                                )
                        # Exercise a genuine write, including journal permissions, then undo it.
                        version = db.execute("PRAGMA user_version").fetchone()[0]
                        db.execute(f"PRAGMA user_version={int(version)}")
                    finally:
                        db.rollback()
                logger.info(
                    "Portable validation passed quick_check=%s elapsed_ms=%.1f",
                    "ok" if check_integrity else "not_required",
                    (time.monotonic() - started) * 1000,
                )
                return
            except sqlite3.Error as exc:
                extended = getattr(exc, "sqlite_errorcode", 0)
                logger.warning(
                    "Portable validation failed attempt=%d primary=%d extended=%d "
                    "name=%s elapsed_ms=%.1f",
                    attempt,
                    extended & 255,
                    extended,
                    getattr(exc, "sqlite_errorname", "unknown"),
                    (time.monotonic() - started) * 1000,
                )
                if (
                    extended & 255 not in (sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY)
                    or attempt == 4
                ):
                    raise
                time.sleep(0.15 * attempt)
    except (OSError, sqlite3.Error) as exc:
        raise StartupError(storage_message(exc)) from exc
