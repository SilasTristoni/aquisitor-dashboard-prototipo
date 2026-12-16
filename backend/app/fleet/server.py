"""Central API. Never mount unrestricted desktop routers here."""

import hashlib
import math
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.adapters.base import power_to_watts
from app.api.deps import get_current_user, require_roles
from app.api.routes import create_user, login, me
from app.core.config import get_settings
from app.core.database import SessionLocal, get_db
from app.core.security import hash_password
from app.fleet.wire import Batch, Contract, Heartbeat, Profile, digest
from app.models.entities import (
    Device,
    ElectricalSample,
    MeasurementSession,
    SessionDevice,
    TemperatureChannelValue,
    TemperatureSample,
    User,
)
from app.schemas.contracts import PeriodReportRequest, UserRead
from app.services.period_documents import render_period_pdf
from app.services.period_reporting import PeriodReportDataService
from app.services.period_workbook import render_period_xlsx


@asynccontextmanager
async def lifespan(_):
    settings = get_settings()
    if len(settings.jwt_secret) < 32:
        raise RuntimeError("Configure JWT")
    with SessionLocal() as db:
        db.execute(text("SELECT 1 FROM fleet_version"))
        if not db.scalar(select(User.id).limit(1)):
            if not settings.demo_admin_password or len(settings.demo_admin_password) < 12:
                raise RuntimeError("Configure a senha inicial do administrador")
            db.add(
                User(
                    name=settings.initial_admin_name,
                    email=settings.demo_admin_email.lower(),
                    role="admin",
                    password_hash=hash_password(settings.demo_admin_password),
                )
            )
            db.commit()
    yield


app = FastAPI(lifespan=lifespan, title="ThermoPower Server")
base = "/api/v1/fleet"
app.post("/api/v1/auth/login")(login)
app.get("/api/v1/auth/me", response_model=UserRead)(me)
app.post("/api/v1/users", response_model=UserRead)(create_user)
Db = Annotated[Session, Depends(get_db)]
Viewer = Annotated[User, Depends(get_current_user)]
Admin = Annotated[User, Depends(require_roles("admin"))]
Operator = Annotated[User, Depends(require_roles("admin", "operator"))]
Page = Annotated[int, Query(ge=0, le=10**8)]


@app.exception_handler(RequestValidationError)
def invalid(_, exc):
    return JSONResponse({"detail": "Dados inválidos. Verifique os campos."}, status_code=422)


@app.exception_handler(IntegrityError)
def conflict(_, exc):
    return JSONResponse({"detail": "Cadastro duplicado ou vínculo inválido."}, status_code=409)


@app.get("/health")
def health(db: Db):
    return {"revision": db.scalar(text("SELECT version_num FROM fleet_version"))}


@app.get("/api/v1/build-info")
def build_info():
    return {"demo_credentials": None}


class Name(Contract):
    name: str = Field(min_length=1, max_length=100)


class Registration(Profile):
    lab: int


def rows(db, sql, **args):
    return db.execute(text(sql), args).mappings()


def authorize(db, user, lab):
    if (
        user.role != "admin"
        and not rows(
            db,
            """
        SELECT 1 FROM lab_access WHERE member=:member AND lab=:lab
        """,
            member=user.id,
            lab=lab,
        ).first()
    ):
        raise HTTPException(403, "Sem acesso ao laboratório")


def audit(db, lab, actor, action, run=None):
    rows(
        db,
        """INSERT INTO fleet_audit(lab,actor,action,run)
        VALUES (:lab,:actor,:action,:run)""",
        lab=lab,
        actor=str(actor),
        action=action,
        run=run,
    )


@app.post(base + "/labs")
def new_lab(body: Name, db: Db, user: Admin):
    lab = (
        rows(db, "INSERT INTO laboratories(name) VALUES (:name) RETURNING id", name=body.name)
        .one()
        .id
    )
    audit(db, lab, user.id, "create lab")
    db.commit()
    return {"id": lab}


