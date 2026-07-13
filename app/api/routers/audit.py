"""Audit log query and CSV export router."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.auth import require_auth
from app.api.deps import get_db
from app.api.schemas import AuditEntryResponse, AuditListResponse
from app.services.audit_logger import AuditLogger, AuditQuery

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


@router.get("", response_model=AuditListResponse)
def query_audit(
    profile_id: str | None = None,
    filename: str | None = None,
    outcome: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> AuditListResponse:
    filters = AuditQuery(
        profile_id=profile_id,
        filename=filename,
        outcome=outcome,
        date_range=(start, end) if start and end else None,
    )
    entries = AuditLogger(db).query(filters)
    items = [AuditEntryResponse.model_validate(e) for e in entries]
    return AuditListResponse(items=items, total=len(items))


@router.get("/export")
def export_audit_csv(
    start: datetime = Query(...),
    end: datetime = Query(...),
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> StreamingResponse:
    buf = AuditLogger(db).export_csv(start, end)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=audit_export.csv"},
    )