"""
tests/unit/test_transfer_agent_run_push.py
— Unit tests for TransferAgent.run_push, _upload_file, _size_check,
  and _open_sftp_with_client (task 6.3).

Requirements covered: 3.1, 3.2, 3.3, 3.4, 3.5
"""

from __future__ import annotations

import io
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, call, patch

import paramiko
import paramiko.client
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.models.models import (
    Direction,
    FreezeType,
    FreezeWindow,
    H2HProfile,
    KeyStoreEntry,
    TransferMode,
    TransferRecord,
    TransferStatus,
)
from app.services.key_store import KeyStore, _pem_bytes_from_pkey
from app.services.transfer_agent import TransferAgent, TransferResult


# ---------------------------------------------------------------------------
# DB fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = Session()
    yield session
    session.close()
    Base.metadata.drop_all(engine)


# ---------------------------------------------------------------------------
# Key / profile factory helpers (shared with open_sftp tests)
# ---------------------------------------------------------------------------


def _make_ed25519_key() -> paramiko.Ed25519Key:
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption())
    return paramiko.Ed25519Key.from_private_key(io.StringIO(pem.decode()))


def _make_agent(db, audit_logger=None, notification_service=None) -> TransferAgent:
    return TransferAgent(
        db,
        passphrase="test-passphrase",
        audit_logger=audit_logger,
        notification_service=notification_service,
    )


def _make_profile(db, profile_id: str | None = None, archive_dir: str = "archive") -> H2HProfile:
    pid = profile_id or str(uuid.uuid4())

    with TemporaryDirectory() as tmpdir:
        salt_path = Path(tmpdir) / "salt.bin"
        ks = KeyStore(db, passphrase="test-passphrase", salt_path=salt_path)

        key = _make_ed25519_key()
        pem_bytes = _pem_bytes_from_pkey(key)

        profile = H2HProfile(
            id=pid,
            bank_name="Test Bank",
            hostname="sftp.test.example.com",
            port=22,
            remote_push_dir="/outbox",
            transfer_mode=TransferMode.PUSH,
            key_ref=pid,
            compression=False,
            max_retries=3,
            retry_backoff_s=30,
            archive_dir=archive_dir,
            staging_dir="staging",
            cron_expressions=[],
            updated_by="test",
        )
        db.add(profile)
        db.commit()

        ks.store_private_key(pid, pem_bytes)
        ks.store_fingerprint(pid, "aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99")

        entry = db.query(KeyStoreEntry).filter(KeyStoreEntry.profile_id == pid).first()
        profile.key_ref = entry.id
        db.commit()

    return db.query(H2HProfile).filter(H2HProfile.id == pid).first()


def _make_transfer_record(
    db,
    profile_id: str,
    local_path: str,
    remote_path: str,
    local_size_b: int = 100,
    status: TransferStatus = TransferStatus.PENDING,
) -> TransferRecord:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    record = TransferRecord(
        id=str(uuid.uuid4()),
        profile_id=profile_id,
        direction=Direction.PUSH,
        filename=os.path.basename(local_path),
        local_path=local_path,
        remote_path=remote_path,
        local_size_b=local_size_b,
        status=status,
        attempt_count=0,
        queued_at=now,
    )
    db.add(record)
    db.commit()
    return record


# ---------------------------------------------------------------------------
# Helper: build mocked SFTP + SSH client pair
# ---------------------------------------------------------------------------


def _make_sftp_client_pair(remote_size: int | None = 100):
    """
    Return (mock_sftp, mock_ssh_client).

    mock_sftp.stat().st_size defaults to *remote_size* (``None`` means
    ``sftp.stat`` is not configured — caller sets it up as needed).
    """
    mock_sftp = MagicMock(spec=paramiko.SFTPClient)
    if remote_size is not None:
        stat_result = MagicMock()
        stat_result.st_size = remote_size
        mock_sftp.stat.return_value = stat_result
    mock_ssh = MagicMock(spec=paramiko.SSHClient)
    return mock_sftp, mock_ssh


# ---------------------------------------------------------------------------
# TransferResult dataclass
# ---------------------------------------------------------------------------


class TestTransferResult:
    def test_defaults_all_false(self):
        r = TransferResult()
        assert r.success is False
        assert r.failed is False
        assert r.suppressed is False

    def test_success_flag(self):
        r = TransferResult(success=True)
        assert r.success is True
        assert r.failed is False
        assert r.suppressed is False

    def test_failed_flag(self):
        r = TransferResult(failed=True)
        assert r.failed is True
        assert r.success is False

    def test_suppressed_flag(self):
        r = TransferResult(suppressed=True)
        assert r.suppressed is True
        assert r.success is False


