"""Operator dashboard status summary router."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.auth import require_auth
from app.api.deps import get_db
from app.api.schemas import DashboardProfileStatus, DashboardResponse
from app.models.models import H2HProfile, TransferRecord, TransferStatus
from app.services.freeze_engine import is_frozen, load_windows

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])


@router.get("", response_model=DashboardResponse)
def get_dashboard(
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> DashboardResponse:
    now = datetime.now(timezone.utc)
    frozen, active_window = is_frozen(now, load_windows(db))

    profiles = (
        db.query(H2HProfile).filter(H2HProfile.is_active.is_(True)).all()
    )
    statuses: list[DashboardProfileStatus] = []

    for profile in profiles:
        records = (
            db.query(TransferRecord)
            .filter(TransferRecord.profile_id == profile.id)
            .order_by(TransferRecord.queued_at.desc())
            .all()
        )
        latest = records[0] if records else None
        unacked_failure = any(
            r.status == TransferStatus.FAILED and not r.is_acknowledged
            for r in records
        )

        last_outcome = None
        last_at = None
        if latest is not None:
            last_at = latest.completed_at or latest.queued_at
            if latest.status == TransferStatus.SUCCESS:
                last_outcome = "SUCCESS"
            elif latest.status == TransferStatus.SUPPRESSED:
                last_outcome = "SUPPRESSED"
            elif latest.status in (TransferStatus.FAILED, TransferStatus.RETRYING):
                last_outcome = "FAILURE"
            else:
                last_outcome = latest.status.value

        statuses.append(
            DashboardProfileStatus(
                profile_id=profile.id,
                bank_name=profile.bank_name,
                last_transfer_outcome=last_outcome,
                last_transfer_at=last_at,
                highlight_failure=unacked_failure,
                freeze_active=frozen,
                freeze_end_date=active_window.end_date if active_window else None,
                connection_status="not tested",
            )
        )

    return DashboardResponse(
        profiles=statuses,
        freeze_active=frozen,
        freeze_end_date=active_window.end_date if active_window else None,
    )