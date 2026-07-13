"""
app/models/models.py — All SQLAlchemy ORM models for the Kuyasa SFTP service.

UUIDs are stored as CHAR(36). All timestamps are UTC DateTime.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CHAR,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.models.base import Base


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class TransferMode(str, enum.Enum):
    """Direction mode for an H2H profile."""

    PUSH = "PUSH"
    PULL = "PULL"
    PUSH_PUSH = "PUSH_PUSH"


class Direction(str, enum.Enum):
    """Individual transfer direction."""

    PUSH = "PUSH"
    PULL = "PULL"


class TransferStatus(str, enum.Enum):
    """Lifecycle status of a single transfer attempt."""

    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SUPPRESSED = "SUPPRESSED"
    RETRYING = "RETRYING"


class ErrorClass(str, enum.Enum):
    """Error classification used for retry decisions."""

    TRANSIENT = "TRANSIENT"
    PERMANENT = "PERMANENT"


class FreezeType(str, enum.Enum):
    """Category of freeze window."""

    MONTH_END = "MONTH_END"
    YEAR_END = "YEAR_END"
    CUSTOM = "CUSTOM"


# ---------------------------------------------------------------------------
# H2HProfile
# ---------------------------------------------------------------------------


class H2HProfile(Base):
    """Configuration record for a single Host-to-Host SFTP bank connection."""

    __tablename__ = "h2h_profile"

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    bank_name: Mapped[str] = mapped_column(String, nullable=False)
    hostname: Mapped[str] = mapped_column(String, nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    remote_push_dir: Mapped[str] = mapped_column(String, nullable=False)
    remote_pull_dir: Mapped[str | None] = mapped_column(String, nullable=True)
    transfer_mode: Mapped[TransferMode] = mapped_column(
        Enum(TransferMode, name="transfer_mode_enum"), nullable=False
    )
    key_ref: Mapped[str] = mapped_column(CHAR(36), nullable=False)
    h2h_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    compression: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    retry_backoff_s: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    archive_dir: Mapped[str] = mapped_column(String, nullable=False)
    staging_dir: Mapped[str] = mapped_column(String, nullable=False)
    cron_expressions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    alert_email: Mapped[str | None] = mapped_column(String, nullable=True)
    alert_sms: Mapped[str | None] = mapped_column(String, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[str] = mapped_column(String, nullable=False)

    # Relationships
    key_store_entries: Mapped[list["KeyStoreEntry"]] = relationship(
        "KeyStoreEntry", back_populates="profile", cascade="all, delete-orphan"
    )
    transfer_records: Mapped[list["TransferRecord"]] = relationship(
        "TransferRecord", back_populates="profile", cascade="all, delete-orphan"
    )
    download_history: Mapped[list["DownloadHistory"]] = relationship(
        "DownloadHistory", back_populates="profile", cascade="all, delete-orphan"
    )


# ---------------------------------------------------------------------------
# KeyStoreEntry
# ---------------------------------------------------------------------------


class KeyStoreEntry(Base):
    """Fernet-encrypted SSH private key blob for a given H2H profile."""

    __tablename__ = "key_store_entry"

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    profile_id: Mapped[str] = mapped_column(
        CHAR(36), ForeignKey("h2h_profile.id"), nullable=False
    )
    encrypted_key_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_algorithm: Mapped[str] = mapped_column(String, nullable=False)
    host_fingerprint: Mapped[str] = mapped_column(String, nullable=False)
    public_key_openssh: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=func.now()
    )

    # Relationship
    profile: Mapped["H2HProfile"] = relationship(
        "H2HProfile", back_populates="key_store_entries"
    )


# ---------------------------------------------------------------------------
# TransferRecord
# ---------------------------------------------------------------------------


class TransferRecord(Base):
    """Records the full lifecycle of a single file transfer attempt."""

    __tablename__ = "transfer_record"

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    profile_id: Mapped[str] = mapped_column(
        CHAR(36), ForeignKey("h2h_profile.id"), nullable=False
    )
    direction: Mapped[Direction] = mapped_column(
        Enum(Direction, name="direction_enum"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String, nullable=False)
    local_path: Mapped[str] = mapped_column(String, nullable=False)
    remote_path: Mapped[str] = mapped_column(String, nullable=False)
    local_size_b: Mapped[int] = mapped_column(Integer, nullable=False)
    remote_size_b: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[TransferStatus] = mapped_column(
        Enum(TransferStatus, name="transfer_status_enum"), nullable=False
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String, nullable=True)
    error_class: Mapped[ErrorClass | None] = mapped_column(
        Enum(ErrorClass, name="error_class_enum"), nullable=True
    )
    queued_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    archive_path: Mapped[str | None] = mapped_column(String, nullable=True)
    is_acknowledged: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    # Relationship
    profile: Mapped["H2HProfile"] = relationship(
        "H2HProfile", back_populates="transfer_records"
    )


# ---------------------------------------------------------------------------
# AuditLog
# ---------------------------------------------------------------------------


class AuditLog(Base):
    """
    Append-only audit log.

    Database-level DDL triggers prevent any UPDATE or DELETE on this table.
    See the Alembic migration (0001_initial.py) for trigger definitions.
    """

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    profile_id: Mapped[str | None] = mapped_column(CHAR(36), nullable=True)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    direction: Mapped[str | None] = mapped_column(String, nullable=True)
    filename: Mapped[str | None] = mapped_column(String, nullable=True)
    file_size_b: Mapped[int | None] = mapped_column(Integer, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    operator: Mapped[str | None] = mapped_column(String, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------------------------------------------------------------------------
# FreezeWindow
# ---------------------------------------------------------------------------


class FreezeWindow(Base):
    """A date range during which file transfers are suppressed."""

    __tablename__ = "freeze_window"

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    window_type: Mapped[FreezeType] = mapped_column(
        Enum(FreezeType, name="freeze_type_enum"), nullable=False
    )
    start_date: Mapped[datetime] = mapped_column(Date, nullable=False)
    end_date: Mapped[datetime] = mapped_column(Date, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=func.now()
    )


# ---------------------------------------------------------------------------
# DownloadHistory
# ---------------------------------------------------------------------------


class DownloadHistory(Base):
    """Tracks already-downloaded remote files to prevent duplicate pulls."""

    __tablename__ = "download_history"

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    profile_id: Mapped[str] = mapped_column(
        CHAR(36), ForeignKey("h2h_profile.id"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String, nullable=False)
    downloaded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    local_path: Mapped[str] = mapped_column(String, nullable=False)

    __table_args__ = (UniqueConstraint("profile_id", "filename"),)

    # Relationship
    profile: Mapped["H2HProfile"] = relationship(
        "H2HProfile", back_populates="download_history"
    )


# ---------------------------------------------------------------------------
# Alert
# ---------------------------------------------------------------------------


class Alert(Base):
    """Record of every outbound alert notification dispatched by the service."""

    __tablename__ = "alert"

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    profile_id: Mapped[str] = mapped_column(CHAR(36), nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    recipient: Mapped[str] = mapped_column(String, nullable=False)
    channel: Mapped[str] = mapped_column(String, nullable=False)  # EMAIL | SMS
    sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    transfer_id: Mapped[str | None] = mapped_column(CHAR(36), nullable=True)


# ---------------------------------------------------------------------------
# SystemConfig
# ---------------------------------------------------------------------------


class SystemConfig(Base):
    """
    Key-value store for operator-managed runtime configuration.

    Examples: ``egress_ips_test``, ``egress_ips_prod``, contact details.
    """

    __tablename__ = "system_config"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_by: Mapped[str] = mapped_column(String, nullable=False)
