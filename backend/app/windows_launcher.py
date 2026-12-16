from __future__ import annotations

import logging
import os
import secrets
import socket
import sys
import threading
import webbrowser
from pathlib import Path

_APPLICATION_MUTEX = None


def _runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[2]


def _application_directory() -> Path:
    configured = os.environ.get("THERMOPOWER_APP_DATA_DIR")
    if configured:
        path = Path(configured)
        path.mkdir(parents=True, exist_ok=True)
        return path
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    path = base / "ThermoPower Monitor"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _persistent_secret(directory: Path) -> str:
    path = directory / "jwt-secret.key"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    value = secrets.token_urlsafe(48)
    path.write_text(value, encoding="utf-8")
    return value


def _initial_admin_password(directory: Path) -> str:
    """Generate the client-preview first-access secret outside the packaged application."""
    configured = os.environ.get("THERMOPOWER_DEMO_ADMIN_PASSWORD")
    if configured:
        return configured
    access_path = directory / "PRIMEIRO-ACESSO.txt"
    if access_path.exists():
        for line in access_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("Senha temporária: "):
                return line.removeprefix("Senha temporária: ").strip()
    password = secrets.token_urlsafe(18)
    access_path.write_text(
        "ThermoPower Monitor — primeiro acesso\n"
        "E-mail: admin@thermopower.com.br\n"
        f"Senha temporária: {password}\n\n"
        "Arquivo gerado localmente na primeira execução. Guarde-o em local seguro.\n",
        encoding="utf-8",
    )
    return password