@app.get(base + "/labs")
def labs(db: Db, user: Viewer, offset: Page = 0):
    return rows(
        db,
        """SELECT id,name FROM laboratories WHERE :admin OR id IN
        (SELECT lab FROM lab_access WHERE member=:member) ORDER BY id LIMIT 50 OFFSET :offset""",
        admin=user.role == "admin",
        member=user.id,
        offset=offset,
    ).all()


@app.get(base + "/users")
def users(db: Db, user: Admin, offset: Page = 0):
    return rows(
        db,
        "SELECT id,name,role FROM users WHERE role!='admin' ORDER BY id LIMIT 50 OFFSET :offset",
        offset=offset,
    ).all()


@app.put(base + "/labs/{lab}/members/{member}")
def grant(lab: int, member: int, enabled: bool, db: Db, user: Admin):
    sql = (
        "INSERT INTO lab_access VALUES (:lab,:member) ON CONFLICT DO NOTHING"
        if enabled
        else "DELETE FROM lab_access WHERE lab=:lab AND member=:member"
    )
    rows(db, sql, lab=lab, member=member)
    audit(db, lab, user.id, f"access {member} {enabled}")
    db.commit()
    return {"enabled": enabled}


def fingerprint(token):
    return hashlib.sha256(token.encode()).hexdigest()


@app.post(base + "/agents")
def register(body: Registration, db: Db, user: Admin, response: Response):
    if body.protocol == "at4532_serial" and body.interval_ms < 5000:
        raise HTTPException(422, "AT4532 requer intervalo mínimo de 5 segundos")
    device = Device(
        name=body.equipment,
        serial_number=body.equipment,
        connection_type="agent",
        protocol=body.protocol,
        metadata_json={"interval_ms": body.interval_ms},
    )
    db.add(device)
    db.flush()
    uid, secret = uuid4(), secrets.token_urlsafe(40)
    rows(
        db,
        """INSERT INTO agents(id,lab,device,credential) VALUES (:id,:lab,:device,:key)""",
        id=uid,
        lab=body.lab,
        device=device.id,
        key=fingerprint(secret),
    )
    audit(db, body.lab, user.id, f"register {uid}")
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"id": uid, "token": secret}


def locked(db, uid, user=None, authorization=""):
    condition = ""
    if user is None:
        if not authorization.startswith("Bearer ") or len(authorization) > 160:
            raise HTTPException(401, "Credencial inválida")
        condition = " AND credential=:key"
    agent = rows(
        db,
        """SELECT a.*,d.protocol,d.name,d.metadata FROM agents a
            JOIN devices d ON d.id=a.device WHERE a.id=:uid"""
        + condition
        + " FOR UPDATE OF a",
        uid=uid,
        key=fingerprint(authorization[7:]),
    ).first()
    if not agent:
        raise HTTPException(401 if user is None else 404, "Agente indisponível")
    if user:
        authorize(db, user, agent.lab)
    return agent


@app.post(base + "/agents/{uid}/credentials/{action}")
def credentials(
    uid: UUID, action: Literal["rotate", "revoke"], db: Db, user: Admin, response: Response
):
    a = locked(db, uid, user)
    token = secrets.token_urlsafe(40) if action == "rotate" else None
    rows(
        db,
        "UPDATE agents SET credential=:key,last_seen=NULL WHERE id=:uid",
        uid=uid,
        key=fingerprint(token) if token else None,
    )
    audit(db, a.lab, user.id, f"{action} {uid}", a.current_run)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"id": uid, "token": token}


@app.get(base + "/labs/{lab}/agents")
def agents(lab: int, db: Db, user: Viewer, offset: Page = 0):
    authorize(db, user, lab)
    return rows(
        db,
        """SELECT a.id,d.name,d.protocol,a.last_seen,a.last_sync,a.status,
        a.current_run,a.desired,a.credential IS NULL AS revoked,
        COALESCE(a.last_seen > now()-interval '30 seconds',false) AS online
        FROM agents a JOIN devices d ON d.id=a.device WHERE a.lab=:lab
        ORDER BY d.name LIMIT 50 OFFSET :offset""",
        lab=lab,
        offset=offset,
    ).all()


