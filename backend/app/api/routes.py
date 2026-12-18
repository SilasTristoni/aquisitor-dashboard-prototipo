import asyncio
import errno
import io
import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import Float, Integer, cast, delete, func, or_, select, update
from sqlalchemy.orm import Session, selectinload
from starlette.concurrency import run_in_threadpool

from app.adapters.simulator import SCENARIOS
from app.adapters.specific import ProtocolDocumentationRequired
from app.adapters.transports import SerialTransportConfiguration, SerialTransportError
from app.api.analysis_routes import analysis_period
from app.api.deps import get_current_user, require_roles, validate_websocket_access
from app.core.config import get_settings
from app.core.database import engine, get_db
from app.core.observability import build_metadata, request_context, sanitize
from app.core.security import (
    create_access_token,
    hash_password,
    login_rate_limiter,
    verify_password,
)
from app.importers import At4532XlsxImporter, Gpm8213TxtImporter
from app.models.entities import (
    AlertEvent,
    AlertRule,
    ChannelConfiguration,
    ChannelProfile,
    ChannelProfileValue,
    Device,
    ElectricalSample,
    Measurement,
    MeasurementSession,
    Report,
    SessionAnnotation,
    SessionChannelConfiguration,
    SessionDevice,
    SessionShare,
    SystemEvent,
    TemperatureChannelValue,
    TemperatureMeasurement,
    TemperatureSample,
    User,
)
from app.schemas.contracts import (
    AlertRuleInput,
    ChannelInput,
    ChannelProfileCreate,
    DeviceInput,
    LoginRequest,
    OfflineReportRequest,
    PeriodReportRequest,
    ProtocolProbeRequest,
    SerialDiagnosticCloseRequest,
    SerialDiagnosticOpenRequest,
    SerialDiagnosticReadRequest,
    SessionCreate,
    SessionStartResult,
    SessionUpdate,
    SimulatorConfigInput,
    SourceConnectionRequest,
    SourceConnectionResult,
    TokenResponse,
    UsbAssociationRequest,
    UserCreate,
    UserRead,
)
from app.services import report_files
from app.services.acquisition import acquisition_service
from app.services.device_policy import (
    AT4532_PENDING_PROTOCOL_STATUS,
    at4532_has_current_measurement_verification,
    invalidate_stale_at4532_verification,
    mark_at4532_verified_by_measurement,
)
from app.services.diagnostic_export import create_diagnostic_zip
from app.services.imports import create_import_session
from app.services.offline_report import render_offline_report
from app.services.period_documents import (
    render_executive_summary,
    render_period_chart,
    render_period_pdf,
    safe_report_filename,
)
from app.services.period_reporting import PeriodReportDataService
from app.services.period_workbook import render_period_csv, render_period_xlsx
from app.services.protocol_probe import protocol_probe_service
from app.services.reporting import create_chart_image, create_csv, create_pdf, create_xlsx
from app.services.serial_diagnostic import real_serial_diagnostic_service
from app.services.session_clock import utc
from app.services.statistics import executive_statistics, session_statistics
from app.services.synchronization import synchronized_series
from app.services.usb_discovery import usb_discovery_service
from app.services.websocket import websocket_hub

router = APIRouter(prefix="/api/v1")
settings = get_settings()
Db = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
_AT4532_SERVER_METADATA_FIELDS = {
    "physical_validation",
    "protocol_status",
    "protocol_verified_at",
    "protocol_verification",
    "usb",
}


def _device_input_metadata(payload: DeviceInput) -> dict:
    metadata = dict(payload.metadata)
    if payload.protocol == "at4532_serial":
        for field in _AT4532_SERVER_METADATA_FIELDS:
            metadata.pop(field, None)
        metadata.pop("serial", None)
        metadata["protocol_status"] = AT4532_PENDING_PROTOCOL_STATUS
        metadata["physical_validation"] = "pending"
    if payload.serial_settings is not None:
        metadata["serial"] = payload.serial_settings.model_dump()
    return metadata


def _source_protocol_error(role: str, device: Device) -> str | None:
    if role == "electrical" and device.protocol == "wh_xl32_modbus":
        return "WH-XL-32 é uma fonte térmica."
    if role == "electrical" and device.protocol == "at4532_serial":
        return "O AT4532 não pode ser usado como fonte elétrica."
    if role == "thermal" and device.protocol == "gpm8213_serial":
        return "O GPM-8213 não pode ser usado como fonte térmica."
    return None


def _source_failure(device_id: int, message: str) -> dict:
    return {
        "device_id": device_id,
        "requested": True,
        "success": False,
        "status": "error",
        "error": message,
        "runtime_status": None,
    }


def _update_connection_overall(result: dict) -> dict:
    successes = sum(result[role]["success"] for role in ("electrical", "thermal"))
    result["overall"] = "both" if successes == 2 else "partial" if successes else "none"
    return result


async def _safe_upload(upload: UploadFile, extension: str) -> bytes:
    filename = (upload.filename or "").replace("\\", "/").split("/")[-1]
    if not filename.lower().endswith(extension):
        raise HTTPException(status_code=415, detail=f"Envie um arquivo {extension.upper()}")
    payload = await upload.read(settings.max_upload_bytes + 1)
    if len(payload) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="Arquivo excede o limite permitido")
    if not payload:
        raise HTTPException(status_code=422, detail="Arquivo vazio")
    return payload


def _session_device_ids(db: Session, session: MeasurementSession) -> list[int]:
    ids = list(
        db.scalars(select(SessionDevice.device_id).where(SessionDevice.session_id == session.id))
    )
    return ids or [session.device_id]


def _page(items: list, total: int, page: int, page_size: int) -> dict:
    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": (total + page_size - 1) // page_size,
    }


def _orm_dict(item: object) -> dict:
    return {column.key: getattr(item, column.key) for column in item.__table__.columns}


def _duration_seconds(start: datetime, end: datetime | None) -> float:
    actual_end = end or datetime.now(UTC)
    normalized_start = start if start.tzinfo else start.replace(tzinfo=UTC)
    normalized_end = actual_end if actual_end.tzinfo else actual_end.replace(tzinfo=UTC)
    return max(0, (normalized_end - normalized_start).total_seconds())


def _device_dict(device: Device, *, configuration_conflicts: list[dict] | None = None) -> dict:
    result = {
        "id": device.id,
        "name": device.name,
        "manufacturer": device.manufacturer,
        "model": device.model,
        "serial_number": device.serial_number,
        "connection_type": device.connection_type,
        "port": device.port,
        "baud_rate": device.baud_rate,
        "protocol": device.protocol,
        "active": device.active,
        "metadata": device.metadata_json,
        "last_connected_at": device.last_connected_at,
        "created_at": device.created_at,
    }
    if configuration_conflicts:
        result["configuration_conflicts"] = configuration_conflicts
    return result


def _device_configuration_conflicts(db: Session, device: Device) -> list[dict]:
    if device.protocol != "at4532_serial" or not device.port:
        return []
    conflicts = list(
        db.scalars(
            select(Device).where(
                Device.id != device.id,
                func.lower(Device.port) == device.port.casefold(),
                or_(Device.protocol == "at4532_serial", Device.model == "AT4532"),
            )
        )
    )
    return [
        {
            "id": conflict.id,
            "name": conflict.name,
            "port": conflict.port,
            "baud_rate": conflict.baud_rate,
            "active": conflict.active,
            "configuration_status": (conflict.metadata_json or {}).get(
                "configuration_status", "historical_conflict"
            ),
        }
        for conflict in conflicts
    ]


def _ensure_active_port_is_unique(
    db: Session,
    *,
    port: str | None,
    active: bool,
    connection_type: str,
    exclude_device_id: int | None = None,
) -> None:
    if not active or connection_type == "simulator" or not port:
        return
    conditions = [Device.active.is_(True), func.lower(Device.port) == port.casefold()]
    if exclude_device_id is not None:
        conditions.append(Device.id != exclude_device_id)
    conflict = db.scalar(select(Device).where(*conditions))
    if conflict:
        raise HTTPException(
            status_code=409,
            detail=(
                f'A porta {port} já é controlada pelo cadastro ativo "{conflict.name}". '
                "Arquive ou migre o cadastro conflitante antes de continuar."
            ),
        )


@router.post("/auth/login", response_model=TokenResponse)
def login(payload: LoginRequest, request: Request, db: Db) -> TokenResponse:
    key = f"{request.client.host if request.client else 'unknown'}:{payload.email.lower()}"
    login_rate_limiter.check(key, time.monotonic())
    user = db.scalar(select(User).where(func.lower(User.email) == payload.email.lower()))
    if not user or not user.active or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="E-mail ou senha inválidos")
    login_rate_limiter.clear(key)
    db.add(SystemEvent(level="info", category="login", message=f"Login de {user.email}"))
    db.commit()
    return TokenResponse(
        access_token=create_access_token(str(user.id), user.role),
        expires_in=settings.access_token_minutes * 60,
        user={"id": user.id, "name": user.name, "email": user.email, "role": user.role},
    )


@router.get("/build-info")
def build_info() -> dict:
    return {
        **build_metadata(),
        "environment": settings.environment,
        "demo_credentials": None,
    }


@router.get("/auth/me", response_model=UserRead)
def me(user: CurrentUser) -> User:
    return user


@router.get("/users", response_model=list[UserRead])
def list_users(db: Db, _: User = Depends(require_roles("admin"))) -> list[User]:
    return list(db.scalars(select(User).order_by(User.name)))