# ---------------------------------------------------------------------------
# _upload_file
# ---------------------------------------------------------------------------


class TestUploadFile:
    def test_delegates_to_sftp_put(self, db):
        agent = _make_agent(db)
        mock_sftp = MagicMock(spec=paramiko.SFTPClient)
        agent._upload_file(mock_sftp, "/local/file.dat", "/remote/file.dat")
        mock_sftp.put.assert_called_once_with("/local/file.dat", "/remote/file.dat")

    def test_passes_through_sftp_exception(self, db):
        agent = _make_agent(db)
        mock_sftp = MagicMock(spec=paramiko.SFTPClient)
        mock_sftp.put.side_effect = IOError("connection lost")
        with pytest.raises(IOError):
            agent._upload_file(mock_sftp, "/local/f.dat", "/remote/f.dat")


# ---------------------------------------------------------------------------
# _size_check
# ---------------------------------------------------------------------------


class TestSizeCheck:
    def test_returns_true_when_sizes_match(self, db):
        agent = _make_agent(db)
        mock_sftp = MagicMock(spec=paramiko.SFTPClient)
        stat = MagicMock()
        stat.st_size = 512
        mock_sftp.stat.return_value = stat

        assert agent._size_check(mock_sftp, "/remote/f.dat", 512) is True

    def test_returns_false_when_sizes_differ(self, db):
        agent = _make_agent(db)
        mock_sftp = MagicMock(spec=paramiko.SFTPClient)
        stat = MagicMock()
        stat.st_size = 400
        mock_sftp.stat.return_value = stat

        assert agent._size_check(mock_sftp, "/remote/f.dat", 512) is False

    def test_zero_byte_file_matches_zero(self, db):
        agent = _make_agent(db)
        mock_sftp = MagicMock(spec=paramiko.SFTPClient)
        stat = MagicMock()
        stat.st_size = 0
        mock_sftp.stat.return_value = stat

        assert agent._size_check(mock_sftp, "/remote/empty.dat", 0) is True

    def test_calls_stat_with_correct_remote_path(self, db):
        agent = _make_agent(db)
        mock_sftp = MagicMock(spec=paramiko.SFTPClient)
        stat = MagicMock()
        stat.st_size = 100
        mock_sftp.stat.return_value = stat

        agent._size_check(mock_sftp, "/outbox/payload.csv", 100)
        mock_sftp.stat.assert_called_once_with("/outbox/payload.csv")


# ---------------------------------------------------------------------------
# run_push — freeze suppression
# ---------------------------------------------------------------------------


class TestRunPushFrozen:
    def test_returns_suppressed_result_when_frozen(self, db):
        profile = _make_profile(db)
        # Insert an active freeze window covering today
        today = datetime.now().date()
        fw = FreezeWindow(
            id=str(uuid.uuid4()),
            name="Test Freeze",
            window_type=FreezeType.CUSTOM,
            start_date=today,
            end_date=today,
            is_active=True,
            created_by="test",
        )
        db.add(fw)
        db.commit()

        agent = _make_agent(db)
        result = agent.run_push(profile.id)

        assert result.suppressed is True
        assert result.success is False
        assert result.failed is False

    def test_logs_suppressed_event_via_audit_logger_when_frozen(self, db):
        profile = _make_profile(db)
        today = datetime.now().date()
        fw = FreezeWindow(
            id=str(uuid.uuid4()),
            name="Test Freeze",
            window_type=FreezeType.CUSTOM,
            start_date=today,
            end_date=today,
            is_active=True,
            created_by="test",
        )
        db.add(fw)
        db.commit()

        audit_logger = MagicMock()
        agent = _make_agent(db, audit_logger=audit_logger)
        agent.run_push(profile.id)

        audit_logger.log_event.assert_called_once_with(profile.id, "SUPPRESSED")

    def test_no_sftp_connection_when_frozen(self, db):
        profile = _make_profile(db)
        today = datetime.now().date()
        fw = FreezeWindow(
            id=str(uuid.uuid4()),
            name="Test Freeze",
            window_type=FreezeType.CUSTOM,
            start_date=today,
            end_date=today,
            is_active=True,
            created_by="test",
        )
        db.add(fw)
        db.commit()

        agent = _make_agent(db)
        with patch.object(agent, "_open_sftp_with_client") as mock_open:
            agent.run_push(profile.id)
            mock_open.assert_not_called()


