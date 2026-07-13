"""Initial schema — all tables and audit-log DDL triggers.

Revision ID: 0001
Revises: (none)
Create Date: 2025-01-01 00:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# ---------------------------------------------------------------------------
# Revision identifiers
# ---------------------------------------------------------------------------
revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# ---------------------------------------------------------------------------
# Upgrade — create all tables then the append-only triggers on audit_log
# ---------------------------------------------------------------------------


def upgrade() -> None:
    # ------------------------------------------------------------------
    # 1. h2h_profile
    # ------------------------------------------------------------------
    op.create_table(
        "h2h_profile",
        sa.Column("id", sa.CHAR(36), primary_key=True, nullable=False),
        sa.Column("bank_name", sa.String(), nullable=False),
        sa.Column("hostname", sa.String(), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("remote_push_dir", sa.String(), nullable=False),
        sa.Column("remote_pull_dir", sa.String(), nullable=True),
        sa.Column(
            "transfer_mode",
            sa.Enum("PUSH", "PULL", "PUSH_PUSH", name="transfer_mode_enum"),
            nullable=False,
        ),
        sa.Column("key_ref", sa.CHAR(36), nullable=False),
        sa.Column("h2h_user_id", sa.String(), nullable=True),
        sa.Column("compression", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("retry_backoff_s", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("archive_dir", sa.String(), nullable=False),
        sa.Column("staging_dir", sa.String(), nullable=False),
        sa.Column("cron_expressions", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("alert_email", sa.String(), nullable=True),
        sa.Column("alert_sms", sa.String(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("updated_by", sa.String(), nullable=False),
    )

    # ------------------------------------------------------------------
    # 2. key_store_entry  (depends on h2h_profile)
    # ------------------------------------------------------------------
    op.create_table(
        "key_store_entry",
        sa.Column("id", sa.CHAR(36), primary_key=True, nullable=False),
        sa.Column(
            "profile_id",
            sa.CHAR(36),
            sa.ForeignKey("h2h_profile.id"),
            nullable=False,
        ),
        sa.Column("encrypted_key_blob", sa.LargeBinary(), nullable=False),
        sa.Column("key_algorithm", sa.String(), nullable=False),
        sa.Column("host_fingerprint", sa.String(), nullable=False),
        sa.Column("public_key_openssh", sa.String(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    # ------------------------------------------------------------------
    # 3. transfer_record  (depends on h2h_profile)
    # ------------------------------------------------------------------
    op.create_table(
        "transfer_record",
        sa.Column("id", sa.CHAR(36), primary_key=True, nullable=False),
        sa.Column(
            "profile_id",
            sa.CHAR(36),
            sa.ForeignKey("h2h_profile.id"),
            nullable=False,
        ),
        sa.Column(
            "direction",
            sa.Enum("PUSH", "PULL", name="direction_enum"),
            nullable=False,
        ),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("local_path", sa.String(), nullable=False),
        sa.Column("remote_path", sa.String(), nullable=False),
        sa.Column("local_size_b", sa.Integer(), nullable=False),
        sa.Column("remote_size_b", sa.Integer(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "IN_PROGRESS",
                "SUCCESS",
                "FAILED",
                "SUPPRESSED",
                "RETRYING",
                name="transfer_status_enum",
            ),
            nullable=False,
        ),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column(
            "error_class",
            sa.Enum("TRANSIENT", "PERMANENT", name="error_class_enum"),
            nullable=True,
        ),
        sa.Column("queued_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("archive_path", sa.String(), nullable=True),
        sa.Column(
            "is_acknowledged",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )

    # ------------------------------------------------------------------
    # 4. audit_log  (no FKs — stand-alone append-only table)
    # ------------------------------------------------------------------
    op.create_table(
        "audit_log",
        sa.Column(
            "id",
            sa.Integer(),
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("event_time", sa.DateTime(), nullable=False),
        sa.Column("profile_id", sa.CHAR(36), nullable=True),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("direction", sa.String(), nullable=True),
        sa.Column("filename", sa.String(), nullable=True),
        sa.Column("file_size_b", sa.Integer(), nullable=True),
        sa.Column("outcome", sa.String(), nullable=True),
        sa.Column("error_message", sa.String(), nullable=True),
        sa.Column("operator", sa.String(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
    )

    # ------------------------------------------------------------------
    # 5. freeze_window
    # ------------------------------------------------------------------
    op.create_table(
        "freeze_window",
        sa.Column("id", sa.CHAR(36), primary_key=True, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column(
            "window_type",
            sa.Enum("MONTH_END", "YEAR_END", "CUSTOM", name="freeze_type_enum"),
            nullable=False,
        ),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    # ------------------------------------------------------------------
    # 6. download_history  (depends on h2h_profile)
    # ------------------------------------------------------------------
    op.create_table(
        "download_history",
        sa.Column("id", sa.CHAR(36), primary_key=True, nullable=False),
        sa.Column(
            "profile_id",
            sa.CHAR(36),
            sa.ForeignKey("h2h_profile.id"),
            nullable=False,
        ),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("downloaded_at", sa.DateTime(), nullable=False),
        sa.Column("local_path", sa.String(), nullable=False),
        sa.UniqueConstraint("profile_id", "filename", name="uq_download_history_profile_filename"),
    )

    # ------------------------------------------------------------------
    # 7. alert
    # ------------------------------------------------------------------
    op.create_table(
        "alert",
        sa.Column("id", sa.CHAR(36), primary_key=True, nullable=False),
        sa.Column("profile_id", sa.CHAR(36), nullable=False),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("recipient", sa.String(), nullable=False),
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=False),
        sa.Column("transfer_id", sa.CHAR(36), nullable=True),
    )

    # ------------------------------------------------------------------
    # 8. system_config
    # ------------------------------------------------------------------
    op.create_table(
        "system_config",
        sa.Column("key", sa.String(), primary_key=True, nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("updated_by", sa.String(), nullable=False),
    )

    # ------------------------------------------------------------------
    # 9. DDL triggers — enforce append-only semantics on audit_log.
    #    These are created via raw SQL because SQLAlchemy has no
    #    cross-dialect trigger abstraction.
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TRIGGER audit_log_no_update
        BEFORE UPDATE ON audit_log
        BEGIN
            SELECT RAISE(ABORT, 'audit_log is append-only');
        END;
        """
    )

    op.execute(
        """
        CREATE TRIGGER audit_log_no_delete
        BEFORE DELETE ON audit_log
        BEGIN
            SELECT RAISE(ABORT, 'audit_log is append-only');
        END;
        """
    )


# ---------------------------------------------------------------------------
# Downgrade — drop triggers then tables in reverse dependency order
# ---------------------------------------------------------------------------


def downgrade() -> None:
    # Drop triggers first (otherwise the table drop would fail on some
    # dialects because the trigger still references the table).
    op.execute("DROP TRIGGER IF EXISTS audit_log_no_update")
    op.execute("DROP TRIGGER IF EXISTS audit_log_no_delete")

    # Drop tables in reverse FK order.
    op.drop_table("system_config")
    op.drop_table("alert")
    op.drop_table("download_history")
    op.drop_table("freeze_window")
    op.drop_table("audit_log")
    op.drop_table("transfer_record")
    op.drop_table("key_store_entry")
    op.drop_table("h2h_profile")
