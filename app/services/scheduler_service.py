"""
app/services/scheduler_service.py — APScheduler-based transfer scheduling.

Wraps APScheduler 3.x with SQLAlchemyJobStore so cron jobs survive restarts.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.orm import Session

from app.config import DATABASE_URL, KUYASA_KEY_PASSPHRASE
from app.db import SessionLocal
from app.models.models import H2HProfile, TransferMode
from app.services.audit_logger import AuditLogger
from app.services.freeze_engine import FreezeWindowActiveError, is_frozen, load_windows
from app.services.notification_service import NotificationService
from app.services.transfer_agent import TransferAgent

logger = logging.getLogger(__name__)


def _build_transfer_agent(db: Session) -> TransferAgent:
    audit = AuditLogger(db)
    notifications = NotificationService(db, audit)
    return TransferAgent(
        db,
        passphrase=KUYASA_KEY_PASSPHRASE,
        audit_logger=audit,
        notification_service=notifications,
    )


def _run_profile_transfer(agent: TransferAgent, profile: H2HProfile) -> None:
    mode = profile.transfer_mode
    if mode in (TransferMode.PUSH, TransferMode.PUSH_PUSH):
        agent.run_push_with_retry(profile.id)
    if mode in (TransferMode.PULL, TransferMode.PUSH_PUSH):
        agent.run_pull_with_retry(profile.id)


def run_scheduled_transfer(profile_id: str) -> None:
    """
    Module-level job target for APScheduler.

    Must remain a top-level function so the SQLAlchemy job store can pickle it.
    """
    db = SessionLocal()
    try:
        frozen, _ = is_frozen(datetime.now(timezone.utc), load_windows(db))
        if frozen:
            audit = AuditLogger(db)
            audit.log_event(profile_id, "SUPPRESSED")
            logger.info(
                "Scheduled transfer suppressed for profile %s (freeze window)",
                profile_id,
            )
            return

        profile = (
            db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
        )
        if profile is None or not profile.is_active:
            return

        agent = _build_transfer_agent(db)
        _run_profile_transfer(agent, profile)
    except Exception:
        logger.exception("Scheduled job failed for profile %s", profile_id)
    finally:
        db.close()


class SchedulerService:
    """Manages cron-triggered and ad-hoc SFTP transfers."""

    def __init__(self) -> None:
        jobstores = {"default": SQLAlchemyJobStore(url=DATABASE_URL)}
        self._scheduler = BackgroundScheduler(jobstores=jobstores)

    def start(self) -> None:
        if self._scheduler.running:
            return
        self._scheduler.start()
        db = SessionLocal()
        try:
            profiles = (
                db.query(H2HProfile).filter(H2HProfile.is_active.is_(True)).all()
            )
            for profile in profiles:
                self.sync_profile(profile, db=db)
        finally:
            db.close()

    def stop(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)

    def sync_profile(
        self,
        profile: H2HProfile,
        *,
        db: Session | None = None,
    ) -> None:
        self.remove_profile_jobs(profile.id)
        for index, cron_expr in enumerate(profile.cron_expressions or []):
            if not cron_expr.strip():
                continue
            job_id = f"{profile.id}:{index}"
            self._scheduler.add_job(
                run_scheduled_transfer,
                trigger=CronTrigger.from_crontab(cron_expr.strip()),
                id=job_id,
                args=[profile.id],
                replace_existing=True,
                coalesce=True,
                misfire_grace_time=60,
            )
            logger.info(
                "Registered cron job %s for profile %s (%s)",
                job_id,
                profile.bank_name,
                cron_expr,
            )

    def remove_profile_jobs(self, profile_id: str) -> None:
        prefix = f"{profile_id}:"
        for job in self._scheduler.get_jobs():
            if job.id.startswith(prefix) or job.id == profile_id:
                self._scheduler.remove_job(job.id)

    def trigger_adhoc(self, profile_id: str) -> None:
        db = SessionLocal()
        try:
            frozen, window = is_frozen(datetime.now(timezone.utc), load_windows(db))
            if frozen and window is not None:
                raise FreezeWindowActiveError(window.name, window.end_date)

            profile = (
                db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
            )
            if profile is None:
                raise ValueError(f"H2HProfile not found: {profile_id!r}")

            agent = _build_transfer_agent(db)
            _run_profile_transfer(agent, profile)
        finally:
            db.close()

    def list_jobs(self) -> list[dict]:
        jobs = []
        for job in self._scheduler.get_jobs():
            next_run = getattr(job, "next_run_time", None)
            jobs.append(
                {
                    "id": job.id,
                    "profile_id": job.args[0] if job.args else None,
                    "next_run_time": next_run.isoformat() if next_run else None,
                    "trigger": str(job.trigger),
                }
            )
        return jobs