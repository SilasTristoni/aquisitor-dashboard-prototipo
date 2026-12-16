"""Outbound-only Windows worker. No desktop or central database dependency."""

import argparse
import asyncio
import json
import logging
import os
import sqlite3
import ssl
from contextlib import contextmanager, suppress
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import Field, SecretStr, model_validator
from serial.tools import list_ports

from app.adapters.simulator import SimulatorAdapter
from app.adapters.specific import At4532SerialAdapter, Gpm8213UsbSerialAdapter
from app.adapters.usb_identity import identity
from app.adapters.wh_xl32 import WhXl32Adapter
from app.fleet.spool import RESERVE, Spool
from app.fleet.wire import Command, Profile
from app.schemas.contracts import SimulatorConfigInput

log = logging.getLogger("agent")


class Config(Profile):
    uid: UUID
    token: SecretStr
    server: str
    ca: str | None = None
    port: str | None = Field(None, pattern=r"^COM[1-9][0-9]{0,3}$")
    vid: int | None = None
    pid: int | None = None
    serial_number: str | None = None
    location: str | None = None
    unit: int = Field(default=1, ge=1, le=247)
    baud: int | None = Field(default=None, ge=300, le=115200)

    @model_validator(mode="after")
    def validate_local(self):
        url = urlsplit(self.server)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path not in ("", "/")
        ):
            raise ValueError("Use a origem HTTPS do servidor")
        if len(self.token.get_secret_value()) < 32:
            raise ValueError("Token inválido")
        if self.protocol != "simulator":
            if (
                not self.port
                or self.vid is None
                or self.pid is None
                or not (self.serial_number or self.location)
            ):
                raise ValueError("Confira a associação USB")
            if self.protocol == "gpm8213_serial" and not self.serial_number:
                raise ValueError("GPM requer número de série USB")
            if self.protocol == "at4532_serial" and (
                self.interval_ms < 5000 or self.baud not in (None, 19200)
            ):
                raise ValueError("Parâmetros AT4532 inválidos")
        return self


def adapter(c):
    if c.protocol == "simulator":
        return SimulatorAdapter(SimulatorConfigInput(interval_ms=c.interval_ms, channel_count=8))
    usb = {k: getattr(c, k) for k in ("vid", "pid", "serial_number", "location")}
    if c.protocol == "at4532_serial":
        matches = [
            p.device
            for p in list_ports.comports()
            if all(v is None or getattr(p, k, None) == v for k, v in usb.items())
        ]
        if matches != [c.port]:
            raise ValueError("Confirme a associação física do AT4532")
        return At4532SerialAdapter(c.port, 19200, trigger_interval_seconds=c.interval_ms / 1000)
    if c.protocol == "gpm8213_serial":
        device = Gpm8213UsbSerialAdapter(
            c.port,
            c.baud or 9600,
            usb_identity={k: usb[k] for k in ("vid", "pid", "serial_number")},
        )
    else:
        device = WhXl32Adapter(c.port, c.baud or 19200, c.unit, usb=usb)
    device.set_session_interval(c.interval_ms)
    return device


async def acquire(q):
    while q.state["state"] in ("running", "usb"):
        device = None
        try:
            if q.space() < RESERVE:
                q.change("storage")
                log.error("Reserva de disco atingida")
                return
            device = await asyncio.to_thread(adapter, q.config)
            await device.connect()
            async for reading in device.start_reading():
                if (q.path.parent / "STOP").exists():
                    q.change("draining")
                    return
                if q.state["state"] not in ("running", "usb"):
                    return
                try:
                    q.append(reading)
                except (OSError, sqlite3.Error, ValueError) as exc:
                    log.critical("Persistência interrompida %s", type(exc).__name__)
                    q.change("storage")
                    return
            raise ConnectionError("Leitura interrompida")
        except sqlite3.Error:
            log.critical("Falha de disco. Aquisição suspensa.")
            raise
        except Exception as exc:
            if q.state["state"] not in ("running", "usb"):
                return
            log.warning("Fonte indisponível %s", type(exc).__name__)
            q.change("usb")
        finally:
            if device:
                with suppress(Exception):
                    await device.disconnect()
        await asyncio.sleep(5)


