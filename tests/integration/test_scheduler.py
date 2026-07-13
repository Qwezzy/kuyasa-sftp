"""Integration tests for SchedulerService."""

from __future__ import annotations

from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from app.models.models import AuditLog
from app.services.freeze_engine import FreezeWindowActiveError, FreezeWindowDC
from app.services.scheduler_service import SchedulerService, run_scheduled_transfer
from tests.helpers import make_memory_db, make_profile


class _SessionHolder:
    """Return the test session from SessionLocal() without closing it."""

    def __init__(self, session):
        self._session = session

    def close(self) -> None:
        return None

    def __getattr__(self, name):
        return getattr(self._session, name)


@pytest.fixture()
def db():
    session, _ = make_memory_db()
    yield session
    session.close()


def test_sync_profile_registers_cron_jobs(db):
    profile = make_profile(db, cron_expressions=["0 9 * * *", "0 17 * * *"])
    scheduler = SchedulerService()
    scheduler.sync_profile(profile, db=db)

    jobs = scheduler.list_jobs()
    assert len(jobs) == 2
    assert all(j["profile_id"] == profile.id for j in jobs)


def test_remove_profile_jobs_clears_scheduler(db):
    profile = make_profile(db, cron_expressions=["0 9 * * *"])
    scheduler = SchedulerService()
    scheduler.sync_profile(profile, db=db)
    assert len(scheduler.list_jobs()) == 1

    scheduler.remove_profile_jobs(profile.id)
    assert len(scheduler.list_jobs()) == 0


def test_job_func_suppresses_during_freeze_window(db):
    profile = make_profile(db)
    scheduler = SchedulerService()
    frozen_window = FreezeWindowDC(
        name="Month-End",
        start_date=date(2020, 1, 1),
        end_date=date(2030, 12, 31),
    )

    with (
        patch(
            "app.services.scheduler_service.SessionLocal",
            return_value=_SessionHolder(db),
        ),
        patch(
            "app.services.scheduler_service.is_frozen",
            return_value=(True, frozen_window),
        ),
    ):
        run_scheduled_transfer(profile.id)

    entries = db.query(AuditLog).filter(AuditLog.event_type == "SUPPRESSED").all()
    assert len(entries) == 1
    assert entries[0].profile_id == profile.id


def test_trigger_adhoc_raises_when_frozen(db):
    profile = make_profile(db)
    scheduler = SchedulerService()
    frozen_window = FreezeWindowDC(
        name="Year-End 2026",
        start_date=date(2026, 10, 31),
        end_date=date(2027, 1, 14),
    )

    with (
        patch(
            "app.services.scheduler_service.SessionLocal",
            return_value=_SessionHolder(db),
        ),
        patch(
            "app.services.scheduler_service.is_frozen",
            return_value=(True, frozen_window),
        ),
    ):
        with pytest.raises(FreezeWindowActiveError):
            scheduler.trigger_adhoc(profile.id)