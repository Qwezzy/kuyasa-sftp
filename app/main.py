"""
app/main.py — FastAPI application entry point.

Starts the APScheduler background service on startup and mounts API routers.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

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
from app.config import IS_VERCEL
from app.services.scheduler_service import SchedulerService
from app.vercel_bootstrap import ensure_vercel_runtime

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(*, start_scheduler: bool | None = None) -> FastAPI:
    """Build the FastAPI application. Set *start_scheduler=False* in tests."""

    if start_scheduler is None:
        start_scheduler = not IS_VERCEL

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        ensure_vercel_runtime()
        scheduler = SchedulerService()
        application.state.scheduler = scheduler
        if start_scheduler:
            scheduler.start()
        try:
            yield
        finally:
            if start_scheduler:
                scheduler.stop()

    application = FastAPI(
        title="Kuyasa SFTP Transfer Service",
        version="0.1.0",
        lifespan=lifespan,
    )

    application.include_router(auth_router.router)
    application.include_router(profiles.router)
    application.include_router(transfers.router)
    application.include_router(keystore.router)
    application.include_router(audit.router)
    application.include_router(dashboard.router)
    application.include_router(onboarding.router)
    application.include_router(scheduler.router)
    application.include_router(freeze.router)
    application.include_router(system.router)

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    if STATIC_DIR.is_dir():
        application.mount(
            "/",
            StaticFiles(directory=str(STATIC_DIR), html=True),
            name="static",
        )

    return application


app = create_app()