"""H2H onboarding export router."""

from __future__ import annotations

import base64

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.auth import require_auth
from app.api.deps import get_db
from app.api.schemas import OnboardingExportResponse
from app.config import KUYASA_KEY_PASSPHRASE
from app.services.onboarding_exporter import (
    MissingOnboardingFieldsError,
    OnboardingExporter,
)

router = APIRouter(prefix="/api/v1/onboarding", tags=["onboarding"])


@router.get("/{profile_id}", response_model=OnboardingExportResponse)
def export_onboarding(
    profile_id: str,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> OnboardingExportResponse:
    exporter = OnboardingExporter(db, KUYASA_KEY_PASSPHRASE)
    try:
        result = exporter.export(profile_id)
    except MissingOnboardingFieldsError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=sorted(exc.missing),
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return OnboardingExportResponse(
        pdf_b64=base64.b64encode(result.pdf_bytes).decode("ascii"),
        xlsx_b64=base64.b64encode(result.xlsx_bytes).decode("ascii"),
    )