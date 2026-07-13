"""Integration tests for TransferAgent with mocked SFTP."""

from __future__ import annotations

import os
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import paramiko
import pytest

from app.models.models import TransferStatus
from app.services.audit_logger import AuditLogger
from app.services.notification_service import AlertEvent, NotificationService
from app.services.transfer_agent import HostKeyMismatchError, TransferAgent
from tests.helpers import make_memory_db, make_profile, make_transfer_record


@pytest.fixture()
def db():
    session, _ = make_memory_db()
    yield session
    session.close()


def _make_sftp_pair(remote_size: int = 100):
    mock_sftp = MagicMock(spec=paramiko.SFTPClient)
    stat_result = MagicMock()
    stat_result.st_size = remote_size
    mock_sftp.stat.return_value = stat_result
    mock_ssh = MagicMock(spec=paramiko.SSHClient)
    return mock_sftp, mock_ssh


def test_run_push_success_archives_file(db):
    with TemporaryDirectory() as tmpdir:
        archive_dir = os.path.join(tmpdir, "archive")
        local_path = os.path.join(tmpdir, "payload.csv")
        with open(local_path, "w", encoding="utf-8") as handle:
            handle.write("a" * 50)

        profile = make_profile(db, archive_dir=archive_dir)
        make_transfer_record(
            db,
            profile_id=profile.id,
            local_path=local_path,
            remote_path="/outbox/payload.csv",
            local_size_b=50,
        )

        agent = TransferAgent(db, passphrase="test-passphrase-for-dev")
        mock_sftp, mock_ssh = _make_sftp_pair(remote_size=50)

        with patch.object(
            agent, "_open_sftp_with_client", return_value=(mock_sftp, mock_ssh)
        ):
            result = agent.run_push(profile.id)

        assert result.success is True
        assert not os.path.exists(local_path)
        assert os.path.exists(os.path.join(archive_dir, "payload.csv"))


def test_host_key_mismatch_aborts_and_alerts(db):
    with TemporaryDirectory() as tmpdir:
        local_path = os.path.join(tmpdir, "payload.csv")
        with open(local_path, "w", encoding="utf-8") as handle:
            handle.write("data")

        profile = make_profile(db, archive_dir=os.path.join(tmpdir, "archive"))
        make_transfer_record(
            db,
            profile_id=profile.id,
            local_path=local_path,
            remote_path="/outbox/payload.csv",
        )

        audit = AuditLogger(db)
        notifications = MagicMock(spec=NotificationService)
        agent = TransferAgent(
            db,
            passphrase="test-passphrase-for-dev",
            audit_logger=audit,
            notification_service=notifications,
        )

        with patch.object(
            agent,
            "_open_sftp_with_client",
            side_effect=HostKeyMismatchError("bad", "good"),
        ):
            with pytest.raises(HostKeyMismatchError):
                agent.run_push_with_retry(profile.id)

        notifications.send_alert.assert_called_once()
        assert (
            notifications.send_alert.call_args.kwargs["event"]
            == AlertEvent.TRANSFER_MAX_RETRIES_EXCEEDED
        )


def test_requeue_resets_failed_transfer(db):
    with TemporaryDirectory() as tmpdir:
        local_path = os.path.join(tmpdir, "payload.csv")
        with open(local_path, "w", encoding="utf-8") as handle:
            handle.write("data")

        profile = make_profile(db, archive_dir=os.path.join(tmpdir, "archive"))
        record = make_transfer_record(
            db,
            profile_id=profile.id,
            local_path=local_path,
            remote_path="/outbox/payload.csv",
            status=TransferStatus.FAILED,
        )
        record.attempt_count = 3
        record.last_error = "timeout"
        db.commit()

        agent = TransferAgent(db, passphrase="test-passphrase-for-dev")
        reset = agent.requeue(record.id)

        assert reset.status == TransferStatus.PENDING
        assert reset.attempt_count == 0
        assert reset.last_error is None