@app.post(base + "/agents/{uid}/control/{action}")
def control(
    uid: UUID, action: Literal["start", "stop", "resume"], body: Name, db: Db, user: Operator
):
    a = locked(db, uid, user)
    run = a.current_run
    if action == "start":
        if (
            run
            or not a.credential
            or not a.last_seen
            or (datetime.now(UTC) - a.last_seen > timedelta(seconds=30))
        ):
            raise HTTPException(409, "Agente ocupado ou indisponível")
        session = MeasurementSession(
            device_id=a.device,
            user_id=user.id,
            name=body.name,
            sample_interval_ms=a.metadata["interval_ms"],
            acquisition_mode="simulator" if a.protocol == "simulator" else "distributed",
            metadata_json={"agent": str(uid), "laboratory": a.lab, "protocol": a.protocol},
        )
        db.add(session)
        db.flush()
        run = session.id
        role = {"simulator": "combined", "gpm8213_serial": "electrical"}.get(
            a.protocol, "temperature"
        )
        db.add(SessionDevice(session_id=run, device_id=a.device, role=role))
        rows(db, "INSERT INTO fleet_runs(session_id,agent) VALUES (:run,:uid)", run=run, uid=uid)
    elif not run or (
        action == "resume"
        and (
            a.desired != "start"
            or a.status.get("state") not in ("interrupted", "storage")
            or a.status.get("run") != run
            or a.status.get("generation") != a.generation
        )
    ):
        raise HTTPException(409, "Estado incompatível com o comando")
    rows(
        db,
        """UPDATE agents SET current_run=:run, desired=:state,
        generation=generation+1 WHERE id=:uid""",
        run=run,
        uid=uid,
        state="stop" if action == "stop" else "start",
    )
    audit(db, a.lab, user.id, action, run)
    db.commit()
    return {"run": run}


@app.post(base + "/agents/{uid}/heartbeat")
def heartbeat(uid: UUID, body: Heartbeat, db: Db, authorization: str = Header("")):
    a = locked(db, uid, authorization=authorization)
    if (body.equipment, body.protocol, body.interval_ms) != (
        a.name,
        a.protocol,
        a.metadata["interval_ms"],
    ):
        raise HTTPException(409, "Equipamento ou intervalo divergente")
    run, action = a.current_run, a.desired
    if body.state != a.status.get("state") or body.outages != a.status.get("outages"):
        audit(db, a.lab, uid, f"{body.state} outages={body.outages}", run)
    if (
        run
        and body.run is None
        and a.status.get("run") == run
        and a.status.get("state") != "draining"
    ):
        raise HTTPException(409, "Fila ausente. Verifique a recuperação local.")
    if run and body.run == run and body.state == "draining" and not body.pending:
        last = rows(db, "SELECT last_seq FROM fleet_runs WHERE session_id=:run", run=run).one()
        if last.last_seq != body.last_seq:
            raise HTTPException(409, "Confirmação de encerramento incompleta")
        session = db.get(MeasurementSession, run)
        session.status = "completed"
        session.ended_at = datetime.now(UTC)
        audit(db, a.lab, uid, "finish", run)
        run, action = None, "idle"
    rows(
        db,
        """UPDATE agents SET status=CAST(:status AS jsonb),last_seen=now(),
            current_run=:run,desired=:action WHERE id=:uid""",
        uid=uid,
        status=body.model_dump_json(),
        run=run,
        action=action,
    )
    db.commit()
    return {"run": run, "generation": a.generation, "action": action}