@router.post("/users", response_model=UserRead, status_code=201)
def create_user(payload: UserCreate, db: Db, _: User = Depends(require_roles("admin"))) -> User:
    if db.scalar(select(User).where(func.lower(User.email) == payload.email.lower())):
        raise HTTPException(status_code=409, detail="E-mail já cadastrado")
    user = User(
        name=payload.name,
        email=payload.email.lower(),
        password_hash=hash_password(payload.password),
        role=payload.role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@router.get("/devices")
def list_devices(db: Db, _: CurrentUser) -> list[dict]:
    conditions = [Device.active.is_(True)]
    if settings.environment not in {"development", "test"}:
        conditions.append(Device.protocol != "simulator")
    devices = list(db.scalars(select(Device).where(*conditions).order_by(Device.name)))
    return [
        _device_dict(
            device,
            configuration_conflicts=_device_configuration_conflicts(db, device),
        )
        for device in devices
    ]


@router.post("/devices", status_code=201)
def create_device(payload: DeviceInput, db: Db, _: User = Depends(require_roles("admin"))) -> dict:
    if payload.protocol == "simulator" and settings.environment not in {"development", "test"}:
        raise HTTPException(
            status_code=403,
            detail="O simulador está disponível somente em desenvolvimento e testes.",
        )
    _ensure_active_port_is_unique(
        db,
        port=payload.port,
        active=payload.active,
        connection_type=payload.connection_type,
    )
    metadata = _device_input_metadata(payload)
    device = Device(
        name=payload.name,
        manufacturer=payload.manufacturer,
        model=payload.model,
        serial_number=payload.serial_number,
        connection_type=payload.connection_type,
        port=payload.port,
        baud_rate=payload.baud_rate,
        protocol=payload.protocol,
        active=payload.active,
        metadata_json=metadata,
    )
    db.add(device)
    db.flush()
    colors = ["#3667E9", "#16A66A", "#F39B22", "#DF5668", "#7857D8", "#1FA7BD"]
    for channel in range(1, 33):
        db.add(
            ChannelConfiguration(
                device_id=device.id,
                channel=channel,
                name=f"Termopar {channel}",
                enabled=payload.protocol == "wh_xl32_modbus" or channel <= 8,
                color=colors[(channel - 1) % len(colors)],
            )
        )
    db.commit()
    db.refresh(device)
    return _device_dict(device)


@router.get("/device-ports")
def list_device_ports(db: Db, _: CurrentUser) -> list[dict]:
    return usb_discovery_service.discover(db, _active_device_ports(db))


def _active_device_ports(db: Session) -> set[str]:
    device_ids = list(acquisition_service.runtimes)
    if not device_ids:
        return set()
    runtime_ports = {
        port for runtime in acquisition_service.runtimes.values()
        if (port := getattr(runtime.adapter, "port", None))
    }
    return runtime_ports | {
        port for port in db.scalars(select(Device.port).where(Device.id.in_(device_ids))) if port
    }


@router.get("/hardware/discovery")
def discover_hardware(db: Db, _: CurrentUser) -> list[dict]:
    return usb_discovery_service.discover(db, _active_device_ports(db))


@router.post("/hardware/discovery/associate")
def associate_discovered_hardware(
    payload: UsbAssociationRequest,
    db: Db,
    _: User = Depends(require_roles("admin", "operator")),
) -> dict:
    try:
        return usb_discovery_service.associate(db, payload.port, payload.device_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _serial_diagnostic_http_error(exc: SerialTransportError) -> HTTPException:
    status = {
        "port_busy": 409,
        "port_owned_by_thermopower": 409,
        "diagnostic_already_open": 409,
        "port_not_found": 404,
        "diagnostic_session_not_found": 404,
        "driver_unavailable": 422,
    }.get(exc.code, 422)
    return HTTPException(status_code=status, detail=str(exc))


@router.post("/hardware/serial-diagnostic/open")
async def open_serial_diagnostic(
    payload: SerialDiagnosticOpenRequest,
    _: User = Depends(require_roles("admin")),
) -> dict:
    if payload.use_engineering_assumption_8n1:
        data_bits, parity, stop_bits = 8, "N", 1
        parameters_source = "engineering_assumption"
        physical_validation = "pending"
    else:
        data_bits = payload.data_bits
        parity = payload.parity
        stop_bits = payload.stop_bits
        parameters_source = "user_confirmed"
        physical_validation = "parameters_confirmed"
    configuration = SerialTransportConfiguration(
        port=payload.port,
        baud_rate=payload.baud_rate,
        data_bits=data_bits,
        parity=parity,
        stop_bits=stop_bits,
        timeout_s=payload.timeout_s,
        read_timeout_s=payload.read_timeout_s,
        line_terminator=payload.line_terminator,
        framing=payload.framing,
    )
    try:
        return await real_serial_diagnostic_service.open(
            configuration,
            parameters_source=parameters_source,
            physical_validation=physical_validation,
        )
    except SerialTransportError as exc:
        raise _serial_diagnostic_http_error(exc) from exc


@router.post("/hardware/serial-diagnostic/read")
async def read_serial_diagnostic(
    payload: SerialDiagnosticReadRequest,
    _: User = Depends(require_roles("admin")),
) -> dict:
    try:
        return await real_serial_diagnostic_service.read(payload.session_id, payload.max_bytes)
    except SerialTransportError as exc:
        raise _serial_diagnostic_http_error(exc) from exc


@router.post("/hardware/serial-diagnostic/close")
async def close_serial_diagnostic(
    payload: SerialDiagnosticCloseRequest,
    _: User = Depends(require_roles("admin")),
) -> dict:
    try:
        return await real_serial_diagnostic_service.close(payload.session_id)
    except SerialTransportError as exc:
        raise _serial_diagnostic_http_error(exc) from exc


@router.put("/devices/{device_id}")
def update_device(
    device_id: int, payload: DeviceInput, db: Db, _: User = Depends(require_roles("admin"))
) -> dict:
    device = db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Equipamento não encontrado")
    _ensure_active_port_is_unique(
        db,
        port=payload.port,
        active=payload.active,
        connection_type=payload.connection_type,
        exclude_device_id=device_id,
    )
    current_metadata = dict(device.metadata_json or {})
    preserved_at4532_metadata = {}
    if device.protocol == "at4532_serial":
        for field in ("usb", "physical_validation"):
            if field in current_metadata:
                value = current_metadata[field]
                preserved_at4532_metadata[field] = dict(value) if isinstance(value, dict) else value
        if payload.serial_settings is None and "serial" in current_metadata:
            preserved_at4532_metadata["serial"] = dict(current_metadata["serial"])
    preserved_verification = {}
    if device.protocol == "at4532_serial" and at4532_has_current_measurement_verification(device):
        preserved_verification = {
            field: current_metadata[field]
            for field in _AT4532_SERVER_METADATA_FIELDS
            if field in current_metadata
        }
    protocols = {device.protocol, payload.protocol}
    if len(protocols) > 1 and "wh_xl32_modbus" in protocols:
        raise HTTPException(409, "Crie um novo cadastro para preservar a identidade histórica.")
    for field, value in payload.model_dump(exclude={"metadata", "serial_settings"}).items():
        setattr(device, field, value)
    metadata = _device_input_metadata(payload)
    if payload.protocol == "at4532_serial":
        metadata.update(preserved_at4532_metadata)
        if preserved_verification:
            metadata.update(preserved_verification)
    if "acquisition_interval_s" in current_metadata:
        metadata.setdefault("acquisition_interval_s", current_metadata["acquisition_interval_s"])
    device.metadata_json = metadata
    if payload.protocol == "at4532_serial":
        invalidate_stale_at4532_verification(device)
    db.commit()
    db.refresh(device)
    return _device_dict(device)


@router.patch("/devices/{device_id}/cadence/{seconds}")
async def set_source_cadence(
    device_id: int, seconds: int, db: Db, _: User = Depends(require_roles("admin"))
) -> dict:
    device = db.get(Device, device_id)
    if not device:
        raise HTTPException(404, "Equipamento não encontrado.")
    if seconds not in (1, 2, 3, 5) or device.protocol not in {"wh_xl32_modbus", "gpm8213_serial"}:
        raise HTTPException(422, "Intervalo ou equipamento incompatível.")
    if device_id in acquisition_service.runtimes:
        raise HTTPException(409, "Desconecte a fonte antes de alterar o intervalo.")
    device.metadata_json = {**(device.metadata_json or {}), "acquisition_interval_s": seconds}
    db.commit()
    return _device_dict(device)


@router.delete("/devices/{device_id}", status_code=204)
def delete_device(device_id: int, db: Db, user: User = Depends(require_roles("admin"))) -> Response:
    device = db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Equipamento não encontrado")
    if device_id in acquisition_service.runtimes:
        raise HTTPException(status_code=409, detail="Desconecte o equipamento antes de remover")
    device.active = False
    db.add(
        SystemEvent(
            device_id=device.id,
            category="configuration",
            message=f"Equipamento arquivado por {user.email}",
        )
    )
    db.commit()
    return Response(status_code=204)


@router.post("/devices/{device_id}/connect")
async def connect_device(
    device_id: int, _: User = Depends(require_roles("admin", "operator"))
) -> dict:
    from app.services.session_recovery import recovery_service

    recovery_service.require_ready()
    try:
        return await acquisition_service.connect(device_id)
    except ProtocolDocumentationRequired as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SerialTransportError as exc:
        raise _serial_diagnostic_http_error(exc) from exc
    except (ValueError, RuntimeError, ConnectionError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/devices/connect-sources")
async def connect_device_sources(
    payload: SourceConnectionRequest,
    db: Db,
    _: User = Depends(require_roles("admin", "operator")),
) -> SourceConnectionResult:
    from app.services.session_recovery import recovery_service

    recovery_service.require_ready()
    valid_ids: dict[str, int | None] = {"electrical": None, "thermal": None}
    failures: dict[str, dict] = {}
    requested_ids = {
        "electrical": payload.electrical_device_id,
        "thermal": payload.thermal_device_id,
    }
    for role, device_id in requested_ids.items():
        if device_id is None:
            continue
        device = db.get(Device, device_id)
        if not device or not device.active:
            failures[role] = _source_failure(device_id, "Equipamento não encontrado ou inativo.")
            continue
        if protocol_error := _source_protocol_error(role, device):
            failures[role] = _source_failure(device_id, protocol_error)
            continue
        valid_ids[role] = device_id

    result = await acquisition_service.connect_sources(
        electrical_device_id=valid_ids["electrical"],
        thermal_device_id=valid_ids["thermal"],
    )
    result.update(failures)
    return SourceConnectionResult.model_validate(_update_connection_overall(result))


@router.post("/devices/{device_id}/disconnect", status_code=204)
async def disconnect_device(
    device_id: int, _: User = Depends(require_roles("admin", "operator"))
) -> Response:
    await acquisition_service.disconnect(device_id)
    return Response(status_code=204)


@router.get("/devices/{device_id}/status")
async def device_status(device_id: int, _: CurrentUser) -> dict:
    return await acquisition_service.status(device_id)


@router.post("/devices/{device_id}/protocol-probe")
async def run_documented_protocol_probe(
    device_id: int,
    payload: ProtocolProbeRequest,
    db: Db,
    _: User = Depends(require_roles("admin", "operator")),
) -> dict:
    device = db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Equipamento não encontrado")
    if device.protocol == "gpm8213_serial" and device.serial_number:
        usb_discovery_service.discover(db, _active_device_ports(db))
        db.refresh(device)
    try:
        report = await protocol_probe_service.run(device, payload.mode)
        if (
            device.protocol == "at4532_serial"
            and report.get("result") in {"passed", "passed_with_warning"}
            and report.get("transport_closed") is True
            and report.get("protocol_status") == "verified_by_measurement"
            and report.get("readings")
        ):
            mark_at4532_verified_by_measurement(device, report["timestamp"])
            db.commit()
        return report
    except SerialTransportError as exc:
        raise _serial_diagnostic_http_error(exc) from exc
    except (ValueError, RuntimeError, ConnectionError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/devices/{device_id}/acquisition-diagnostics")
async def acquisition_diagnostics(
    device_id: int, _: CurrentUser,
    after_sequence: int = Query(0, ge=0), page_size: int = Query(100, ge=1, le=256),
) -> dict:
    runtime = acquisition_service.runtimes.get(device_id)
    if runtime is None:
        raise HTTPException(
            status_code=409, detail="Nenhuma aquisi\u00e7\u00e3o ativa nesta fonte."
        )
    transactions = [dict(item) for item in getattr(runtime.adapter, "transactions", [])
                    if item.get("sample_sequence") is not None]
    available = [item for item in transactions if item["sample_sequence"] > after_sequence]
    items = available[:page_size]
    return {
        "status": await acquisition_service.status(device_id), "items": items,
        "page_size": page_size, "has_more": len(available) > page_size,
        "next_sequence": items[-1]["sample_sequence"] if items else after_sequence,
        "history_truncated": bool(transactions and
                                  transactions[0]["sample_sequence"] > after_sequence + 1),
    }


@router.get("/devices/{device_id}/diagnostic-export")
async def export_complete_diagnostic(
    device_id: int,
    db: Db,
    _: User = Depends(require_roles("admin", "operator")),
) -> StreamingResponse:
    device = db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Equipamento não encontrado")
    probe = (await protocol_probe_service.run(device, "read")
             if device_id in acquisition_service.runtimes
             else protocol_probe_service.latest_results.get(device_id))
    if not probe:
        raise HTTPException(
            status_code=409,
            detail="Execute primeiro o Teste de Protocolo Documentado para incluir TX/RX.",
        )
    discoveries = usb_discovery_service.discover(db, _active_device_ports(db))
    physical_devices = list(
        db.scalars(select(Device).where(Device.protocol.in_(["at4532_serial", "gpm8213_serial"])))
    )
    integration = await acquisition_service.integration_snapshot()
    payload = create_diagnostic_zip(
        device,
        probe,
        discoveries,
        integration=integration,
        devices=physical_devices,
    )
    filename = f"ThermoPower-diagnostic-{device.model or device.id}.zip"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


async def _test_wh_xl32(device: Device) -> dict:
    # Observe an active reader or take the same per-port reservation as connect.
    if device.id in acquisition_service.runtimes:
        status = await acquisition_service.status(device.id)
        latest = status.get("latest_reading") or {}
        error = status.get("last_error")
    else:
        try:
            async with acquisition_service.diagnostic_port(device.port or ""):
                adapter = acquisition_service._adapter_for(device)
                try:
                    await adapter.connect()
                    latest = (await adapter.sweep()).model_dump(mode="json")
                finally:
                    await adapter.disconnect()
            error = None
        except (OSError, RuntimeError, ValueError) as exc:
            error, latest = str(exc), {}
    qualities = latest.get("channel_quality", [])
    ok = len(qualities) == 32 and not error
    message = error or (f"{qualities.count('good')} canais válidos, "
                        f"{qualities.count('open_sensor')} possíveis OPEN.")
    return {"detected_channels": len(qualities), "physical_validation": "pending",
            "stages": [{"key": "reading", "label": "WH-XL-32 · Modbus RTU 03",
                        "status": "passed" if ok else "failed", "message": message}]}


@router.post("/devices/{device_id}/test")
async def test_device_connection(
    device_id: int, db: Db, _: User = Depends(require_roles("admin", "operator"))
) -> dict:
    was_connected = device_id in acquisition_service.runtimes
    started = time.monotonic()
    device = db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Equipamento não encontrado")
    if device.protocol == "wh_xl32_modbus":
        return await _test_wh_xl32(device)
    if was_connected:
        return await protocol_probe_service.run(device, "full")
    try:
        acquisition_service.assert_diagnostic_port_available(device.port or "")
    except SerialTransportError as exc:
        raise _serial_diagnostic_http_error(exc) from exc
    stages = [
        {"key": "usb", "label": "USB detectado", "status": "passed" if device.port else "failed"},
        {
            "key": "identity",
            "label": "Identidade",
            "status": "pending",
            "message": "Aguardando resposta de identidade.",
        },
        {"key": "port", "label": "Porta", "status": "passed" if device.port else "failed"},
        {"key": "protocol", "label": "Protocolo", "status": "pending"},
        {"key": "configuration", "label": "Configuração", "status": "pending"},
        {"key": "reading", "label": "Leitura", "status": "pending"},
        {"key": "acquisition", "label": "Aquisição", "status": "pending"},
    ]
    try:
        status = await acquisition_service.connect(device_id)
        stages[3]["status"] = "passed"
        runtime = acquisition_service.runtimes[device_id]
        for _ in range(30):
            if runtime.latest:
                break
            await asyncio.sleep(0.1)
        info = await runtime.adapter.get_device_information()
        adapter_status = await runtime.adapter.get_status()
        identity_status = info.capabilities.get("identity_status")
        stages[1]["status"] = "passed" if identity_status == "confirmed" else "warning"
        stages[1]["message"] = (
            "Identidade confirmada pelo instrumento."
            if identity_status == "confirmed"
            else "*IDN? sem resposta; protocolo comprovado por FETCH? documentado."
        )
        stages[4]["status"] = "passed"
        stages[4]["message"] = "Configuração documentada transmitida."
        received = runtime.latest is not None
        stages[5]["status"] = "passed" if received else "failed"
        stages[6]["status"] = "passed" if received else "not_run"
        if not received:
            stages[5]["message"] = (
                "Formato recebido não reconhecido."
                if adapter_status.read_errors
                else "Instrumento não respondeu."
            )
        else:
            stages[5]["message"] = "Leitura recebida."
            stages[6]["message"] = "Comunicação estabelecida."
        return {
            "port_open": adapter_status.connected,
            "data_received": received,
            "format_recognized": received,
            "approximate_frequency_hz": adapter_status.messages_per_second,
            "detected_channels": len(runtime.latest.temperatures_c) if runtime.latest else 0,
            "errors": adapter_status.read_errors,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "information": info.model_dump(mode="json"),
            "status": status,
            "stages": stages,
            "physical_validation": "pending",
        }
    except (ValueError, RuntimeError, ConnectionError, OSError) as exc:
        stages[3]["status"] = "failed"
        stages[3]["message"] = (
            "O comando solicitado não possui fonte oficial registrada."
            if isinstance(exc, ProtocolDocumentationRequired)
            else str(exc)
        )
        if stages[1]["status"] == "pending":
            stages[1]["status"] = "failed"
            stages[1]["message"] = str(exc)
        for stage in stages[4:]:
            stage["status"] = "not_run"
        return {
            "port_open": False,
            "data_received": False,
            "format_recognized": False,
            "approximate_frequency_hz": 0.0,
            "detected_channels": 0,
            "errors": 1,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "stages": stages,
            "physical_validation": "pending",
            "message": str(exc),
        }
    finally:
        if not was_connected:
            await acquisition_service.disconnect(device_id)


@router.get("/devices/{device_id}/channels", response_model=None)
def list_channels(device_id: int, db: Db, _: CurrentUser) -> list[ChannelConfiguration]:
    return list(
        db.scalars(
            select(ChannelConfiguration)
            .where(ChannelConfiguration.device_id == device_id)
            .order_by(ChannelConfiguration.display_order, ChannelConfiguration.channel)
        )
    )


@router.put("/devices/{device_id}/channels/{channel_number}", response_model=None)
def update_channel(
    device_id: int,
    channel_number: int,
    payload: ChannelInput,
    db: Db,
    user: User = Depends(require_roles("admin", "operator")),
) -> ChannelConfiguration:
    if channel_number != payload.channel:
        raise HTTPException(status_code=422, detail="Canal da URL difere do payload")
    channel = db.scalar(
        select(ChannelConfiguration).where(
            ChannelConfiguration.device_id == device_id,
            ChannelConfiguration.channel == channel_number,
        )
    )
    if not channel:
        raise HTTPException(status_code=404, detail="Canal não encontrado")
    for field, value in payload.model_dump().items():
        setattr(channel, field, value)
    db.add(
        SystemEvent(
            device_id=device_id,
            category="configuration",
            message=f"Canal T{channel_number} alterado por {user.email}",
        )
    )
    db.commit()
    db.refresh(channel)
    return channel


@router.get("/channel-profiles")
def list_channel_profiles(db: Db, _: CurrentUser) -> list[dict]:
    profiles = db.scalars(
        select(ChannelProfile)
        .options(selectinload(ChannelProfile.channels))
        .order_by(ChannelProfile.name)
    ).all()
    return [
        {
            "id": profile.id,
            "name": profile.name,
            "description": profile.description,
            "channels": [value.settings for value in profile.channels],
        }
        for profile in profiles
    ]


@router.post("/channel-profiles", status_code=201)
def create_channel_profile(
    payload: ChannelProfileCreate,
    db: Db,
    user: User = Depends(require_roles("admin", "operator")),
) -> dict:
    if db.scalar(select(ChannelProfile).where(ChannelProfile.name == payload.name)):
        raise HTTPException(status_code=409, detail="Já existe um perfil com este nome")
    profile = ChannelProfile(name=payload.name, description=payload.description, created_by=user.id)
    profile.channels = [
        ChannelProfileValue(channel=channel.channel, settings=channel.model_dump())
        for channel in payload.channels
    ]
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return {"id": profile.id, "name": profile.name}


@router.post("/channel-profiles/{profile_id}/apply/{device_id}")
def apply_channel_profile(
    profile_id: int,
    device_id: int,
    db: Db,
    _: User = Depends(require_roles("admin", "operator")),
) -> dict:
    profile = db.scalar(
        select(ChannelProfile)
        .options(selectinload(ChannelProfile.channels))
        .where(ChannelProfile.id == profile_id)
    )
    if not profile or not db.get(Device, device_id):
        raise HTTPException(status_code=404, detail="Perfil ou equipamento não encontrado")
    current = {
        item.channel: item
        for item in db.scalars(
            select(ChannelConfiguration).where(ChannelConfiguration.device_id == device_id)
        )
    }
    for value in profile.channels:
        validated = ChannelInput.model_validate(value.settings)
        channel = current.get(value.channel)
        if channel:
            for key, item in validated.model_dump().items():
                setattr(channel, key, item)
        else:
            db.add(ChannelConfiguration(device_id=device_id, **validated.model_dump()))
    db.commit()
    return {"profile_id": profile_id, "device_id": device_id, "updated": len(profile.channels)}


@router.get("/sessions")
def list_sessions(
    db: Db,
    _: CurrentUser,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = None,
    status: str | None = None,
    device_id: int | None = None,
) -> dict:
    conditions = []
    if search:
        conditions.append(
            or_(
                MeasurementSession.name.ilike(f"%{search}%"),
                MeasurementSession.description.ilike(f"%{search}%"),
            )
        )
    if status:
        conditions.append(MeasurementSession.status == status)
    if device_id:
        conditions.append(MeasurementSession.device_id == device_id)
    base = select(MeasurementSession).where(*conditions)
    total = db.scalar(select(func.count()).select_from(MeasurementSession).where(*conditions)) or 0
    sessions = list(
        db.scalars(
            base.options(
                selectinload(MeasurementSession.device), selectinload(MeasurementSession.user)
            )
            .order_by(MeasurementSession.started_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    items = []
    for session in sessions:
        aggregates = db.execute(
            select(func.count(Measurement.id), func.avg(Measurement.power_w)).where(
                Measurement.session_id == session.id
            )
        ).one()
        max_temp = db.scalar(
            select(func.max(TemperatureMeasurement.temperature_c))
            .join(Measurement)
            .where(Measurement.session_id == session.id)
        )
        normalized_max_temp = db.scalar(
            select(func.max(TemperatureChannelValue.temperature_c))
            .join(TemperatureSample)
            .where(TemperatureSample.session_id == session.id)
        )
        electrical_aggregates = db.execute(
            select(
                func.count(ElectricalSample.id), func.avg(ElectricalSample.active_power_w)
            ).where(ElectricalSample.session_id == session.id)
        ).one()
        temperature_count = (
            db.scalar(
                select(func.count())
                .select_from(TemperatureSample)
                .where(TemperatureSample.session_id == session.id)
            )
            or 0
        )
        linked_devices = db.execute(
            select(SessionDevice.role, Device.name)
            .join(Device, Device.id == SessionDevice.device_id)
            .where(SessionDevice.session_id == session.id)
        ).all()
        alert_count = (
            db.scalar(
                select(func.count())
                .select_from(AlertEvent)
                .where(AlertEvent.session_id == session.id)
            )
            or 0
        )
        items.append(
            {
                "id": session.id,
                "name": session.name,
                "description": session.description,
                "status": session.status,
                "device_id": session.device_id,
                "device_name": " + ".join(row[1] for row in linked_devices) or session.device.name,
                "devices": [{"role": row[0], "name": row[1]} for row in linked_devices],
                "operator": session.user.name,
                "started_at": utc(session.started_at),
                "ended_at": utc(session.ended_at) if session.ended_at else None,
                "duration_seconds": _duration_seconds(session.started_at, session.ended_at),
                "sample_count": max(aggregates[0], electrical_aggregates[0], temperature_count),
                "electrical_sample_count": electrical_aggregates[0],
                "temperature_sample_count": temperature_count,
                "average_power_w": electrical_aggregates[1] or aggregates[1],
                "maximum_temperature_c": normalized_max_temp
                if normalized_max_temp is not None
                else max_temp,
                "alert_count": alert_count,
                "notes": session.notes,
                "analysis_period": analysis_period(session),
            }
        )
    return _page(items, total, page, page_size)


@router.post("/sessions", status_code=201)
async def start_session(
    payload: SessionCreate, db: Db, user: User = Depends(require_roles("admin", "operator"))
) -> SessionStartResult:
    async with acquisition_service.session_start_lock:
        requested = (payload.electrical_device_id, payload.temperature_device_id, payload.device_id)
        ids = [i for i in requested if i]
        try:
            return await _start_session(payload, db, user)
        finally:
            acquisition_service.clear_pending_start(ids)
            acquisition_service.finish_interval_preparation(ids)


async def _start_session(payload: SessionCreate, db: Db, user: User) -> SessionStartResult:
    from app.services.session_recovery import recovery_service

    recovery_service.require_ready()
    roles: list[tuple[str, int]] = []
    if payload.temperature_device_id:
        roles.append(("temperature", payload.temperature_device_id))
    if payload.electrical_device_id:
        roles.append(("electrical", payload.electrical_device_id))
    if payload.device_id and not roles:
        roles.append(("combined", payload.device_id))
    devices: list[tuple[str, Device]] = []
    preflight_failures: dict[str, dict] = {}
    for role, device_id in roles:
        device = db.get(Device, device_id)
        if not device or not device.active:
            if role == "combined":
                raise HTTPException(
                    status_code=404, detail=f"Equipamento {role} não encontrado ou inativo"
                )
            result_role = "thermal" if role == "temperature" else role
            preflight_failures[result_role] = _source_failure(
                device_id, "Equipamento não encontrado ou inativo."
            )
            continue
        result_role = "thermal" if role == "temperature" else role
        if role != "combined" and (protocol_error := _source_protocol_error(result_role, device)):
            preflight_failures[result_role] = _source_failure(device_id, protocol_error)
            continue
        active = db.scalar(
            select(MeasurementSession)
            .outerjoin(SessionDevice, SessionDevice.session_id == MeasurementSession.id)
            .where(
                or_(
                    MeasurementSession.device_id == device_id, SessionDevice.device_id == device_id
                ),
                MeasurementSession.status.in_(["running", "paused"]),
            )
        )
        if active:
            if role == "combined":
                raise HTTPException(
                    status_code=409, detail=f"Já existe uma sessão ativa para {device.name}"
                )
            preflight_failures[result_role] = _source_failure(
                device_id, f"Já existe uma sessão ativa para {device.name}."
            )
            continue
        devices.append((role, device))
    if not devices:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Nenhuma fonte solicitada está disponível para iniciar a sessão.",
                "sources": preflight_failures,
            },
        )
    source_cadences = {}
    for _, device in devices:
        if device.protocol not in {"wh_xl32_modbus", "gpm8213_serial"}:
            continue
        selected = (payload.thermal_interval_ms if device.protocol == "wh_xl32_modbus"
                    else payload.electrical_interval_ms)
        if selected is None and "sample_interval_ms" in payload.model_fields_set:
            selected = payload.sample_interval_ms
        default_seconds = (device.metadata_json or {}).get("acquisition_interval_s", 1)
        interval = selected or round(default_seconds * 1000)
        source_cadences[str(device.id)] = interval
        acquisition_service.prepare_interval(device.id, interval)
    common_origin = None
    common_ids = [payload.electrical_device_id, payload.temperature_device_id]
    if all(common_ids):
        if preflight_failures or len(set(common_ids)) != 2:
            raise HTTPException(
                status_code=422,
                detail="As duas fontes devem estar disponíveis para o ensaio combinado.",
            )
        try:
            common_origin = await acquisition_service.prepare_common_start(
                common_ids,
                payload.sync_tolerance_ms,
            )
        except (ValueError, ConnectionError, TimeoutError, SerialTransportError) as exc:
            raise HTTPException(
                status_code=409,
                detail="Não foi possível sincronizar leituras frescas das duas fontes. " + str(exc),
            ) from exc
    primary_device = devices[0][1]
    values = payload.model_dump(
        exclude={"device_id", "temperature_device_id", "electrical_device_id", "metadata",
                 "thermal_interval_ms", "electrical_interval_ms"}
    )
    if source_cadences and len(set(source_cadences.values())) == 1:
        values["sample_interval_ms"] = next(iter(source_cadences.values()))
    session = MeasurementSession(
        **values,
        metadata_json=payload.metadata.model_dump(exclude_none=True),
        device_id=primary_device.id,
        user_id=user.id,
        status="running",
    )
    session.metadata_json = {
        **session.metadata_json,
        "source_cadence_ms": source_cadences,
    }
    if common_origin is not None:
        session.started_at = common_origin
        session.metadata_json = {
            **session.metadata_json,
            "clock_source": "received_utc",
            "source_cadence_ms": {
                str(device_id): round(
                    getattr(
                        acquisition_service.runtimes[device_id].adapter,
                        "expected_interval_seconds",
                        1,
                    )
                    * 1000
                )
                for device_id in common_ids
            } | source_cadences,
        }
    db.add(session)
    db.flush()
    for role, device in devices:
        db.add(SessionDevice(session_id=session.id, device_id=device.id, role=role))
    recovery_service.register(db, session.id)
    snapshot_device_id = next(
        (device.id for role, device in devices if role in {"temperature", "combined"}), None
    )
    if snapshot_device_id:
        channels = db.scalars(
            select(ChannelConfiguration).where(ChannelConfiguration.device_id == snapshot_device_id)
        )
        for channel in channels:
            db.add(
                SessionChannelConfiguration(
                    session_id=session.id,
                    source_configuration_id=channel.id,
                    channel=channel.channel,
                    name=channel.name,
                    enabled=channel.enabled,
                    sensor_type=channel.sensor_type,
                    unit=channel.unit,
                    correction_offset=channel.correction_offset,
                    warning_limit=channel.warning_limit,
                    critical_limit=channel.critical_limit,
                    color=channel.color,
                    description=channel.description,
                    physical_location=channel.physical_location,
                    display_order=channel.display_order or channel.channel,
                )
            )
    db.add(
        SystemEvent(
            session_id=session.id,
            device_id=primary_device.id,
            category="session_start",
            message="Sessão iniciada",
        )
    )
    db.commit()
    db.refresh(session)
    if common_origin is not None:
        connection = await acquisition_service.activate_common_start(
            session.id, common_ids, common_origin
        )
    elif payload.device_id and not (payload.temperature_device_id or payload.electrical_device_id):
        device_id = payload.device_id
        try:
            await acquisition_service.attach_session(device_id, session.id)
            runtime_status = await acquisition_service.status(device_id)
            source_result = {
                "device_id": device_id,
                "requested": True,
                "success": bool(runtime_status.get("connected")),
                "status": "connected" if runtime_status.get("connected") else "error",
                "error": None
                if runtime_status.get("connected")
                else "A fonte nao permaneceu conectada.",
                "runtime_status": runtime_status,
            }
        except Exception as exc:
            source_result = {
                "device_id": device_id,
                "requested": True,
                "success": False,
                "status": "error",
                "error": str(exc),
                "runtime_status": None,
            }
        connection = {
            "electrical": dict(source_result),
            "thermal": dict(source_result),
            "overall": "both" if source_result["success"] else "none",
        }
    else:
        connection = await acquisition_service.attach_session_sources(
            session_id=session.id,
            electrical_device_id=next(
                (device.id for role, device in devices if role == "electrical"), None
            ),
            thermal_device_id=next(
                (device.id for role, device in devices if role == "temperature"), None
            ),
        )
        connection.update(preflight_failures)
        _update_connection_overall(connection)

    successful_device_ids = [
        source["device_id"]
        for role in ("electrical", "thermal")
        if (source := connection[role])["success"]
    ]
    if connection["overall"] != "both" and not payload.device_id:
        failed_roles = []
        if connection["electrical"]["requested"] and not connection["electrical"]["success"]:
            failed_roles.append("electrical")
        if connection["thermal"]["requested"] and not connection["thermal"]["success"]:
            failed_roles.append("temperature")
        if failed_roles:
            removable_failed_roles = []
            for role in failed_roles:
                result_role = "thermal" if role == "temperature" else role
                failed_device_id = connection[result_role]["device_id"]
                runtime = acquisition_service.runtimes.get(failed_device_id)
                if runtime is None or runtime.session_id != session.id:
                    removable_failed_roles.append(role)
            db.execute(
                delete(SessionDevice).where(
                    SessionDevice.session_id == session.id,
                    SessionDevice.role.in_(removable_failed_roles),
                )
            )
            if "temperature" in removable_failed_roles:
                db.execute(
                    delete(SessionChannelConfiguration).where(
                        SessionChannelConfiguration.session_id == session.id
                    )
                )
    if successful_device_ids:
        session.device_id = successful_device_ids[0]
        requested_failures = any(
            source["requested"] and not source["success"]
            for source in (connection["electrical"], connection["thermal"])
        )
        if requested_failures:
            db.add(
                SystemEvent(
                    session_id=session.id,
                    device_id=session.device_id,
                    level="warning",
                    category="session_partial",
                    message="Sessao iniciada com uma unica fonte disponivel",
                    details={"connection": connection},
                )
            )
    else:
        session.status = "failed"
        session.ended_at = datetime.now(UTC)
        db.add(
            SystemEvent(
                session_id=session.id,
                device_id=session.device_id,
                level="error",
                category="session_failed",
                message="Nenhuma fonte pode ser anexada a sessao",
                details={"connection": connection},
            )
        )
    db.commit()
    db.refresh(session)
    return SessionStartResult.model_validate(
        {
            "id": session.id,
            "device_id": session.device_id,
            "status": session.status,
            "started_at": utc(session.started_at),
            "devices": [
                {"role": role, "device": _device_dict(device)}
                for role, device in devices
                if role == "combined"
                or connection["thermal" if role == "temperature" else role]["success"]
            ],
            "connection": connection,
        }
    )


@router.get("/sessions/{session_id}")
def get_session(session_id: int, db: Db, _: CurrentUser) -> dict:
    session = db.scalar(
        select(MeasurementSession)
        .options(selectinload(MeasurementSession.device), selectinload(MeasurementSession.user))
        .where(MeasurementSession.id == session_id)
    )
    if not session:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")
    device_links = db.scalars(
        select(SessionDevice)
        .options(selectinload(SessionDevice.device))
        .where(SessionDevice.session_id == session_id)
    ).all()
    return {
        "id": session.id,
        "name": session.name,
        "description": session.description,
        "notes": session.notes,
        "analysis_period": analysis_period(session),
        "metadata": session.metadata_json or {},
        "status": session.status,
        "started_at": utc(session.started_at),
        "ended_at": utc(session.ended_at) if session.ended_at else None,
        "sample_interval_ms": session.sample_interval_ms,
        "sync_grid_ms": session.sync_grid_ms,
        "sync_tolerance_ms": session.sync_tolerance_ms,
        "acquisition_mode": session.acquisition_mode,
        "device": _device_dict(session.device),
        "devices": [
            {"role": link.role, "device": _device_dict(link.device)} for link in device_links
        ]
        or [{"role": "combined", "device": _device_dict(session.device)}],
        "operator": {"id": session.user.id, "name": session.user.name, "email": session.user.email},
        "channels": [
            {
                "channel": row.channel,
                "name": row.name,
                "enabled": row.enabled,
                "sensor_type": row.sensor_type,
                "color": row.color,
            }
            for row in db.scalars(
                select(SessionChannelConfiguration)
                .where(SessionChannelConfiguration.session_id == session_id)
                .order_by(
                    SessionChannelConfiguration.display_order, SessionChannelConfiguration.channel
                )
            )
        ],
        "statistics": session_statistics(db, session_id),
    }


@router.patch("/sessions/{session_id}")
def update_session(
    session_id: int,
    payload: SessionUpdate,
    db: Db,
    _: User = Depends(require_roles("admin", "operator")),
) -> dict:
    session = db.get(MeasurementSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")
    for field in ("name", "description", "notes"):
        value = getattr(payload, field)
        if value is not None:
            setattr(session, field, value)
    if payload.metadata is not None:
        clock_metadata = {
            key: value
            for key, value in (session.metadata_json or {}).items()
            if key in {"clock_source", "source_cadence_ms", "source_persistence"}
        }
        session.metadata_json = {**payload.metadata.model_dump(exclude_none=True), **clock_metadata}
    if payload.channel_names is not None:
        snapshots = {
            row.channel: row
            for row in db.scalars(
                select(SessionChannelConfiguration).where(
                    SessionChannelConfiguration.session_id == session_id
                )
            )
        }
        for channel, name in payload.channel_names.items():
            if channel in snapshots:
                snapshots[channel].name = name or f"T{channel}"
    db.commit()
    return {
        "id": session.id,
        "name": session.name,
        "description": session.description,
        "notes": session.notes,
        "analysis_period": analysis_period(session),
        "metadata": session.metadata_json or {},
        "channel_names": payload.channel_names or {},
    }


async def _transition(session_id: int, target: str, db: Session) -> MeasurementSession:
    from app.services.session_recovery import recovery_service

    recovery_service.validate_transition(db, session_id)
    session = db.get(MeasurementSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")
    allowed = {
        "paused": {"running"},
        "running": {"paused"},
        "finished": {"running", "paused"},
        "cancelled": {"running", "paused"},
    }
    if session.status not in allowed[target]:
        raise HTTPException(
            status_code=409, detail=f"Transição {session.status} → {target} não permitida"
        )
    previous_status = session.status
    device_ids = _session_device_ids(db, session)
    source_errors: list[dict] = []
    successful_device_ids: list[int] = []
    if target == "paused":
        for device_id in device_ids:
            try:
                await acquisition_service.pause_session(device_id)
                successful_device_ids.append(device_id)
            except Exception as exc:
                source_errors.append(
                    {"device_id": device_id, "operation": target, "error": str(exc)}
                )
        if source_errors:
            for device_id in successful_device_ids:
                try:
                    await acquisition_service.resume_session(device_id, session.id)
                except Exception as exc:
                    source_errors.append(
                        {
                            "device_id": device_id,
                            "operation": "pause_rollback",
                            "error": str(exc),
                        }
                    )
            session.status = previous_status
        else:
            session.status = target
    elif target == "running":
        for device_id in device_ids:
            try:
                await acquisition_service.resume_session(device_id, session.id)
                successful_device_ids.append(device_id)
            except Exception as exc:
                source_errors.append(
                    {"device_id": device_id, "operation": target, "error": str(exc)}
                )
        session.status = target if successful_device_ids else previous_status
    else:
        stopped_at = datetime.now(UTC)
        sources = {
            i: r for i in device_ids
            if (r := acquisition_service.runtimes.get(i)) and r.session_id == session.id
        }
        for runtime in sources.values():
            runtime.paused = True
        for device_id in device_ids:
            try:
                await acquisition_service.detach_session(device_id)
                successful_device_ids.append(device_id)
            except Exception as exc:
                source_errors.append(
                    {"device_id": device_id, "operation": target, "error": str(exc)}
                )
        if source_errors:
            for device_id in successful_device_ids:
                try:
                    await acquisition_service.attach_session(device_id, session.id)
                except Exception as exc:
                    source_errors.append(
                        {
                            "device_id": device_id,
                            "operation": f"{target}_rollback",
                            "error": str(exc),
                        }
                    )
            session.status = previous_status
            session.ended_at = None
            for runtime in sources.values():
                runtime.paused = previous_status == "paused"
        else:
            session.status = target
            session.ended_at = stopped_at
            session.metadata_json = {
                **(session.metadata_json or {}),
                "source_persistence": {
                    str(i): {
                        "accepted": r.accepted_count,
                        "persisted": r.persisted_count,
                        "queue_peak_since_attach": r.queue_peak,
                        "queue_limit_hits_since_attach": r.queue_limit_hits,
                        "last_commit_ms": r.persist_ms,
                        "last_writer_wait_ms": r.writer_wait_ms,
                    } for i, r in sources.items()
                },
            }
    for source_error in source_errors:
        db.add(
            SystemEvent(
                session_id=session.id,
                device_id=source_error["device_id"],
                level="error",
                category="session_source_error",
                message=f"Falha isolada da fonte durante {target}",
                details=source_error,
            )
        )
    db.add(
        SystemEvent(
            session_id=session.id,
            device_id=session.device_id,
            category=f"session_{target}"
            if session.status == target
            else f"session_{target}_failed",
            message=f"Sessão alterada para {session.status}",
        )
    )
    db.commit()
    if session.status != target:
        raise HTTPException(
            status_code=422,
            detail={
                "message": f"A transição para {target} não foi concluída.",
                "source_errors": source_errors,
            },
        )
    return session


@router.post("/sessions/{session_id}/pause")
async def pause_session(
    session_id: int, db: Db, _: User = Depends(require_roles("admin", "operator"))
) -> dict:
    session = await _transition(session_id, "paused", db)
    return {"id": session.id, "status": session.status}


@router.post("/sessions/{session_id}/resume")
async def resume_session(
    session_id: int, db: Db, _: User = Depends(require_roles("admin", "operator"))
) -> dict:
    session = await _transition(session_id, "running", db)
    return {"id": session.id, "status": session.status}


@router.post("/sessions/{session_id}/finish")
async def finish_session(
    session_id: int, db: Db, _: User = Depends(require_roles("admin", "operator"))
) -> dict:
    session = await _transition(session_id, "finished", db)
    return {
        "id": session.id,
        "status": session.status,
        "ended_at": utc(session.ended_at) if session.ended_at else None,
    }


@router.post("/sessions/{session_id}/cancel")
async def cancel_session(
    session_id: int, db: Db, _: User = Depends(require_roles("admin", "operator"))
) -> dict:
    session = await _transition(session_id, "cancelled", db)
    return {"id": session.id, "status": session.status}


@router.post("/sessions/{session_id}/duplicate", status_code=201)
def duplicate_session(
    session_id: int, db: Db, user: User = Depends(require_roles("admin", "operator"))
) -> dict:
    source = db.get(MeasurementSession, session_id)
    if not source:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")
    session = MeasurementSession(
        device_id=source.device_id,
        user_id=user.id,
        name=f"Cópia de {source.name}",
        description=source.description,
        notes=source.notes,
        sample_interval_ms=source.sample_interval_ms,
        acquisition_mode=source.acquisition_mode,
        sync_grid_ms=source.sync_grid_ms,
        sync_tolerance_ms=source.sync_tolerance_ms,
        status="draft",
    )
    db.add(session)
    db.flush()
    links = db.scalars(select(SessionDevice).where(SessionDevice.session_id == source.id)).all()
    for link in links:
        db.add(SessionDevice(session_id=session.id, device_id=link.device_id, role=link.role))
    snapshots = db.scalars(
        select(SessionChannelConfiguration).where(
            SessionChannelConfiguration.session_id == source.id
        )
    ).all()
    for snapshot in snapshots:
        values = _orm_dict(snapshot)
        values.pop("id")
        values["session_id"] = session.id
        db.add(SessionChannelConfiguration(**values))
    db.commit()
    db.refresh(session)
    return {"id": session.id, "status": session.status, "name": session.name}


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: int, db: Db, _: User = Depends(require_roles("admin"))) -> Response:
    session = db.get(MeasurementSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")
    if session.status in {"running", "paused"}:
        raise HTTPException(status_code=409, detail="Finalize a sessão antes de excluir")
    measurement_ids = select(Measurement.id).where(Measurement.session_id == session_id)
    temperature_sample_ids = select(TemperatureSample.id).where(
        TemperatureSample.session_id == session_id
    )
    db.execute(
        delete(TemperatureMeasurement).where(
            TemperatureMeasurement.measurement_id.in_(measurement_ids)
        )
    )
    db.execute(
        delete(TemperatureChannelValue).where(
            TemperatureChannelValue.sample_id.in_(temperature_sample_ids)
        )
    )
    for model in (
        SessionAnnotation,
        SessionShare,
        Measurement,
        TemperatureSample,
        ElectricalSample,
        AlertEvent,
        SessionChannelConfiguration,
        SessionDevice,
    ):
        db.execute(delete(model).where(model.session_id == session_id))
    db.execute(
        update(SystemEvent).where(SystemEvent.session_id == session_id).values(session_id=None)
    )
    db.execute(update(Report).where(Report.session_id == session_id).values(session_id=None))
    db.delete(session)
    db.commit()
    return Response(status_code=204)


@router.get("/measurements")
def list_measurements(
    db: Db,
    _: CurrentUser,
    session_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=250),
    power_min: float | None = None,
    power_max: float | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict:
    conditions = [Measurement.session_id == session_id]
    if power_min is not None:
        conditions.append(Measurement.power_w >= power_min)
    if power_max is not None:
        conditions.append(Measurement.power_w <= power_max)
    if start:
        conditions.append(Measurement.timestamp >= start)
    if end:
        conditions.append(Measurement.timestamp <= end)
    total = db.scalar(select(func.count()).select_from(Measurement).where(*conditions)) or 0
    rows = list(
        db.scalars(
            select(Measurement)
            .options(selectinload(Measurement.temperatures))
            .where(*conditions)
            .order_by(Measurement.timestamp.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    alert_times = set(
        db.scalars(select(AlertEvent.timestamp).where(AlertEvent.session_id == session_id))
    )
    items = []
    for row in rows:
        temperatures = {str(item.channel): item.temperature_c for item in row.temperatures}
        items.append(
            {
                "id": row.id,
                "timestamp": row.timestamp,
                "raw_power": row.raw_power,
                "raw_power_unit": row.raw_power_unit,
                "power_w": row.power_w,
                "quality": row.quality,
                "temperatures": temperatures,
                "has_alert": row.timestamp in alert_times,
            }
        )
    return _page(items, total, page, page_size)


@router.get("/measurements/series")
def measurement_series(
    db: Db,
    _: CurrentUser,
    session_id: int,
    max_points: int = Query(600, ge=10, le=5000),
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict:
    conditions = [Measurement.session_id == session_id]
    if start:
        conditions.append(Measurement.timestamp >= start)
    if end:
        conditions.append(Measurement.timestamp <= end)
    bounds = db.execute(
        select(
            func.min(Measurement.timestamp), func.max(Measurement.timestamp), func.count()
        ).where(*conditions)
    ).one()
    if not bounds[0] or not bounds[1]:
        return {"points": [], "source_count": 0, "downsampled": False}
    duration = max((bounds[1] - bounds[0]).total_seconds(), 0.001)
    bucket_seconds = max(duration / max_points, 0.001)
    if engine.dialect.name == "sqlite":
        epoch = cast(func.strftime("%s", Measurement.timestamp), Float)
    else:
        epoch = func.extract("epoch", Measurement.timestamp)
    bucket = cast(epoch / bucket_seconds, Integer)
    rows = db.execute(
        select(
            func.min(Measurement.timestamp),
            func.avg(Measurement.power_w),
            func.min(Measurement.power_w),
            func.max(Measurement.power_w),
            bucket.label("bucket"),
        )
        .where(*conditions)
        .group_by(bucket)
        .order_by(bucket)
    ).all()
    return {
        "points": [
            {"timestamp": row[0], "power_w": row[1], "power_min_w": row[2], "power_max_w": row[3]}
            for row in rows
        ],
        "source_count": bounds[2],
        "downsampled": bounds[2] > len(rows),
        "bucket_seconds": bucket_seconds,
    }


@router.get("/sessions/{session_id}/synchronized-series")
def get_synchronized_series(
    session_id: int,
    db: Db,
    _: CurrentUser,
    grid_ms: int = Query(1000, ge=100, le=60_000),
    tolerance_ms: int = Query(1500, ge=0, le=3000),
    channels: list[int] | None = Query(None),
    max_points: int = Query(5000, ge=10, le=20_000),
) -> dict:
    if not db.get(MeasurementSession, session_id):
        raise HTTPException(status_code=404, detail="Sessão não encontrada")
    channel_filter = set(channels) if channels else None
    if channel_filter and any(channel < 1 or channel > 32 for channel in channel_filter):
        raise HTTPException(status_code=422, detail="Canais devem estar entre 1 e 32")
    try:
        return synchronized_series(
            db, session_id, grid_ms, tolerance_ms, channel_filter, max_points
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/imports/gpm8213/preview")
async def preview_gpm8213(_: CurrentUser, file: UploadFile = File(...)) -> dict:
    payload = await _safe_upload(file, ".txt")
    try:
        return Gpm8213TxtImporter().parse(payload).preview()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/imports/at4532/preview")
async def preview_at4532(_: CurrentUser, file: UploadFile = File(...)) -> dict:
    payload = await _safe_upload(file, ".xlsx")
    try:
        return At4532XlsxImporter().parse(payload).preview()
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/imports/session", status_code=201)
async def confirm_import_session(
    db: Db,
    user: User = Depends(require_roles("admin", "operator")),
    name: str = Form(..., min_length=2, max_length=160),
    description: str | None = Form(None),
    temperature_device_id: int | None = Form(None),
    electrical_device_id: int | None = Form(None),
    grid_ms: int = Form(1000, ge=100, le=60_000),
    tolerance_ms: int = Form(1500, ge=0, le=3000),
    at4532_file: UploadFile | None = File(None),
    gpm8213_file: UploadFile | None = File(None),
) -> dict:
    if not at4532_file and not gpm8213_file:
        raise HTTPException(status_code=422, detail="Envie ao menos um arquivo")
    temperatures = []
    electrical = []
    summaries = {}
    try:
        if at4532_file:
            parsed = At4532XlsxImporter().parse(await _safe_upload(at4532_file, ".xlsx"))
            temperatures = parsed.readings
            summaries["temperature"] = parsed.preview(0)
        if gpm8213_file:
            parsed = Gpm8213TxtImporter().parse(await _safe_upload(gpm8213_file, ".txt"))
            electrical = parsed.readings
            summaries["electrical"] = parsed.preview(0)
        session = create_import_session(
            db=db,
            user=user,
            name=name,
            description=description,
            temperature_readings=temperatures,
            electrical_readings=electrical,
            temperature_device_id=temperature_device_id,
            electrical_device_id=electrical_device_id,
            grid_ms=grid_ms,
            tolerance_ms=tolerance_ms,
        )
    except (ValueError, OSError) as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"session_id": session.id, "status": session.status, "summaries": summaries}


@router.get("/statistics/sessions/{session_id}")
def get_session_statistics(session_id: int, db: Db, _: CurrentUser) -> dict:
    try:
        return session_statistics(db, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/statistics/executive")
def get_executive_statistics(db: Db, _: CurrentUser) -> dict:
    return executive_statistics(db)


@router.get("/statistics/compare")
def compare_sessions(
    session_ids: list[int] = Query(),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> dict:
    if len(session_ids) < 2 or len(session_ids) > 8:
        raise HTTPException(status_code=422, detail="Selecione entre duas e oito sessões")
    return {"sessions": [session_statistics(db, session_id) for session_id in session_ids]}


@router.get("/alert-rules", response_model=None)
def list_alert_rules(db: Db, _: CurrentUser, device_id: int | None = None) -> list[AlertRule]:
    statement = select(AlertRule)
    if device_id:
        statement = statement.where(AlertRule.device_id == device_id)
    return list(db.scalars(statement.order_by(AlertRule.id)))


@router.post("/alert-rules", status_code=201, response_model=None)
def create_alert_rule(
    payload: AlertRuleInput, db: Db, _: User = Depends(require_roles("admin"))
) -> AlertRule:
    rule = AlertRule(**payload.model_dump())
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return rule


@router.get("/alerts")
def list_alerts(
    db: Db,
    _: CurrentUser,
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    acknowledged: bool | None = None,
    severity: str | None = None,
) -> dict:
    conditions = []
    if acknowledged is not None:
        conditions.append(AlertEvent.acknowledged == acknowledged)
    if severity:
        conditions.append(AlertEvent.severity == severity)
    total = db.scalar(select(func.count()).select_from(AlertEvent).where(*conditions)) or 0
    rows = list(
        db.scalars(
            select(AlertEvent)
            .where(*conditions)
            .order_by(AlertEvent.timestamp.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return _page([_orm_dict(row) for row in rows], total, page, page_size)


@router.post("/alerts/{alert_id}/acknowledge", response_model=None)
def acknowledge_alert(
    alert_id: int, db: Db, user: User = Depends(require_roles("admin", "operator"))
) -> AlertEvent:
    alert = db.get(AlertEvent, alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail="Alerta não encontrado")
    alert.acknowledged = True
    alert.acknowledged_by = user.id
    alert.acknowledged_at = datetime.now(UTC)
    db.commit()
    db.refresh(alert)
    return alert


@router.get("/events")
def list_events(
    db: Db,
    _: CurrentUser,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    level: str | None = None,
    category: str | None = None,
    search: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    session_id: int | None = None,
    device_id: int | None = None,
    error_code: str | None = None,
) -> dict:
    conditions = []
    if start:
        conditions.append(SystemEvent.timestamp >= start)
    if end:
        conditions.append(SystemEvent.timestamp <= end)
    if session_id:
        conditions.append(SystemEvent.session_id == session_id)
    if device_id:
        conditions.append(SystemEvent.device_id == device_id)
    if error_code:
        conditions.append(SystemEvent.details["correlation_id"].as_string() == error_code)
    if level:
        conditions.append(SystemEvent.level == level)
    if category:
        aliases = {
            "AUTH": ["login"], "APPLICATION": ["configuration"],
            "SERIAL": ["connection", "connection_error", "disconnection", "disconnection_error"],
            "ACQUISITION": ["read_error"],
        }
        condition = SystemEvent.category.in_([category, *aliases.get(category, [])])
        if category == "SESSION":
            condition = or_(condition, SystemEvent.category.startswith("session_"))
        conditions.append(condition)
    if search:
        conditions.append(SystemEvent.message.ilike(f"%{search}%"))
    total = db.scalar(select(func.count()).select_from(SystemEvent).where(*conditions)) or 0
    rows = list(
        db.scalars(
            select(SystemEvent)
            .where(*conditions)
            .order_by(SystemEvent.timestamp.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return _page([sanitize(_orm_dict(row)) for row in rows], total, page, page_size)


@router.get("/reports", response_model=None)
def list_reports(db: Db, _: CurrentUser) -> list[Report]:
    return list(db.scalars(select(Report).order_by(Report.generated_at.desc()).limit(100)))


def _period_report_record(
    db: Session, payload: PeriodReportRequest, user: User, report_type: str
) -> Report:
    if payload.destination == "local" and user.role not in {"admin", "operator"}:
        raise HTTPException(403, "Seu perfil pode baixar relatórios pelo navegador.")
    report = Report(
        session_id=None,
        scope_type="period",
        period_start=payload.start,
        period_end=payload.end,
        timezone=payload.timezone,
        type=report_type,
        title=payload.title,
        filters_json=payload.model_dump(mode="json"),
        generated_by=user.id,
        status="generating",
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def _report_response(content, payload, extension, media_type, default_title=None):
    sid = (payload.session_ids or [None])[0]
    name = report_files.filename(
        payload.output_name if payload.output_name is not None else default_title or payload.title,
        extension,
        sid,
    )
    if payload.destination == "local":
        try:
            path = report_files.save(content, name)
        except OSError as exc:
            if exc.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
                raise HTTPException(507, "Espaço insuficiente para salvar o relatório.") from exc
            if exc.errno == errno.ENAMETOOLONG or getattr(exc, "winerror", None) == 206:
                raise HTTPException(
                    422, "Caminho muito longo. Reduza o nome ou a pasta de relatórios."
                ) from exc
            raise HTTPException(
                503, "Falha ao salvar. Confira permissões, espaço e conexão do volume."
            ) from exc
        return JSONResponse({"filename": path.name, "path": str(path)})
    fallback = safe_report_filename(name[: -len(extension) - 1], extension)
    disposition = f"""attachment; filename="{fallback}"; filename*=UTF-8''{quote(name, safe="")}"""
    return StreamingResponse(
        io.BytesIO(content), media_type=media_type, headers={"Content-Disposition": disposition}
    )


@router.get("/reports/period/export-name")
def preview_export_name(
    user: CurrentUser,
    name: str = Query(max_length=240),
    extension: Literal["pdf", "xlsx", "csv", "png", "jpeg", "html"] = "pdf",
    session_id: int = Query(gt=0),
) -> dict:
    return {
        "filename": report_files.filename(name, extension, session_id),
        "folder": str(report_files.report_folder()) if user.role in {"admin", "operator"} else None,
    }


def _finish_period_report(
    db: Session, report: Report, payload: PeriodReportRequest, builder: Callable[[], bytes]
) -> Response:
    try:
        extension = report.type.removeprefix("summary_")
        media_type = {
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "csv": "text/csv; charset=utf-8",
            "pdf": "application/pdf",
            "png": "image/png",
            "jpeg": "image/jpeg",
            "html": "text/html",
        }[extension]
        default_title = (
            f"{payload.title}-resumo-executivo"
            if report.type.startswith("summary_")
            else payload.title
        )
        response = _report_response(builder(), payload, extension, media_type, default_title)
        report.status = "completed"
        report.error_message = None
        db.commit()
        return response
    except Exception as exc:
        context = request_context.get() or {}
        context["exception_type"] = type(exc).__name__
        db.rollback()
        try:
            report.status = "failed"
            report.error_message = f"{context.get('correlation_id', '')}: {type(exc).__name__}"
            db.commit()
        except Exception:
            db.rollback()
            # The request logger still captures the original failure and its identifier.
        raise


@router.post("/reports/period/preview")
def preview_period_report(payload: PeriodReportRequest, db: Db, _: CurrentUser) -> dict:
    try:
        return PeriodReportDataService(db).preview(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/reports/period/html")
def download_offline_report(payload: OfflineReportRequest, db: Db, user: CurrentUser) -> Response:
    report = _period_report_record(db, payload, user, "html")
    try:
        return _finish_period_report(
            db,
            report,
            payload,
            lambda: render_offline_report(PeriodReportDataService(db).collect(payload), payload),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/reports/period/pdf")
def download_period_pdf(payload: PeriodReportRequest, db: Db, user: CurrentUser) -> Response:
    report = _period_report_record(db, payload, user, "pdf")
    try:
        return _finish_period_report(
            db,
            report,
            payload,
            lambda: render_period_pdf(PeriodReportDataService(db).collect(payload), payload),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _period_chart_response(
    payload: PeriodReportRequest,
    db: Session,
    user: User,
    image_type: Literal["png", "jpeg"],
) -> Response:
    report = _period_report_record(db, payload, user, image_type)
    try:
        return _finish_period_report(
            db,
            report,
            payload,
            lambda: render_period_chart(
                PeriodReportDataService(db).collect(payload), payload, image_type
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/reports/period/chart.png")
def download_period_chart_png(payload: PeriodReportRequest, db: Db, user: CurrentUser) -> Response:
    return _period_chart_response(payload, db, user, "png")


@router.post("/reports/period/chart.jpeg")
def download_period_chart_jpeg(payload: PeriodReportRequest, db: Db, user: CurrentUser) -> Response:
    return _period_chart_response(payload, db, user, "jpeg")


@router.post("/reports/period/xlsx")
def download_period_xlsx(payload: PeriodReportRequest, db: Db, user: CurrentUser) -> Response:
    report = _period_report_record(db, payload, user, "xlsx")
    try:
        return _finish_period_report(
            db,
            report,
            payload,
            lambda: render_period_xlsx(PeriodReportDataService(db).collect(payload), payload),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/reports/period/csv")
def download_period_csv(
    payload: PeriodReportRequest,
    db: Db,
    user: CurrentUser,
    dataset: Literal["electrical", "thermal", "synchronized"] = "synchronized",
) -> Response:
    report = _period_report_record(db, payload, user, "csv")
    try:
        return _finish_period_report(
            db,
            report,
            payload,
            lambda: render_period_csv(
                PeriodReportDataService(db).collect(payload), payload, dataset
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _executive_summary_response(
    payload: PeriodReportRequest,
    db: Session,
    user: User,
    output_type: Literal["png", "jpeg", "pdf"],
) -> Response:
    report = _period_report_record(db, payload, user, f"summary_{output_type}")
    try:
        return _finish_period_report(
            db,
            report,
            payload,
            lambda: render_executive_summary(
                PeriodReportDataService(db).collect(payload), payload, output_type
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/reports/period/executive.png")
def download_executive_png(payload: PeriodReportRequest, db: Db, user: CurrentUser) -> Response:
    return _executive_summary_response(payload, db, user, "png")


@router.post("/reports/period/executive.jpeg")
def download_executive_jpeg(payload: PeriodReportRequest, db: Db, user: CurrentUser) -> Response:
    return _executive_summary_response(payload, db, user, "jpeg")


@router.post("/reports/period/executive.pdf")
def download_executive_pdf(
    payload: PeriodReportRequest, db: Db, user: CurrentUser
) -> Response:
    return _executive_summary_response(payload, db, user, "pdf")


@router.get("/reports/sessions/{session_id}.{report_type}")
def download_report(
    session_id: int,
    report_type: Literal["csv", "xlsx", "pdf", "png", "jpg", "jpeg"],
    db: Db,
    user: CurrentUser,
    orientation: Literal["portrait", "landscape"] = "landscape",
) -> StreamingResponse:
    session = db.get(MeasurementSession, session_id)
    if not session:
        raise HTTPException(404, "Sessão não encontrada")
    if session.analysis_start:
        payload = PeriodReportRequest(
            start=utc(session.analysis_start), end=utc(session.analysis_end),
            session_ids=[session.id], title=session.name, orientation=orientation,
        )
        if report_type == "pdf":
            return download_period_pdf(payload, db, user)
        if report_type == "xlsx":
            return download_period_xlsx(payload, db, user)
        if report_type == "csv":
            return download_period_csv(payload, db, user)
        return _period_chart_response(payload, db, user, "png" if report_type == "png" else "jpeg")
    builders = {"csv": create_csv, "xlsx": create_xlsx}
    if report_type == "pdf":
        content = create_pdf(db, session_id, user.id, orientation)
    elif report_type in {"png", "jpg", "jpeg"}:
        content = create_chart_image(db, session_id, user.id, report_type)
    else:
        content = builders[report_type](db, session_id, user.id)
    media = {
        "csv": "text/csv; charset=utf-8",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pdf": "application/pdf",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
    }[report_type]
    return StreamingResponse(
        io.BytesIO(content),
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="sessao-{session_id}.{report_type}"'
        },
    )


@router.get("/diagnostics")
async def diagnostics(db: Db, _: CurrentUser) -> dict:
    await run_in_threadpool(db.scalar, select(1))
    statuses = await acquisition_service.all_statuses()
    disk = await run_in_threadpool(shutil.disk_usage, ".")
    return {
        "backend_online": True,
        "database_online": True,
        "database_dialect": engine.dialect.name,
        "websocket_clients": len(websocket_hub.clients),
        "devices": statuses,
        "disk_free_bytes": disk.free,
        "system_version": settings.app_version,
        "uptime_seconds": (datetime.now(UTC) - acquisition_service.started_at).total_seconds(),
        "environment": settings.environment,
    }


@router.get("/acquisition/combined-status")
async def combined_acquisition_status(_: CurrentUser) -> dict:
    return await acquisition_service.integration_snapshot()


@router.get("/simulator/scenarios")
def simulator_scenarios(_: CurrentUser) -> list[str]:
    if settings.environment not in {"development", "test"}:
        raise HTTPException(status_code=404, detail="Recurso não disponível nesta build.")
    return list(SCENARIOS)


@router.put("/simulator/{device_id}/config")
async def configure_simulator(
    device_id: int,
    payload: SimulatorConfigInput,
    _: User = Depends(require_roles("admin", "operator")),
) -> dict:
    if settings.environment not in {"development", "test"}:
        raise HTTPException(status_code=404, detail="Recurso não disponível nesta build.")
    try:
        return await acquisition_service.configure_simulator(device_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/simulator/{device_id}/scenarios/{scenario}")
async def apply_simulator_scenario(
    device_id: int, scenario: str, _: User = Depends(require_roles("admin", "operator"))
) -> dict:
    if settings.environment not in {"development", "test"}:
        raise HTTPException(status_code=404, detail="Recurso não disponível nesta build.")
    try:
        return await acquisition_service.apply_scenario(device_id, scenario)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, token: str = Query(...)) -> None:
    try:
        expires_at = await run_in_threadpool(validate_websocket_access, token)
    except HTTPException as exc:
        await websocket.close(code=1011 if exc.status_code == 503 else 4401)
        return
    await websocket_hub.connect(websocket)
    try:
        await websocket.send_json(
            {
                "type": "connection.ready",
                "timestamp": datetime.now(UTC).isoformat(),
                "payload": {"heartbeat_seconds": 20},
            }
        )
        while True:
            queue = websocket_hub.clients.get(websocket)
            if not queue:
                break
            try:
                message = await asyncio.wait_for(
                    queue.get(), timeout=min(20, max(0, expires_at - time.time()))
                )
            except TimeoutError:
                message = {
                    "type": "heartbeat",
                    "timestamp": datetime.now(UTC).isoformat(),
                    "payload": {},
                }
            # Check again after waiting: queued data must not outlive its authorization.
            await run_in_threadpool(validate_websocket_access, token)
            await websocket.send_json(message)
    except HTTPException as exc:
        await websocket.close(code=1011 if exc.status_code == 503 else 4401)
    except WebSocketDisconnect:
        pass
    finally:
        await websocket_hub.disconnect(websocket)
