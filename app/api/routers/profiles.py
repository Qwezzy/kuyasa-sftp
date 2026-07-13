"""H2H profile CRUD router."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.auth import require_auth
from app.api.deps import get_db, get_scheduler
from app.api.schemas import ProfileCreate, ProfileResponse, ProfileUpdate
from app.models.models import H2HProfile, TransferMode
from app.services.profile_service import ProfileValidationError, save_profile
from app.services.scheduler_service import SchedulerService

router = APIRouter(prefix="/api/v1/profiles", tags=["profiles"])


def _to_profile(data: ProfileCreate | ProfileUpdate, profile_id: str | None = None) -> H2HProfile:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return H2HProfile(
        id=profile_id or str(uuid.uuid4()),
        bank_name=data.bank_name,
        hostname=data.hostname,
        port=data.port,
        remote_push_dir=data.remote_push_dir,
        remote_pull_dir=data.remote_pull_dir,
        transfer_mode=TransferMode(data.transfer_mode),
        key_ref=data.key_ref,
        h2h_user_id=data.h2h_user_id,
        compression=data.compression,
        max_retries=data.max_retries,
        retry_backoff_s=data.retry_backoff_s,
        archive_dir=data.archive_dir,
        staging_dir=data.staging_dir,
        cron_expressions=data.cron_expressions,
        alert_email=data.alert_email,
        alert_sms=data.alert_sms,
        is_active=data.is_active,
        created_at=now,
        updated_at=now,
        updated_by=data.updated_by,
    )


@router.get("", response_model=list[ProfileResponse])
def list_profiles(
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> list[H2HProfile]:
    return db.query(H2HProfile).order_by(H2HProfile.bank_name).all()


@router.post("", response_model=ProfileResponse, status_code=status.HTTP_201_CREATED)
def create_profile(
    body: ProfileCreate,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
    scheduler: SchedulerService = Depends(get_scheduler),
) -> H2HProfile:
    profile = _to_profile(body)
    try:
        save_profile(profile, body.updated_by, db)
    except ProfileValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=sorted(exc.invalid_fields),
        ) from exc
    if profile.is_active:
        scheduler.sync_profile(profile, db=db)
    return profile


@router.put("/{profile_id}", response_model=ProfileResponse)
def update_profile(
    profile_id: str,
    body: ProfileUpdate,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
    scheduler: SchedulerService = Depends(get_scheduler),
) -> H2HProfile:
    existing = db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
    if existing is None:
        raise HTTPException(status_code=404, detail="Profile not found")

    profile = _to_profile(body, profile_id=profile_id)
    profile.created_at = existing.created_at
    try:
        save_profile(profile, body.updated_by, db)
    except ProfileValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=sorted(exc.invalid_fields),
        ) from exc

    if profile.is_active:
        scheduler.sync_profile(profile, db=db)
    else:
        scheduler.remove_profile_jobs(profile_id)
    return profile


@router.delete("/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_profile(
    profile_id: str,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
    scheduler: SchedulerService = Depends(get_scheduler),
) -> None:
    profile = db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
    if profile is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    profile.is_active = False
    db.commit()
    scheduler.remove_profile_jobs(profile_id)