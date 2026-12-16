"""Import a closed revision 0015 database into its own immutable lab namespace."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import MetaData, create_engine, func, inspect, select, text
from sqlalchemy.pool import NullPool

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from app.core.config import get_settings

# Revision 0001 builds its legacy tables from the registered ORM metadata.
from app.models import entities  # noqa: F401
from app.services import company_identity  # noqa: F401

REVISION = "0015_session_recovery"


def file_digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def check_sidecars(path):
    if any(Path(str(path) + s).exists() for s in ("-wal", "-shm", "-journal")):
        raise ValueError("Use uma cópia fechada e consistente, sem arquivos auxiliares")


def create_archive(conn, namespace):
    conn.execute(text(f"CREATE SCHEMA {namespace}"))
    conn.execute(text(f"SET LOCAL search_path TO {namespace}"))
    conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    script = ScriptDirectory(str(Path(__file__).resolve().parents[2] / "alembic"))
    context = MigrationContext.configure(conn)
    with Operations.context(context):
        for rev in reversed(list(script.iterate_revisions(REVISION, "base"))):
            rev.module.upgrade()
    conn.execute(text("CREATE TABLE alembic_version(version_num varchar(128) PRIMARY KEY)"))
    conn.execute(text("INSERT INTO alembic_version VALUES (:rev)"), {"rev": REVISION})


def transfer(source, target):
    tables = MetaData()
    tables.reflect(target)
    names = set(inspect(source).get_table_names())
    if set(tables.tables) != names:
        raise ValueError("Tabelas incompatíveis com a revisão 0015")
    counts = {}
    for table in tables.sorted_tables:
        name = table.name
        if name == "alembic_version":
            continue
        if {v["name"] for v in inspect(source).get_columns(name)} != set(table.c.keys()):
            raise ValueError("Colunas divergentes em " + name)
        expected = source.scalar(select(func.count()).select_from(table))
        for batch in source.execute(select(table)).mappings().partitions(500):
            # SQLite has no native timezone type. Legacy naive timestamps are UTC.
            target.execute(table.insert(), [dict(row) for row in batch])
        actual = target.scalar(select(func.count()).select_from(table))
        if expected != actual:
            raise ValueError("Contagem divergente em " + name)
        counts[name] = actual
    return counts


def migrate(path, lab, database, apply=False):
    path = path.resolve(strict=True)
    if lab < 1 or database.dialect.name != "postgresql":
        raise ValueError("Informe um laboratório e uma base PostgreSQL")
    check_sidecars(path)
    original = file_digest(path)

    def readonly():
        return sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)

    with closing(readonly()) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite inconsistente")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Relacionamento inválido")
        if db.execute("SELECT version_num FROM alembic_version").fetchall() != [(REVISION,)]:
            raise ValueError("Revisão incompatível")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view')").fetchone():
            raise ValueError("Estrutura inesperada")
    source = create_engine("sqlite://", creator=readonly, poolclass=NullPool)
    result = {
        "lab": lab,
        "source_sha256": original,
        "revision": REVISION,
        "at": datetime.now(UTC).isoformat(),
        "mode": "apply" if apply else "dry-run",
    }
    namespace = f"archive_{int(lab)}"
    with source.connect() as src, database.connect() as dest:
        src.exec_driver_sql("PRAGMA trusted_schema=OFF")
        if not dest.scalar(
            text("SELECT id FROM laboratories WHERE id=:lab FOR UPDATE"), {"lab": lab}
        ):
            raise ValueError("Laboratório inexistente")
        result["duplicate_sequences"] = {}
        for name in ("electrical_samples", "temperature_samples"):
            duplicates = src.scalar(
                text(f"""SELECT count(*) FROM (
                SELECT session_id,device_id,sequence FROM {name} WHERE sequence IS NOT NULL
                GROUP BY session_id,device_id,sequence HAVING count(*)>1) AS duplicates""")
            )
            result["duplicate_sequences"][name] = duplicates
        if apply and any(result["duplicate_sequences"].values()):
            raise ValueError("Sequências duplicadas exigem revisão antes da importação")
        previous = (
            dest.execute(
                text("""SELECT * FROM fleet_archives
            WHERE lab=:lab OR fingerprint=:hash"""),
                {"lab": lab, "hash": original},
            )
            .mappings()
            .all()
        )
        if previous:
            if (
                len(previous) != 1
                or previous[0]["lab"] != lab
                or previous[0]["fingerprint"] != original
            ):
                raise ValueError("Conflito de origem ou laboratório")
            for name, count in previous[0]["counts"].items():
                if (
                    not name.isidentifier()
                    or dest.scalar(text(f'SELECT count(*) FROM {namespace}."{name}"')) != count
                ):
                    raise ValueError("Arquivo central divergente")
            return dict(result, status="already_imported", counts=previous[0]["counts"])
        create_archive(dest, namespace)
        counts = transfer(src, dest)
        check_sidecars(path)
        if file_digest(path) != original:
            raise ValueError("Origem alterada durante a validação")
        dest.execute(
            text("""INSERT INTO public.fleet_archives(lab,fingerprint,counts)
            VALUES (:lab,:hash,CAST(:counts AS jsonb))"""),
            {"lab": lab, "hash": original, "counts": json.dumps(counts)},
        )
        dest.execute(
            text("""INSERT INTO public.fleet_audit(lab,actor,action)
                     VALUES (:lab,'migration','archive import')"""),
            {"lab": lab},
        )
        if apply:
            dest.commit()
        else:
            dest.rollback()
    return dict(result, status="imported" if apply else "validated", counts=counts)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--lab", type=int, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    db = create_engine(get_settings().database_url, hide_parameters=True)
    try:
        report = migrate(args.source, args.lab, db, args.apply)
    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "error": type(exc).__name__,
                    "reason": str(exc)
                    if type(exc) is ValueError
                    else "Falha de integridade ou acesso",
                }
            )
        )
        raise SystemExit(1) from None
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
