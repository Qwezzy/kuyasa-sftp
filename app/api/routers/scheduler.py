"""Scheduler job management router."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.auth import require_auth
from app.api.deps import get_db, get_scheduler
from app.api.schemas import SchedulerJobResponse
from app.models.models import H2HProfile
from app.services.scheduler_service import SchedulerService

router = APIRouter(prefix="/api/v1/scheduler", tags=["scheduler"])


@router.get("", response_model=list[SchedulerJobResponse])
def list_scheduler_jobs(
    _: str = Depends(require_auth),
    scheduler: SchedulerService = Depends(get_scheduler),
) -> list[SchedulerJobResponse]:
    return [SchedulerJobResponse(**job) for job in scheduler.list_jobs()]


@router.post("/{profile_id}/sync")
def sync_profile_jobs(
    profile_id: str,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
    scheduler: SchedulerService = Depends(get_scheduler),
) -> dict[str, str]:
    profile = db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
    if profile is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    scheduler.sync_profile(profile, db=db)
    return {"profile_id": profile_id, "status": "synced"}