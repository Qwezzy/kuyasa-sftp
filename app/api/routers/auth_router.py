"""Public auth configuration for the operator dashboard."""

from __future__ import annotations

from fastapi import APIRouter

from app.config import (
    AUTH_MODE,
    AZURE_AD_CLIENT_ID,
    AZURE_AD_ENABLED,
    AZURE_AD_TENANT_ID,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.get("/config")
def auth_config() -> dict[str, str | bool]:
    """Return frontend auth settings (no secrets)."""
    return {
        "auth_mode": AUTH_MODE,
        "entra_enabled": AZURE_AD_ENABLED,
        "tenant_id": AZURE_AD_TENANT_ID,
        "client_id": AZURE_AD_CLIENT_ID,
        "scope": f"api://{AZURE_AD_CLIENT_ID}/access_as_user"
        if AZURE_AD_CLIENT_ID
        else "",
    }