async def exchange(q, client):
    root = f"/api/v1/fleet/agents/{q.config.uid}"
    status = q.status()
    reply = await client.post(root + "/heartbeat", json=status.model_dump(mode="json"))
    reply.raise_for_status()
    q.apply(Command.model_validate(reply.json()))
    if batch := q.batch():
        reply = await client.post(root + "/batches", json=batch.model_dump(mode="json"))
        reply.raise_for_status()
        q.confirm(batch, reply.json().get("receipt"))
    q.network(True)
    return status.pending


async def run(q, stop):
    cfg = q.config
    context = ssl.create_default_context(cafile=cfg.ca)
    headers = {"Authorization": "Bearer " + cfg.token.get_secret_value()}
    delay = 1
    worker = None
    backlog = False
    emergency = q.path.parent / "STOP"
    async with httpx.AsyncClient(
        base_url=cfg.server, headers=headers, verify=context, trust_env=False, timeout=10
    ) as client:
        try:
            while not stop():
                if emergency.exists() and q.state["run"]:
                    q.change("draining")
                if q.state["state"] in ("running", "usb") and (not worker or worker.done()):
                    if worker:
                        worker.result()
                    worker = asyncio.create_task(acquire(q))
                try:
                    pending = await exchange(q, client)
                    delay = 1
                    if pending >= 1000 and not backlog:
                        log.warning("Fila pendente %s", pending)
                    backlog = pending >= 1000
                    wait = (
                        0.1
                        if pending >= 100 or (worker is None and q.state["state"] == "running")
                        else 2
                    )
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    q.network(False)
                    log.warning(
                        "Sincronização suspensa %s %s",
                        type(exc).__name__,
                        getattr(getattr(exc, "response", None), "status_code", ""),
                    )
                    wait = delay
                    delay = min(60, delay * 2)
                if q.state["state"] not in ("running", "usb") and worker:
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
                    worker = None
                for _ in range(round(wait * 10)):
                    if stop() or (emergency.exists() and q.state["state"] in ("running", "usb")):
                        break
                    await asyncio.sleep(0.1)
        finally:
            if worker:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker


@contextmanager
def exclusive(path):
    with path.open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def execute(path, stop=lambda: False):
    folder = path.parent
    handler = RotatingFileHandler(
        folder / "agent.log", maxBytes=1000000, backupCount=3, encoding="utf8"
    )
    logging.basicConfig(level=logging.WARNING, handlers=[handler], format="%(asctime)s %(message)s")
    try:
        cfg = Config.model_validate_json(path.read_text(encoding="utf-8-sig"))
    except Exception:
        raise SystemExit("Confira agent.json e as permissões de leitura.") from None
    with exclusive(folder / "agent.lock"):
        q = Spool(folder / "queue.sqlite", cfg)
        try:
            asyncio.run(run(q, stop))
        finally:
            q.db.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["ports", "run", "stop", "diagnose", "service"])
    parser.add_argument("--config", type=Path, default=Path("agent.json"))
    args = parser.parse_args()
    folder = args.config.resolve().parent
    if args.action == "ports":
        print(
            json.dumps(
                [
                    dict(identity(p), port=p.device, location=p.location)
                    for p in list_ports.comports()
                ],
                indent=2,
            )
        )
    elif args.action == "stop":
        (folder / "STOP").touch()
    elif args.action == "diagnose":
        with sqlite3.connect((folder / "queue.sqlite").as_uri() + "?mode=ro", uri=True) as db:
            db.row_factory = sqlite3.Row
            data = dict(db.execute("SELECT run,state,last_seq,last_sync FROM state").fetchone())
            data["pending"] = db.execute("SELECT count(*) FROM pending").fetchone()[0]
            data["outages"] = [
                dict(r) for r in db.execute("SELECT * FROM outages ORDER BY start DESC LIMIT 100")
            ]
            print(json.dumps(data, indent=2))
    elif args.action == "service":
        from app.fleet.service import dispatch

        dispatch(args.config.resolve())
    else:
        execute(args.config.resolve())


if __name__ == "__main__":
    main()