def persist(db, agent, run, s):
    common = dict(
        session_id=run,
        device_id=agent.device,
        device_timestamp=s.device_timestamp,
        received_timestamp=s.received_timestamp,
        quality=s.quality,
        sequence=s.seq,
        source="simulator" if agent.protocol == "simulator" else "live",
        raw_payload=s.raw_payload,
    )
    if agent.protocol in ("simulator", "gpm8213_serial"):
        try:
            valid = (s.raw_power is None and s.power_w is None and s.quality == "missing") or (
                s.raw_power is not None
                and s.power_w is not None
                and math.isclose(
                    power_to_watts(s.raw_power, s.raw_power_unit), s.power_w, rel_tol=1e-9
                )
            )
        except ValueError:
            valid = False
        if not valid:
            raise HTTPException(422, "Potência inconsistente")
        db.add(
            ElectricalSample(
                **common,
                active_power_w=s.power_w,
                original_values=s.raw_values or {"active_power": s.raw_power},
                original_units=s.raw_units or {"active_power": s.raw_power_unit},
                voltage_v=s.voltage_v,
                current_a=s.current_a,
                apparent_power_va=s.apparent_power_va,
                reactive_power_var=s.reactive_power_var,
                power_factor=s.power_factor,
                voltage_frequency_hz=s.voltage_frequency_hz,
                current_frequency_hz=s.current_frequency_hz,
            )
        )
    if agent.protocol != "gpm8213_serial":
        if not s.temperatures_c or (agent.protocol != "simulator" and len(s.temperatures_c) != 32):
            raise HTTPException(422, "Canais incompletos")
        db.add(
            TemperatureSample(
                **common,
                ambient_temperature_c=s.ambient_temperature_c,
                channels=[
                    TemperatureChannelValue(
                        channel=i + 1,
                        temperature_c=v,
                        original_value=v,
                        quality=s.channel_quality[i]
                        if i < len(s.channel_quality)
                        else "missing"
                        if v is None
                        else "good",
                    )
                    for i, v in enumerate(s.temperatures_c)
                ],
            )
        )


@app.post(base + "/agents/{uid}/batches")
def batches(uid: UUID, body: Batch, db: Db, authorization: str = Header("")):
    a = locked(db, uid, authorization=authorization)
    if body.run != a.current_run:
        raise HTTPException(409, "Ensaio divergente")
    last = (
        rows(db, "SELECT last_seq FROM fleet_runs WHERE session_id=:run", run=body.run)
        .one()
        .last_seq
    )
    first = body.samples[0].seq
    for expected, s in enumerate(body.samples, first):
        if s.seq != expected or s.seq > last + 1:
            raise HTTPException(409, "Lote fora de ordem")
        checksum = digest(s.model_dump(mode="json"))
        if s.seq <= last:
            old = rows(
                db,
                "SELECT digest FROM fleet_receipts WHERE run=:run AND seq=:seq",
                run=body.run,
                seq=s.seq,
            ).one()
            if old.digest != checksum:
                raise HTTPException(409, "Reenvio com conteúdo divergente")
            continue
        persist(db, a, body.run, s)
        rows(
            db,
            "INSERT INTO fleet_receipts VALUES (:run,:seq,:hash)",
            run=body.run,
            seq=s.seq,
            hash=checksum,
        )
        last = s.seq
    rows(db, "UPDATE fleet_runs SET last_seq=:last WHERE session_id=:run", last=last, run=body.run)
    rows(db, "UPDATE agents SET last_sync=now() WHERE id=:uid", uid=uid)
    receipt = digest(body.model_dump(mode="json"))
    db.commit()
    return {"receipt": receipt}


@app.get(base + "/labs/{lab}/runs")
def history(lab: int, db: Db, user: Viewer, offset: Page = 0):
    authorize(db, user, lab)
    return rows(
        db,
        """SELECT m.id,m.name,m.started_at,m.ended_at,m.status,
        r.last_seq,d.name AS equipment,u.name AS operator,d.protocol FROM fleet_runs r
        JOIN agents a ON a.id=r.agent JOIN measurement_sessions m ON m.id=r.session_id
        JOIN devices d ON d.id=a.device JOIN users u ON u.id=m.user_id
        WHERE a.lab=:lab ORDER BY m.id DESC LIMIT 50 OFFSET :offset""",
        lab=lab,
        offset=offset,
    ).all()


