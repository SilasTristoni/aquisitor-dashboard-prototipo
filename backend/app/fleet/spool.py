"""Single-writer offline queue. Every committed row survives process restart."""

import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from app.fleet.wire import VERSION, Batch, Heartbeat, Sample, digest

RESERVE = 128 * 1024 * 1024


class Spool:
    def __init__(self, path: Path, config):
        self.path, self.config = path, config
        self.db = db = sqlite3.connect(path, timeout=3)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS state(
         id INTEGER PRIMARY KEY CHECK(id=1), owner TEXT NOT NULL, run INTEGER,
         generation INTEGER DEFAULT 0, last_seq INTEGER DEFAULT 0, state TEXT DEFAULT 'idle',
         last_sync TEXT);
        CREATE TABLE IF NOT EXISTS pending(seq INTEGER PRIMARY KEY, payload TEXT, hash TEXT);
        CREATE TABLE IF NOT EXISTS outages(start TEXT, finish TEXT);
        """)
        owner = digest(
            [str(config.uid), config.server, config.equipment, config.protocol, config.interval_ms]
        )
        with db:
            db.execute("INSERT OR IGNORE INTO state(id,owner) VALUES (1,?)", (owner,))
            if self.state["owner"] != owner:
                raise ValueError("Fila vinculada a outro perfil")
            db.execute("UPDATE state SET state='interrupted' WHERE state IN ('running','usb')")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Falha de integridade da fila")

    @property
    def state(self):
        return self.db.execute("SELECT * FROM state").fetchone()

    def space(self):
        return shutil.disk_usage(self.path.parent).free

    def change(self, state):
        with self.db:
            self.db.execute("UPDATE state SET state=?", (state,))

    def apply(self, cmd):
        s = self.state
        if cmd.generation < s["generation"]:
            raise ValueError("Comando antigo")
        with self.db:
            if s["state"] == "draining" and cmd.run != s["run"]:
                if self.db.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
                    raise ValueError("Amostras ainda pendentes")
                self.db.execute("UPDATE state SET run=NULL,state='idle',last_seq=0")
                s = self.state
            if cmd.action == "idle":
                if s["run"] is not None:
                    raise ValueError("Servidor sem o ensaio local")
                return
            if not cmd.run or s["run"] not in (None, cmd.run):
                raise ValueError("Outro ensaio ativo")
            if cmd.action == "start" and (
                s["state"] == "draining" or cmd.generation <= s["generation"]
            ):
                return
            state = "draining" if cmd.action == "stop" else "running"
            if state == "running" and self.space() < RESERVE:
                state = "storage"
            self.db.execute(
                "UPDATE state SET run=?,generation=?,state=?", (cmd.run, cmd.generation, state)
            )

    def append(self, reading):
        s = self.state
        if s["state"] not in ("running", "usb"):
            raise ValueError("Ensaio sem autorização")
        if self.space() < RESERVE:
            self.change("storage")
            raise OSError("Reserva de disco atingida")
        seq = s["last_seq"] + 1
        sample = Sample(seq=seq, **reading.model_dump())
        data = sample.model_dump(mode="json")
        with self.db:
            self.db.execute(
                "INSERT INTO pending VALUES (?,?,?)",
                (seq, json.dumps(data, allow_nan=False), digest(data)),
            )
            self.db.execute("UPDATE state SET last_seq=?,state='running'", (seq,))

    def batch(self):
        records = []
        for item in self.db.execute("SELECT * FROM pending ORDER BY seq LIMIT 100"):
            data = json.loads(item["payload"])
            if digest(data) != item["hash"] or data["seq"] != item["seq"]:
                raise ValueError("Amostra corrompida")
            records.append(data)
        if records:
            return Batch(run=self.state["run"], samples=records)

    def confirm(self, batch, receipt):
        if receipt != digest(batch.model_dump(mode="json")) or self.state["run"] != batch.run:
            raise ValueError("Recibo inválido")
        with self.db:
            deleted = self.db.execute("DELETE FROM pending WHERE seq<=?", (batch.samples[-1].seq,))
            if deleted.rowcount != len(batch.samples):
                raise ValueError("Prefixo divergente")
            self.db.execute("UPDATE state SET last_sync=?", (datetime.now(UTC).isoformat(),))

    def network(self, online):
        now = datetime.now(UTC).isoformat()
        with self.db:
            if online:
                self.db.execute("UPDATE outages SET finish=? WHERE finish IS NULL", (now,))
            else:
                self.db.execute(
                    """INSERT INTO outages SELECT ?,NULL WHERE NOT EXISTS
                             (SELECT 1 FROM outages WHERE finish IS NULL)""",
                    (now,),
                )

    def status(self):
        s = self.state
        return Heartbeat(
            equipment=self.config.equipment,
            interval_ms=self.config.interval_ms,
            protocol=self.config.protocol,
            port=self.config.port,
            version=VERSION,
            run=s["run"],
            state=s["state"],
            generation=s["generation"],
            last_seq=s["last_seq"],
            pending=self.db.execute("SELECT count(*) FROM pending").fetchone()[0],
            outages=self.db.execute("SELECT count(*) FROM outages").fetchone()[0],
            free_bytes=self.space(),
        )
