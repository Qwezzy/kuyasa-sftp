"""Transfer queue and history router."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.auth import require_auth
from app.api.deps import build_transfer_agent, get_db
from app.api.schemas import TransferCreate, TransferListResponse, TransferResponse
from app.models.models import Direction, TransferRecord, TransferStatus
from app.services.freeze_engine import FreezeWindowActiveError, is_frozen, load_windows

router = APIRouter(prefix="/api/v1/transfers", tags=["transfers"])


@router.get("", response_model=TransferListResponse)
def list_transfers(
    profile_id: str | None = None,
    status_filter: str | None = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> TransferListResponse:
    query = db.query(TransferRecord)
    if profile_id:
        query = query.filter(TransferRecord.profile_id == profile_id)
    if status_filter:
        query = query.filter(TransferRecord.status == TransferStatus(status_filter))

    total = query.count()
    items = (
        query.order_by(TransferRecord.queued_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return TransferListResponse(
        items=[TransferResponse.model_validate(i) for i in items],
        total=total,
        page=page,
        page_size=page_size,
    )


def _run_transfer(profile_id: str, transfer_id: str) -> None:
    from app.db import SessionLocal

    db = SessionLocal()
    try:
        agent = build_transfer_agent(db)
        transfer = (
            db.query(TransferRecord).filter(TransferRecord.id == transfer_id).first()
        )
        if transfer is None:
            return
        if transfer.direction == Direction.PUSH:
            agent.run_push_with_retry(profile_id)
        else:
            agent.run_pull_with_retry(profile_id)
    finally:
        db.close()


@router.post("", response_model=TransferResponse, status_code=status.HTTP_201_CREATED)
def queue_transfer(
    body: TransferCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> TransferRecord:
    frozen, window = is_frozen(datetime.now(timezone.utc), load_windows(db))
    if frozen and window is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "Transfer blocked by active freeze window",
                "window_name": window.name,
                "end_date": window.end_date.isoformat(),
            },
        )

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    record = TransferRecord(
        id=str(uuid.uuid4()),
        profile_id=body.profile_id,
        direction=Direction(body.direction),
        filename=body.filename,
        local_path=body.local_path,
        remote_path=body.remote_path,
        local_size_b=body.local_size_b,
        status=TransferStatus.PENDING,
        attempt_count=0,
        queued_at=now,
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    background_tasks.add_task(_run_transfer, body.profile_id, record.id)
    return record


@router.post("/{transfer_id}/requeue", response_model=TransferResponse)
def requeue_transfer(
    transfer_id: str,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> TransferRecord:
    agent = build_transfer_agent(db)
    try:
        return agent.requeue(transfer_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{transfer_id}/acknowledge", response_model=TransferResponse)
def acknowledge_transfer(
    transfer_id: str,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> TransferRecord:
    record = (
        db.query(TransferRecord).filter(TransferRecord.id == transfer_id).first()
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Transfer not found")
    record.is_acknowledged = True
    db.commit()
    db.refresh(record)
    return record