@app.get(base + "/labs/{lab}/audit")
def events(lab: int, db: Db, user: Viewer, offset: Page = 0):
    authorize(db, user, lab)
    return rows(
        db,
        """SELECT * FROM fleet_audit WHERE lab=:lab ORDER BY id DESC
        LIMIT 50 OFFSET :offset""",
        lab=lab,
        offset=offset,
    ).all()


@app.get(base + "/runs/{run}/{kind}")
def result(
    run: int,
    kind: Literal["chart", "pdf", "xlsx"],
    db: Db,
    user: Viewer,
    channel: Annotated[int, Query(ge=1, le=32)] = 1,
):
    match = rows(
        db,
        """SELECT a.lab FROM fleet_runs r JOIN agents a ON a.id=r.agent
               WHERE r.session_id=:run""",
        run=run,
    ).first()
    if not match:
        raise HTTPException(404, "Ensaio não encontrado")
    authorize(db, user, match.lab)
    if kind == "chart":
        return rows(
            db,
            """SELECT r.seq,e.active_power_w AS watts,c.temperature_c AS celsius,
            coalesce(e.received_timestamp,t.received_timestamp) AS time
            FROM (SELECT seq FROM fleet_receipts WHERE run=:run ORDER BY seq DESC LIMIT 600) r
            LEFT JOIN electrical_samples e ON e.session_id=:run AND e.sequence=r.seq
            LEFT JOIN temperature_samples t ON t.session_id=:run AND t.sequence=r.seq
            LEFT JOIN temperature_channel_values c ON c.sample_id=t.id AND c.channel=:channel
            ORDER BY r.seq""",
            run=run,
            channel=channel,
        ).all()
    return report(db, user, match.lab, run, kind)


@app.get(base + "/labs/{lab}/archive")
def archive(lab: int, db: Db, user: Viewer, offset: Page = 0):
    authorize(db, user, lab)
    if not rows(db, "SELECT 1 FROM fleet_archives WHERE lab=:lab", lab=lab).first():
        return []
    return rows(
        db,
        f"""SELECT id,name,started_at,ended_at FROM archive_{int(lab)}.measurement_sessions
                 ORDER BY id DESC LIMIT 50 OFFSET :offset""",
        offset=offset,
    ).all()


@app.get(base + "/labs/{lab}/archive/{run}/{kind}")
def historic_report(lab: int, run: int, kind: Literal["pdf", "xlsx"], db: Db, user: Viewer):
    authorize(db, user, lab)
    if not rows(db, "SELECT 1 FROM fleet_archives WHERE lab=:lab", lab=lab).first():
        raise HTTPException(404, "Arquivo inexistente")
    # Separate identity map prevents collisions with the authenticated central user.
    with Session(bind=db.get_bind()) as history_db:
        history_db.execute(text(f"SET LOCAL search_path TO archive_{int(lab)}"))
        response = report(history_db, user, lab, run, kind, archived=True)
    audit(db, lab, user.id, f"archive {run} export {kind}")
    db.commit()
    return response


def report(db, user, lab, run, kind, archived=False):
    session = db.get(MeasurementSession, run)
    if not session:
        raise HTTPException(404, "Ensaio não encontrado")
    request = PeriodReportRequest(
        start=session.started_at,
        end=session.ended_at or datetime.now(UTC),
        session_ids=[run],
        title=f"Ensaio {session.name}",
        use_device_timestamp=False,
    )
    try:
        data = PeriodReportDataService(db).collect(request)
    except ValueError as exc:
        raise HTTPException(422, "Confira o período e a disponibilidade de leituras") from exc
    render = render_period_pdf if kind == "pdf" else render_period_xlsx
    content = render(data, request)
    if not archived:
        audit(db, lab, user.id, "export " + kind, run)
        db.commit()
    return Response(
        content,
        media_type="application/pdf"
        if kind == "pdf"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="ensaio-{run}.{kind}"'},
    )