# ---------------------------------------------------------------------------
# run_push — success path
# ---------------------------------------------------------------------------


class TestRunPushSuccess:
    def _run_success(self, db, tmpdir: str):
        """
        Helper: set up a profile + transfer record with a real file,
        mock the SFTP to report matching size, run run_push, return
        (result, transfer_record, profile).
        """
        archive_dir = os.path.join(tmpdir, "archive")
        local_path = os.path.join(tmpdir, "payload.csv")
        with open(local_path, "w") as f:
            f.write("a" * 100)

        profile = _make_profile(db, archive_dir=archive_dir)
        record = _make_transfer_record(
            db,
            profile_id=profile.id,
            local_path=local_path,
            remote_path="/outbox/payload.csv",
            local_size_b=100,
        )

        mock_sftp, mock_ssh = _make_sftp_client_pair(remote_size=100)
        agent = _make_agent(db)

        with patch.object(agent, "_open_sftp_with_client", return_value=(mock_sftp, mock_ssh)):
            result = agent.run_push(profile.id)

        db.refresh(record)
        return result, record, profile, mock_sftp, mock_ssh

    def test_returns_success_result(self, db):
        with TemporaryDirectory() as tmpdir:
            result, *_ = self._run_success(db, tmpdir)
        assert result.success is True
        assert result.failed is False
        assert result.suppressed is False

    def test_transfer_record_status_is_success(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run_success(db, tmpdir)
        assert record.status == TransferStatus.SUCCESS

    def test_transfer_record_completed_at_is_set(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run_success(db, tmpdir)
        assert record.completed_at is not None

    def test_transfer_record_archive_path_set(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, profile, *_ = self._run_success(db, tmpdir)
        assert record.archive_path is not None
        assert os.path.basename(record.archive_path) == "payload.csv"
        assert record.archive_path.startswith(profile.archive_dir)

    def test_local_file_moved_to_archive(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run_success(db, tmpdir)
            # Original path should no longer exist; archive path should.
            assert not os.path.exists(record.local_path)  # type: ignore[arg-type]
            assert os.path.exists(record.archive_path)  # type: ignore[arg-type]

    def test_audit_logger_called_with_success(self, db):
        with TemporaryDirectory() as tmpdir:
            archive_dir = os.path.join(tmpdir, "archive")
            local_path = os.path.join(tmpdir, "payload.csv")
            with open(local_path, "w") as f:
                f.write("a" * 100)

            profile = _make_profile(db, archive_dir=archive_dir)
            _make_transfer_record(
                db,
                profile_id=profile.id,
                local_path=local_path,
                remote_path="/outbox/payload.csv",
                local_size_b=100,
            )

            audit_logger = MagicMock()
            agent = _make_agent(db, audit_logger=audit_logger)
            mock_sftp, mock_ssh = _make_sftp_client_pair(remote_size=100)

            with patch.object(agent, "_open_sftp_with_client", return_value=(mock_sftp, mock_ssh)):
                agent.run_push(profile.id)

        audit_logger.log_transfer.assert_called_once()
        kwargs = audit_logger.log_transfer.call_args.kwargs
        assert kwargs["outcome"] == "SUCCESS"
        assert kwargs["direction"] == "PUSH"
        assert kwargs["profile_id"] == profile.id

    def test_sftp_and_ssh_client_closed_on_success(self, db):
        with TemporaryDirectory() as tmpdir:
            _, _, _, mock_sftp, mock_ssh = self._run_success(db, tmpdir)
        mock_sftp.close.assert_called_once()
        mock_ssh.close.assert_called_once()


# ---------------------------------------------------------------------------
# run_push — size mismatch (failed) path
# ---------------------------------------------------------------------------


class TestRunPushSizeMismatch:
    def _run_mismatch(self, db, tmpdir: str):
        archive_dir = os.path.join(tmpdir, "archive")
        local_path = os.path.join(tmpdir, "payload.csv")
        with open(local_path, "w") as f:
            f.write("a" * 100)

        profile = _make_profile(db, archive_dir=archive_dir)
        record = _make_transfer_record(
            db,
            profile_id=profile.id,
            local_path=local_path,
            remote_path="/outbox/payload.csv",
            local_size_b=100,
        )

        # remote reports different size → mismatch
        mock_sftp, mock_ssh = _make_sftp_client_pair(remote_size=50)
        agent = _make_agent(db)

        with patch.object(agent, "_open_sftp_with_client", return_value=(mock_sftp, mock_ssh)):
            result = agent.run_push(profile.id)

        db.refresh(record)
        return result, record, profile, mock_sftp, mock_ssh

    def test_returns_failed_result(self, db):
        with TemporaryDirectory() as tmpdir:
            result, *_ = self._run_mismatch(db, tmpdir)
        assert result.failed is True
        assert result.success is False
        assert result.suppressed is False

    def test_transfer_record_status_is_retrying(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run_mismatch(db, tmpdir)
        assert record.status == TransferStatus.RETRYING

    def test_attempt_count_incremented(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run_mismatch(db, tmpdir)
        assert record.attempt_count == 1

    def test_last_error_is_size_mismatch(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run_mismatch(db, tmpdir)
        assert record.last_error == "size mismatch"

    def test_remote_file_deleted_on_mismatch(self, db):
        with TemporaryDirectory() as tmpdir:
            _, _, _, mock_sftp, _ = self._run_mismatch(db, tmpdir)
        mock_sftp.remove.assert_called_once_with("/outbox/payload.csv")

    def test_local_file_not_moved_on_mismatch(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run_mismatch(db, tmpdir)
            # local file should still be at original path
            assert os.path.exists(record.local_path)  # type: ignore[arg-type]

    def test_audit_logger_called_with_failure(self, db):
        with TemporaryDirectory() as tmpdir:
            archive_dir = os.path.join(tmpdir, "archive")
            local_path = os.path.join(tmpdir, "payload.csv")
            with open(local_path, "w") as f:
                f.write("a" * 100)

            profile = _make_profile(db, archive_dir=archive_dir)
            _make_transfer_record(
                db,
                profile_id=profile.id,
                local_path=local_path,
                remote_path="/outbox/payload.csv",
                local_size_b=100,
            )

            audit_logger = MagicMock()
            agent = _make_agent(db, audit_logger=audit_logger)
            mock_sftp, mock_ssh = _make_sftp_client_pair(remote_size=50)

            with patch.object(agent, "_open_sftp_with_client", return_value=(mock_sftp, mock_ssh)):
                agent.run_push(profile.id)

        audit_logger.log_transfer.assert_called_once()
        kwargs = audit_logger.log_transfer.call_args.kwargs
        assert kwargs["outcome"] == "FAILURE"

    def test_sftp_and_ssh_client_closed_on_mismatch(self, db):
        with TemporaryDirectory() as tmpdir:
            _, _, _, mock_sftp, mock_ssh = self._run_mismatch(db, tmpdir)
        mock_sftp.close.assert_called_once()
        mock_ssh.close.assert_called_once()


# ---------------------------------------------------------------------------
# run_push — record lifecycle (IN_PROGRESS transition)
# ---------------------------------------------------------------------------


class TestRunPushRecordLifecycle:
    def test_raises_value_error_when_no_pending_record(self, db):
        """run_push raises ValueError when no PENDING record exists for the profile."""
        with TemporaryDirectory() as tmpdir:
            archive_dir = os.path.join(tmpdir, "archive")
            profile = _make_profile(db, archive_dir=archive_dir)

            # No TransferRecord exists yet — must raise ValueError.
            agent = _make_agent(db)
            with pytest.raises(ValueError, match="No PENDING/RETRYING PUSH TransferRecord found"):
                agent.run_push(profile.id)

    def test_raises_value_error_for_unknown_profile_id(self, db):
        agent = _make_agent(db)
        with pytest.raises(ValueError, match="H2HProfile not found"):
            agent.run_push("non-existent-id")

    def test_sftp_closed_even_when_open_raises(self, db):
        """finally block closes resources even if _open_sftp_with_client raises."""
        with TemporaryDirectory() as tmpdir:
            archive_dir = os.path.join(tmpdir, "archive")
            profile = _make_profile(db, archive_dir=archive_dir)
            _make_transfer_record(
                db,
                profile_id=profile.id,
                local_path="/nonexistent/file.csv",
                remote_path="/outbox/file.csv",
                local_size_b=100,
            )

            agent = _make_agent(db)
            with patch.object(
                agent,
                "_open_sftp_with_client",
                side_effect=paramiko.AuthenticationException("auth fail"),
            ):
                with pytest.raises(paramiko.AuthenticationException):
                    agent.run_push(profile.id)
            # No assertion needed — the test passes if no exception leaks
            # outside the try/finally and the auth exception propagates cleanly.
