"""Shared FastAPI dependencies."""

from __future__ import annotations

from typing import Generator

from fastapi import Request
from sqlalchemy.orm import Session

from app.config import KUYASA_KEY_PASSPHRASE
from app.db import SessionLocal, get_db
from app.services.audit_logger import AuditLogger
from app.services.notification_service import NotificationService
from app.services.scheduler_service import SchedulerService
from app.services.transfer_agent import TransferAgent


def get_scheduler(request: Request) -> SchedulerService:
    return request.app.state.scheduler


def build_transfer_agent(db: Session) -> TransferAgent:
    audit = AuditLogger(db)
    notifications = NotificationService(db, audit)
    return TransferAgent(
        db,
        passphrase=KUYASA_KEY_PASSPHRASE,
        audit_logger=audit,
        notification_service=notifications,
    )


__all__ = ["SessionLocal", "get_db", "get_scheduler", "build_transfer_agent"]