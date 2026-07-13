"""Pydantic request/response models for the REST API."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field


class ProfileCreate(BaseModel):
    bank_name: str
    hostname: str
    port: int = Field(ge=1, le=65535)
    remote_push_dir: str
    remote_pull_dir: str | None = None
    transfer_mode: str
    key_ref: str
    h2h_user_id: str | None = None
    compression: bool = False
    max_retries: int = 3
    retry_backoff_s: int = 30
    archive_dir: str
    staging_dir: str
    cron_expressions: list[str] = Field(default_factory=list)
    alert_email: str | None = None
    alert_sms: str | None = None
    is_active: bool = True
    updated_by: str = "operator"


class ProfileUpdate(ProfileCreate):
    pass


class ProfileResponse(ProfileCreate):
    id: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class TransferCreate(BaseModel):
    profile_id: str
    direction: str
    filename: str
    local_path: str
    remote_path: str
    local_size_b: int


class TransferResponse(BaseModel):
    id: str
    profile_id: str
    direction: str
    filename: str
    status: str
    attempt_count: int
    last_error: str | None
    queued_at: datetime
    completed_at: datetime | None
    is_acknowledged: bool

    model_config = {"from_attributes": True}


class TransferListResponse(BaseModel):
    items: list[TransferResponse]
    total: int
    page: int
    page_size: int


class DashboardProfileStatus(BaseModel):
    profile_id: str
    bank_name: str
    last_transfer_outcome: str | None
    last_transfer_at: datetime | None
    highlight_failure: bool
    freeze_active: bool
    freeze_end_date: date | None
    connection_status: str


class DashboardResponse(BaseModel):
    profiles: list[DashboardProfileStatus]
    freeze_active: bool
    freeze_end_date: date | None


class FreezeWindowResponse(BaseModel):
    id: str
    name: str
    window_type: str
    start_date: date
    end_date: date
    is_active: bool

    model_config = {"from_attributes": True}


class FreezeWindowUpdate(BaseModel):
    start_date: date | None = None
    end_date: date | None = None
    is_active: bool | None = None
    operator: str = "operator"


class SystemConfigResponse(BaseModel):
    key: str
    value: str
    updated_at: datetime
    updated_by: str

    model_config = {"from_attributes": True}


class SystemConfigUpdate(BaseModel):
    value: str
    updated_by: str = "operator"


class ConnectionTestResponse(BaseModel):
    success: bool
    latency_ms: float
    fingerprint_matched: bool
    error: str | None = None


class IpConfigResponse(BaseModel):
    egress_ips_test: str | None
    egress_ips_prod: str | None
    observed_ip: str | None
    ip_mismatch_warning: bool


class OnboardingExportResponse(BaseModel):
    pdf_b64: str
    xlsx_b64: str


class SchedulerJobResponse(BaseModel):
    id: str
    profile_id: str | None
    next_run_time: str | None
    trigger: str


class AuditEntryResponse(BaseModel):
    id: int
    event_time: datetime
    profile_id: str | None
    event_type: str
    direction: str | None
    filename: str | None
    file_size_b: int | None
    outcome: str | None
    error_message: str | None
    operator: str | None
    detail: str | None


class AuditListResponse(BaseModel):
    items: list[AuditEntryResponse]
    total: int


class ErrorResponse(BaseModel):
    detail: str | list[str] | dict[str, Any]