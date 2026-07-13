"""API routers package."""

from app.api.routers import (
    audit,
    auth_router,
    dashboard,
    freeze,
    keystore,
    onboarding,
    profiles,
    scheduler,
    system,
    transfers,
)

__all__ = [
    "audit",
    "auth_router",
    "dashboard",
    "freeze",
    "keystore",
    "onboarding",
    "profiles",
    "scheduler",
    "system",
    "transfers",
]