"""
tests/unit/test_transfer_agent_push.py
— Focused unit tests for TransferAgent.run_push (task 6.3).

Covers:
  - size match → SUCCESS + archive
  - size mismatch → RETRYING + remote file removed
  - frozen → SUPPRESSED

Requirements: 3.1, 3.2, 3.3, 3.4, 3.5
"""

from __future__ import annotations

import io
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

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
# Fixtures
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
# Helpers
# ---------------------------------------------------------------------------


def _make_ed25519_key() -> paramiko.Ed25519Key:
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption())
    return paramiko.Ed25519Key.from_private_key(io.StringIO(pem.decode()))


def _make_profile(db, archive_dir: str = "archive") -> H2HProfile:
    pid = str(uuid.uuid4())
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


def _make_record(
    db,
    profile_id: str,
    local_path: str,
    remote_path: str = "/outbox/payload.csv",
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


def _mock_sftp(remote_size: int) -> tuple[MagicMock, MagicMock]:
    mock_sftp = MagicMock(spec=paramiko.SFTPClient)
    stat_result = MagicMock()
    stat_result.st_size = remote_size
    mock_sftp.stat.return_value = stat_result
    mock_ssh = MagicMock(spec=paramiko.SSHClient)
    return mock_sftp, mock_ssh


def _make_agent(db, audit_logger=None) -> TransferAgent:
    return TransferAgent(db, passphrase="test-passphrase", audit_logger=audit_logger)


# ---------------------------------------------------------------------------
# Size match → SUCCESS + archive
# ---------------------------------------------------------------------------


class TestRunPushSizeMatch:
    """Remote size matches local size — expect SUCCESS and file archived."""

    def _run(self, db, tmpdir: str):
        archive_dir = os.path.join(tmpdir, "archive")
        local_path = os.path.join(tmpdir, "payload.csv")
        with open(local_path, "w") as fh:
            fh.write("x" * 100)

        profile = _make_profile(db, archive_dir=archive_dir)
        record = _make_record(
            db,
            profile_id=profile.id,
            local_path=local_path,
            remote_path="/outbox/payload.csv",
            local_size_b=100,
        )
        mock_sftp, mock_ssh = _mock_sftp(remote_size=100)
        agent = _make_agent(db)

        with patch.object(agent, "_open_sftp_with_client", return_value=(mock_sftp, mock_ssh)):
            result = agent.run_push(profile.id)

        db.refresh(record)
        return result, record, profile, mock_sftp, mock_ssh

    def test_result_is_success(self, db):
        with TemporaryDirectory() as tmpdir:
            result, *_ = self._run(db, tmpdir)
        assert result.success is True
        assert result.failed is False
        assert result.suppressed is False

    def test_record_status_success(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run(db, tmpdir)
        assert record.status == TransferStatus.SUCCESS

    def test_record_completed_at_set(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run(db, tmpdir)
        assert record.completed_at is not None

    def test_record_archive_path_set(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, profile, *_ = self._run(db, tmpdir)
        assert record.archive_path is not None
        assert os.path.basename(record.archive_path) == "payload.csv"
        assert record.archive_path.startswith(profile.archive_dir)

    def test_local_file_moved_to_archive(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run(db, tmpdir)
            assert not os.path.exists(record.local_path)  # type: ignore[arg-type]
            assert os.path.exists(record.archive_path)    # type: ignore[arg-type]

    def test_sftp_and_ssh_closed(self, db):
        with TemporaryDirectory() as tmpdir:
            _, _, _, mock_sftp, mock_ssh = self._run(db, tmpdir)
        mock_sftp.close.assert_called_once()
        mock_ssh.close.assert_called_once()

    def test_audit_logger_called_success(self, db):
        with TemporaryDirectory() as tmpdir:
            archive_dir = os.path.join(tmpdir, "archive")
            local_path = os.path.join(tmpdir, "payload.csv")
            with open(local_path, "w") as fh:
                fh.write("x" * 100)

            profile = _make_profile(db, archive_dir=archive_dir)
            _make_record(
                db,
                profile_id=profile.id,
                local_path=local_path,
                remote_path="/outbox/payload.csv",
                local_size_b=100,
            )
            audit = MagicMock()
            agent = _make_agent(db, audit_logger=audit)
            mock_sftp, mock_ssh = _mock_sftp(remote_size=100)

            with patch.object(agent, "_open_sftp_with_client", return_value=(mock_sftp, mock_ssh)):
                agent.run_push(profile.id)

        audit.log_transfer.assert_called_once()
        kw = audit.log_transfer.call_args.kwargs
        assert kw["outcome"] == "SUCCESS"
        assert kw["direction"] == "PUSH"
        assert kw["profile_id"] == profile.id


# ---------------------------------------------------------------------------
# Size mismatch → RETRYING + remote file removed
# ---------------------------------------------------------------------------


class TestRunPushSizeMismatch:
    """Remote size differs from local — expect RETRYING and remote file deleted."""

    def _run(self, db, tmpdir: str):
        archive_dir = os.path.join(tmpdir, "archive")
        local_path = os.path.join(tmpdir, "payload.csv")
        with open(local_path, "w") as fh:
            fh.write("x" * 100)

        profile = _make_profile(db, archive_dir=archive_dir)
        record = _make_record(
            db,
            profile_id=profile.id,
            local_path=local_path,
            remote_path="/outbox/payload.csv",
            local_size_b=100,
        )
        mock_sftp, mock_ssh = _mock_sftp(remote_size=50)  # mismatch
        agent = _make_agent(db)

        with patch.object(agent, "_open_sftp_with_client", return_value=(mock_sftp, mock_ssh)):
            result = agent.run_push(profile.id)

        db.refresh(record)
        return result, record, profile, mock_sftp, mock_ssh

    def test_result_is_failed(self, db):
        with TemporaryDirectory() as tmpdir:
            result, *_ = self._run(db, tmpdir)
        assert result.failed is True
        assert result.success is False
        assert result.suppressed is False

    def test_record_status_retrying(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run(db, tmpdir)
        assert record.status == TransferStatus.RETRYING

    def test_attempt_count_incremented(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run(db, tmpdir)
        assert record.attempt_count == 1

    def test_last_error_set(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run(db, tmpdir)
        assert record.last_error == "size mismatch"

    def test_remote_file_deleted(self, db):
        with TemporaryDirectory() as tmpdir:
            _, _, _, mock_sftp, _ = self._run(db, tmpdir)
        mock_sftp.remove.assert_called_once_with("/outbox/payload.csv")

    def test_local_file_not_moved(self, db):
        with TemporaryDirectory() as tmpdir:
            _, record, *_ = self._run(db, tmpdir)
            assert os.path.exists(record.local_path)  # type: ignore[arg-type]

    def test_sftp_and_ssh_closed(self, db):
        with TemporaryDirectory() as tmpdir:
            _, _, _, mock_sftp, mock_ssh = self._run(db, tmpdir)
        mock_sftp.close.assert_called_once()
        mock_ssh.close.assert_called_once()

    def test_audit_logger_called_failure(self, db):
        with TemporaryDirectory() as tmpdir:
            archive_dir = os.path.join(tmpdir, "archive")
            local_path = os.path.join(tmpdir, "payload.csv")
            with open(local_path, "w") as fh:
                fh.write("x" * 100)

            profile = _make_profile(db, archive_dir=archive_dir)
            _make_record(
                db,
                profile_id=profile.id,
                local_path=local_path,
                remote_path="/outbox/payload.csv",
                local_size_b=100,
            )
            audit = MagicMock()
            agent = _make_agent(db, audit_logger=audit)
            mock_sftp, mock_ssh = _mock_sftp(remote_size=50)

            with patch.object(agent, "_open_sftp_with_client", return_value=(mock_sftp, mock_ssh)):
                agent.run_push(profile.id)

        audit.log_transfer.assert_called_once()
        kw = audit.log_transfer.call_args.kwargs
        assert kw["outcome"] == "FAILURE"


# ---------------------------------------------------------------------------
# Frozen → SUPPRESSED
# ---------------------------------------------------------------------------


class TestRunPushFrozen:
    """A freeze window is active — transfer must be suppressed immediately."""

    def _insert_freeze_today(self, db) -> None:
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

    def test_result_is_suppressed(self, db):
        self._insert_freeze_today(db)
        profile = _make_profile(db)
        agent = _make_agent(db)
        result = agent.run_push(profile.id)
        assert result.suppressed is True
        assert result.success is False
        assert result.failed is False

    def test_no_sftp_connection_when_frozen(self, db):
        self._insert_freeze_today(db)
        profile = _make_profile(db)
        agent = _make_agent(db)
        with patch.object(agent, "_open_sftp_with_client") as mock_open:
            agent.run_push(profile.id)
        mock_open.assert_not_called()

    def test_audit_logger_called_suppressed(self, db):
        self._insert_freeze_today(db)
        profile = _make_profile(db)
        audit = MagicMock()
        agent = _make_agent(db, audit_logger=audit)
        agent.run_push(profile.id)
        audit.log_event.assert_called_once_with(profile.id, "SUPPRESSED")

    def test_no_transfer_record_created_when_frozen(self, db):
        self._insert_freeze_today(db)
        profile = _make_profile(db)
        agent = _make_agent(db)
        agent.run_push(profile.id)
        records = (
            db.query(TransferRecord)
            .filter(TransferRecord.profile_id == profile.id)
            .all()
        )
        assert records == []