def _free_port(start: int = 8765, attempts: int = 40) -> int:
    for port in range(start, start + attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
            try:
                candidate.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("Não foi encontrada uma porta local livre para iniciar o ThermoPower")


def _configure_environment(runtime: Path, application: Path) -> None:
    data = application / "data"
    logs = application / "logs"
    reports = application / "reports"
    for path in (data, logs, reports):
        path.mkdir(parents=True, exist_ok=True)
    os.environ["THERMOPOWER_APP_DATA_DIR"] = str(application.resolve())
    from app.core.version import APPLICATION_VERSION

    os.environ.setdefault("THERMOPOWER_ENVIRONMENT",
                          "engineering" if "engineering-AT4532" in APPLICATION_VERSION
                          else "client-preview")
    database_url = f"sqlite:///{(data / 'thermopower.db').as_posix()}"
    os.environ.setdefault("THERMOPOWER_DATABASE_URL", database_url)
    os.environ.setdefault("THERMOPOWER_REPORT_OUTPUT_DIRECTORY", str(reports))
    os.environ.setdefault("THERMOPOWER_FRONTEND_DIST", str(runtime / "frontend"))
    os.environ.setdefault("THERMOPOWER_JWT_SECRET", _persistent_secret(application))
    os.environ.setdefault("THERMOPOWER_INITIAL_ADMIN_NAME", "Administrador local")
    os.environ.setdefault("THERMOPOWER_DEMO_ADMIN_EMAIL", "admin@thermopower.com.br")
    os.environ.setdefault("THERMOPOWER_DEMO_ADMIN_PASSWORD", _initial_admin_password(application))
    _configure_file_logging(runtime, application)


def _configure_file_logging(runtime: Path, application: Path) -> None:
    from app.core.observability import configure_logging

    configure_logging(application / "logs")
    logging.getLogger(__name__).info("launcher configured")


def _acquire_single_instance(name: str = "ThermoPowerMonitorRunning", kernel32=None) -> bool:
    global _APPLICATION_MUTEX
    if sys.platform != "win32" and kernel32 is None:
        return True
    if kernel32 is None:
        import ctypes

        kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        raise OSError("Não foi possível criar o mutex da aplicação")
    if kernel32.GetLastError() == 183:
        kernel32.CloseHandle(handle)
        return False
    _APPLICATION_MUTEX = handle
    return True


def _release_single_instance(kernel32=None) -> None:
    global _APPLICATION_MUTEX
    if not _APPLICATION_MUTEX:
        return
    if kernel32 is None:
        import ctypes

        kernel32 = ctypes.windll.kernel32
    kernel32.CloseHandle(_APPLICATION_MUTEX)
    _APPLICATION_MUTEX = None


def _apply_migrations(runtime: Path) -> None:
    from alembic import command
    from alembic.config import Config

    configuration = Config(str(runtime / "alembic.ini"))
    configuration.set_main_option("script_location", str(runtime / "alembic"))
    configuration.set_main_option(
        "sqlalchemy.url", os.environ["THERMOPOWER_DATABASE_URL"].replace("%", "%%")
    )
    from app.core.migration_backup import prepare_migration_backup

    prepare_migration_backup(configuration, os.environ["THERMOPOWER_DATABASE_URL"])
    command.upgrade(configuration, "head")


def _validate_portable_database(path: Path) -> None:
    from app.core.portable_database import validate_portable_database

    validate_portable_database(path)


def _prepare_database(runtime: Path, application: Path) -> None:
    from contextlib import ExitStack

    from sqlalchemy import URL, create_engine

    from app.core.portable_database import StartupError, storage_message
    from app.services.instance_guard import InstanceGuard

    with ExitStack() as stack:
        if os.environ.get("THERMOPOWER_PORTABLE_EXISTING") == "1":
            path = (application / "data" / "thermopower.db").resolve()
            engine = create_engine(URL.create("sqlite", database=str(path)))
            stack.callback(engine.dispose)
            guard = InstanceGuard(engine)
            try:
                guard.acquire()
            except RuntimeError as exc:
                raise StartupError(str(exc)) from exc
            stack.callback(guard.release)
            _validate_portable_database(path)
            os.environ["THERMOPOWER_DATABASE_URL"] = f"sqlite:///{path.as_posix()}"
        _configure_environment(runtime, application)
        try:
            _apply_migrations(runtime)
        except Exception as exc:
            cause = getattr(exc, "orig", exc)
            detail = storage_message(cause) if isinstance(cause, OSError) or hasattr(
                cause, "sqlite_errorcode"
            ) else "Consulte o log e verifique o backup pré-migration."
            raise StartupError("Falha na atualização do banco. " + detail) from exc


def main() -> None:
    # Offline diagnostic collection must bypass the app mutex, migrations and acquisition.
    if "--diagnostic-worker" in sys.argv or "--export-local-diagnostic" in sys.argv:
        from app.engineering.local_diagnostic import entrypoint

        entrypoint([arg for arg in sys.argv[1:] if arg != "--export-local-diagnostic"])
        return
    mutex_name = os.environ.get("THERMOPOWER_MUTEX_NAME", "ThermoPowerMonitorRunning")
    if not _acquire_single_instance(mutex_name):
        if "--diagnose-wh-xl32" in sys.argv:
            raise SystemExit(2)
        if "--characterize-at4532-repeated-celsius" in sys.argv:
            raise RuntimeError("Feche o ThermoPower antes da caracterização Celsius.")
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            0,
            "O ThermoPower Monitor já está em execução.",
            "ThermoPower Monitor",
            0x40,
        )
        return
    if "--diagnose-wh-xl32" in sys.argv:
        from app.engineering.wh_xl32_diagnostic import main as diagnose

        try:
            diagnose(sys.argv[sys.argv.index("--diagnose-wh-xl32") + 1:])
        finally:
            _release_single_instance()
        return
    runtime = _runtime_root()
    application = _application_directory()
    if "--characterize-at4532-repeated-celsius" in sys.argv:
        # Same executable/modules and mutex as the product; never opens a second runtime.
        from app.engineering.at4532_repeated_celsius import entrypoint

        os.environ["THERMOPOWER_APP_DATA_DIR"] = str(application.resolve())
        try:
            entrypoint(sys.argv[sys.argv.index("--characterize-at4532-repeated-celsius") + 1:])
        finally:
            _release_single_instance()
        return
    _configure_file_logging(runtime, application)
    _prepare_database(runtime, application)
    # Alembic's logging configuration may replace root handlers while applying migrations.
    _configure_file_logging(runtime, application)
    port = _free_port()
    address = f"http://127.0.0.1:{port}"
    if os.environ.get("THERMOPOWER_NO_BROWSER", "").casefold() not in {"1", "true", "yes"}:
        threading.Timer(1.2, lambda: webbrowser.open(address)).start()

    import uvicorn

    try:
        uvicorn.run(
            "app.main:app",
            host="127.0.0.1",
            port=port,
            log_level="info",
            log_config=None,
        )
    finally:
        logging.getLogger(__name__).info("launcher stopping")
        logging.shutdown()
        _release_single_instance()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        from app.core.observability import configure_logging, new_correlation_id
        from app.core.portable_database import StartupError, storage_message

        crash_log = None
        try:
            directory = _application_directory() / "logs"
            configure_logging(directory)
            crash_log = directory / "errors.log"
        except OSError:
            import tempfile

            directory = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
            directory = directory / "ThermoPower Monitor" / "startup-logs"
            try:
                configure_logging(directory)
                crash_log = directory / "errors.log"
            except OSError:
                pass  # The operator still receives the cause when both volumes are unwritable.
        if isinstance(exc, StartupError):
            message = str(exc)
        elif isinstance(exc, OSError):
            message = storage_message(exc)
        else:
            message = "Não foi possível iniciar o ThermoPower Monitor."
        code = new_correlation_id()
        logging.getLogger(__name__).error(
            "Launcher failed: %s", message, exc_info=exc.__cause__ or exc,
            extra={"correlation_id": code, "error_code": code}
        )
        location = str(crash_log) if crash_log else "armazenamento indisponível para o log"
        if os.environ.get("THERMOPOWER_NO_BROWSER", "").casefold() not in {"1", "true", "yes"}:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                0,
                f"{message}\n"
                f"Código: {code}\n\nLog: {location}",
                "ThermoPower Monitor",
                0x10,
            )
        # Do not let PyInstaller show a second dialog containing the traceback.
        sys.exit(1)
