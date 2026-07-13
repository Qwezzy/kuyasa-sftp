"""System configuration and connection test router."""

from __future__ import annotations

import json
import socket
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.auth import require_auth
from app.api.deps import build_transfer_agent, get_db
from app.api.schemas import (
    ConnectionTestResponse,
    IpConfigResponse,
    SystemConfigResponse,
    SystemConfigUpdate,
)
from app.models.models import SystemConfig
from app.services.audit_logger import AuditLogger

router = APIRouter(prefix="/api/v1/system", tags=["system"])


def _config_value(db: Session, key: str) -> str | None:
    row = db.query(SystemConfig).filter(SystemConfig.key == key).first()
    return row.value if row else None


def _unwrap(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        decoded = json.loads(value)
        return str(decoded) if decoded is not None else None
    except (json.JSONDecodeError, ValueError):
        return value


def _observed_outbound_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return None


@router.get("/ip-config", response_model=IpConfigResponse)
def get_ip_config(
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> IpConfigResponse:
    test_ip = _unwrap(_config_value(db, "egress_ips_test"))
    prod_ip = _unwrap(_config_value(db, "egress_ips_prod"))
    observed = _observed_outbound_ip()

    mismatch = False
    if observed and test_ip and observed != test_ip:
        mismatch = True
    if observed and prod_ip and observed != prod_ip:
        mismatch = True

    if mismatch:
        AuditLogger(db).log_event(None, "IP_MISMATCH_WARNING", detail=observed)

    return IpConfigResponse(
        egress_ips_test=test_ip,
        egress_ips_prod=prod_ip,
        observed_ip=observed,
        ip_mismatch_warning=mismatch,
    )


@router.post(
    "/connection-test/{profile_id}",
    response_model=ConnectionTestResponse,
)
def connection_test(
    profile_id: str,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> ConnectionTestResponse:
    agent = build_transfer_agent(db)
    result = agent.test_connection(profile_id)
    return ConnectionTestResponse(
        success=result.success,
        latency_ms=result.latency_ms,
        fingerprint_matched=result.fingerprint_matched,
        error=result.error,
    )


@router.get("/config", response_model=list[SystemConfigResponse])
def list_system_config(
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> list[SystemConfig]:
    return db.query(SystemConfig).order_by(SystemConfig.key).all()


@router.put("/config/{key}", response_model=SystemConfigResponse)
def update_system_config(
    key: str,
    body: SystemConfigUpdate,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> SystemConfig:
    row = db.query(SystemConfig).filter(SystemConfig.key == key).first()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if row is None:
        row = SystemConfig(key=key, value=body.value, updated_at=now, updated_by=body.updated_by)
        db.add(row)
    else:
        row.value = body.value
        row.updated_at = now
        row.updated_by = body.updated_by
    db.commit()
    db.refresh(row)
    return row