"""Freeze window configuration router."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.auth import require_auth
from app.api.deps import get_db
from app.api.schemas import FreezeWindowResponse, FreezeWindowUpdate
from app.models.models import FreezeWindow
from app.services.audit_logger import AuditLogger

router = APIRouter(prefix="/api/v1/freeze", tags=["freeze"])


@router.get("", response_model=list[FreezeWindowResponse])
def list_freeze_windows(
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> list[FreezeWindow]:
    return (
        db.query(FreezeWindow)
        .order_by(FreezeWindow.start_date)
        .all()
    )


@router.put("/{window_id}", response_model=FreezeWindowResponse)
def update_freeze_window(
    window_id: str,
    body: FreezeWindowUpdate,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> FreezeWindow:
    window = db.query(FreezeWindow).filter(FreezeWindow.id == window_id).first()
    if window is None:
        raise HTTPException(status_code=404, detail="Freeze window not found")

    was_active = window.is_active
    if body.start_date is not None:
        window.start_date = body.start_date
    if body.end_date is not None:
        window.end_date = body.end_date
    if body.is_active is not None:
        window.is_active = body.is_active

    db.commit()
    db.refresh(window)

    audit = AuditLogger(db)
    now_active = window.is_active
    if now_active and not was_active:
        audit.log_event(None, "FREEZE_ENTER", detail=window.name)
    elif was_active and not now_active:
        audit.log_event(None, "FREEZE_EXIT", detail=window.name)

    return window