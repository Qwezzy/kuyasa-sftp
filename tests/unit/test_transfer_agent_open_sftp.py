"""
tests/unit/test_transfer_agent_open_sftp.py
— Unit tests for TransferAgent._open_sftp and _verify_fingerprint (task 6.1).

Covers:
  - _compute_fingerprint: correct colon-separated MD5 format
  - _verify_fingerprint: passes silently on match, raises + audits + notifies on mismatch
  - _open_sftp: happy-path wiring, fingerprint mismatch propagation,
    transport-unavailable guard, connect exception cleanup
"""

from __future__ import annotations

import hashlib
import io
import uuid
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
from app.models.models import AuditLog, H2HProfile, KeyStoreEntry, TransferMode
from app.services.key_store import KeyStore, _pem_bytes_from_pkey
from app.services.transfer_agent import HostKeyMismatchError, TransferAgent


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
# Key generation helpers (paramiko 5.x — no Ed25519Key.generate())
# ---------------------------------------------------------------------------


def _make_ed25519_key() -> paramiko.Ed25519Key:
    """Generate a fresh Ed25519 paramiko key via the cryptography library."""
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption())
    return paramiko.Ed25519Key.from_private_key(io.StringIO(pem.decode()))


def _fingerprint_of(key: paramiko.PKey) -> str:
    """Compute the expected colon-separated MD5 fingerprint for *key*."""
    raw = hashlib.md5(key.asbytes()).hexdigest()
    return ":".join(raw[i : i + 2] for i in range(0, len(raw), 2))


# ---------------------------------------------------------------------------
# Test agent / profile factory helpers
# ---------------------------------------------------------------------------


def _make_agent(db, audit_logger=None, notification_service=None) -> TransferAgent:
    return TransferAgent(
        db,
        passphrase="test-passphrase",
        audit_logger=audit_logger,
        notification_service=notification_service,
    )


def _make_profile(db, profile_id: str | None = None, fingerprint: str = "") -> H2HProfile:
    """
    Create and persist a minimal H2HProfile + KeyStoreEntry.

    A temporary directory is used for the salt file so that each fixture call
    gets a fresh KeyStore derivation without touching the real key_material/.
    """
    pid = profile_id or str(uuid.uuid4())

    with TemporaryDirectory() as tmpdir:
        salt_path = Path(tmpdir) / "salt.bin"
        ks = KeyStore(db, passphrase="test-passphrase", salt_path=salt_path)

        # Generate a real Ed25519 key and store it.
        key = _make_ed25519_key()
        pem_bytes = _pem_bytes_from_pkey(key)

        # Insert the H2HProfile row first (no FK constraint in SQLite in-memory
        # but we still provide a valid structure).
        profile = H2HProfile(
            id=pid,
            bank_name="Test Bank",
            hostname="sftp.test.example.com",
            port=22,
            remote_push_dir="/outbox",
            transfer_mode=TransferMode.PUSH,
            key_ref=pid,  # updated below after KeyStoreEntry is created
            compression=False,
            max_retries=3,
            retry_backoff_s=30,
            archive_dir="archive",
            staging_dir="staging",
            cron_expressions=[],
            updated_by="test",
        )
        db.add(profile)
        db.commit()

        ks.store_private_key(pid, pem_bytes)
        if fingerprint:
            ks.store_fingerprint(pid, fingerprint)

        # Point key_ref at the new KeyStoreEntry.
        entry = (
            db.query(KeyStoreEntry)
            .filter(KeyStoreEntry.profile_id == pid)
            .first()
        )
        profile.key_ref = entry.id
        db.commit()

    return db.query(H2HProfile).filter(H2HProfile.id == pid).first()


# ---------------------------------------------------------------------------
# _compute_fingerprint
# ---------------------------------------------------------------------------


class TestComputeFingerprint:
    def test_format_is_colon_separated_hex_pairs(self, db):
        agent = _make_agent(db)
        key = _make_ed25519_key()
        fp = agent._compute_fingerprint(key)

        parts = fp.split(":")
        assert len(parts) == 16, f"Expected 16 pairs, got {len(parts)}: {fp!r}"
        for part in parts:
            assert len(part) == 2
            assert all(c in "0123456789abcdef" for c in part)

    def test_matches_expected_md5(self, db):
        agent = _make_agent(db)
        key = _make_ed25519_key()
        expected = _fingerprint_of(key)
        assert agent._compute_fingerprint(key) == expected

    def test_different_keys_produce_different_fingerprints(self, db):
        agent = _make_agent(db)
        k1 = _make_ed25519_key()
        k2 = _make_ed25519_key()
        assert agent._compute_fingerprint(k1) != agent._compute_fingerprint(k2)

    def test_same_key_is_deterministic(self, db):
        agent = _make_agent(db)
        key = _make_ed25519_key()
        assert agent._compute_fingerprint(key) == agent._compute_fingerprint(key)


# ---------------------------------------------------------------------------
# _verify_fingerprint
# ---------------------------------------------------------------------------


class TestVerifyFingerprint:
    def _make_transport_with_key(self, key: paramiko.PKey) -> MagicMock:
        transport = MagicMock(spec=paramiko.Transport)
        transport.get_remote_server_key.return_value = key
        return transport

    def test_passes_silently_on_matching_fingerprint(self, db):
        agent = _make_agent(db)
        key = _make_ed25519_key()
        expected_fp = _fingerprint_of(key)
        transport = self._make_transport_with_key(key)
        client = MagicMock(spec=paramiko.SSHClient)

        # Should not raise
        agent._verify_fingerprint(transport, expected_fp, "profile-1", client)
        client.close.assert_not_called()

    def test_raises_host_key_mismatch_error_on_mismatch(self, db):
        agent = _make_agent(db)
        key_actual = _make_ed25519_key()
        key_different = _make_ed25519_key()
        expected_fp = _fingerprint_of(key_different)  # stored != actual
        transport = self._make_transport_with_key(key_actual)
        client = MagicMock(spec=paramiko.SSHClient)

        with pytest.raises(HostKeyMismatchError) as exc_info:
            agent._verify_fingerprint(transport, expected_fp, "p1", client)

        err = exc_info.value
        assert err.actual_fp == _fingerprint_of(key_actual)
        assert err.expected_fp == expected_fp

    def test_closes_client_on_mismatch(self, db):
        agent = _make_agent(db)
        key_actual = _make_ed25519_key()
        key_different = _make_ed25519_key()
        expected_fp = _fingerprint_of(key_different)
        transport = self._make_transport_with_key(key_actual)
        client = MagicMock(spec=paramiko.SSHClient)

        with pytest.raises(HostKeyMismatchError):
            agent._verify_fingerprint(transport, expected_fp, "p1", client)

        client.close.assert_called_once()

    def test_writes_audit_log_via_orm_fallback_on_mismatch(self, db):
        """When no AuditLogger is injected, a row is written directly to DB."""
        agent = _make_agent(db, audit_logger=None)
        key_actual = _make_ed25519_key()
        key_different = _make_ed25519_key()
        expected_fp = _fingerprint_of(key_different)
        transport = self._make_transport_with_key(key_actual)
        client = MagicMock(spec=paramiko.SSHClient)
        pid = "audit-test-profile"

        with pytest.raises(HostKeyMismatchError):
            agent._verify_fingerprint(transport, expected_fp, pid, client)

        entries = (
            db.query(AuditLog)
            .filter(AuditLog.event_type == "HOST_KEY_MISMATCH")
            .all()
        )
        assert len(entries) == 1
        assert entries[0].profile_id == pid

    def test_calls_audit_logger_log_event_on_mismatch(self, db):
        audit_logger = MagicMock()
        agent = _make_agent(db, audit_logger=audit_logger)
        key_actual = _make_ed25519_key()
        key_different = _make_ed25519_key()
        expected_fp = _fingerprint_of(key_different)
        transport = self._make_transport_with_key(key_actual)
        client = MagicMock(spec=paramiko.SSHClient)

        with pytest.raises(HostKeyMismatchError):
            agent._verify_fingerprint(transport, expected_fp, "p1", client)

        audit_logger.log_event.assert_called_once()
        call_kwargs = audit_logger.log_event.call_args.kwargs
        assert call_kwargs.get("event_type") == "HOST_KEY_MISMATCH"

    def test_calls_notification_service_on_mismatch(self, db):
        ns = MagicMock()
        agent = _make_agent(db, notification_service=ns)
        key_actual = _make_ed25519_key()
        key_different = _make_ed25519_key()
        expected_fp = _fingerprint_of(key_different)
        transport = self._make_transport_with_key(key_actual)
        client = MagicMock(spec=paramiko.SSHClient)

        with pytest.raises(HostKeyMismatchError):
            agent._verify_fingerprint(transport, expected_fp, "p1", client)

        ns.send_alert.assert_called_once_with(
            profile_id="p1", event="HOST_KEY_MISMATCH"
        )

    def test_notification_service_not_called_on_match(self, db):
        ns = MagicMock()
        agent = _make_agent(db, notification_service=ns)
        key = _make_ed25519_key()
        expected_fp = _fingerprint_of(key)
        transport = self._make_transport_with_key(key)
        client = MagicMock(spec=paramiko.SSHClient)

        agent._verify_fingerprint(transport, expected_fp, "p1", client)
        ns.send_alert.assert_not_called()

    def test_error_message_contains_both_fingerprints(self, db):
        agent = _make_agent(db)
        key_actual = _make_ed25519_key()
        key_different = _make_ed25519_key()
        actual_fp = _fingerprint_of(key_actual)
        expected_fp = _fingerprint_of(key_different)
        transport = self._make_transport_with_key(key_actual)
        client = MagicMock(spec=paramiko.SSHClient)

        with pytest.raises(HostKeyMismatchError) as exc_info:
            agent._verify_fingerprint(transport, expected_fp, "p1", client)

        msg = str(exc_info.value)
        assert expected_fp in msg
        assert actual_fp in msg


# ---------------------------------------------------------------------------
# _open_sftp — integration with mocked paramiko SSHClient and KeyStore
# ---------------------------------------------------------------------------


def _make_open_sftp_mocks(server_key: paramiko.PKey):
    """Return (mock_client, mock_transport, mock_sftp) wired up for _open_sftp tests."""
    mock_sftp = MagicMock(spec=paramiko.SFTPClient)
    mock_transport = MagicMock(spec=paramiko.Transport)
    mock_transport.get_remote_server_key.return_value = server_key
    mock_client = MagicMock(spec=paramiko.SSHClient)
    mock_client.get_transport.return_value = mock_transport
    mock_client.open_sftp.return_value = mock_sftp
    return mock_client, mock_transport, mock_sftp


class TestOpenSftp:
    """
    These tests mock both ``paramiko.SSHClient`` and ``KeyStore`` so that no
    real network connection or Fernet decryption is attempted.  The focus is
    on the SSH connection wiring and fingerprint verification orchestration.
    """

    def _patch_keystore(self, private_key: paramiko.PKey, fingerprint: str):
        """
        Return a context manager that patches KeyStore inside transfer_agent
        to return *private_key* from load_private_key and *fingerprint* from
        get_fingerprint — bypassing Fernet entirely.
        """
        mock_ks = MagicMock()
        mock_ks.load_private_key.return_value = private_key
        mock_ks.get_fingerprint.return_value = fingerprint
        return patch(
            "app.services.transfer_agent.KeyStore", return_value=mock_ks
        )

    def test_returns_sftp_client_on_successful_connection(self, db):
        profile = _make_profile(db)
        server_key = _make_ed25519_key()
        correct_fp = _fingerprint_of(server_key)
        mock_client, _, mock_sftp = _make_open_sftp_mocks(server_key)

        agent = _make_agent(db)

        with self._patch_keystore(server_key, correct_fp):
            with patch("paramiko.SSHClient", return_value=mock_client):
                result = agent._open_sftp(profile)

        assert result is mock_sftp

    def test_connect_called_with_correct_params(self, db):
        profile = _make_profile(db)
        server_key = _make_ed25519_key()
        correct_fp = _fingerprint_of(server_key)
        mock_client, _, _ = _make_open_sftp_mocks(server_key)

        agent = _make_agent(db)

        with self._patch_keystore(server_key, correct_fp):
            with patch("paramiko.SSHClient", return_value=mock_client):
                agent._open_sftp(profile)

        connect_kwargs = mock_client.connect.call_args.kwargs
        assert connect_kwargs["hostname"] == profile.hostname
        assert connect_kwargs["port"] == profile.port
        assert connect_kwargs["look_for_keys"] is False
        assert connect_kwargs["allow_agent"] is False
        assert "pkey" in connect_kwargs

    def test_reject_policy_set_on_client(self, db):
        """RejectPolicy must be applied before connect is called."""
        profile = _make_profile(db)
        server_key = _make_ed25519_key()
        correct_fp = _fingerprint_of(server_key)
        mock_client, _, _ = _make_open_sftp_mocks(server_key)

        agent = _make_agent(db)

        with self._patch_keystore(server_key, correct_fp):
            with patch("paramiko.SSHClient", return_value=mock_client):
                agent._open_sftp(profile)

        mock_client.set_missing_host_key_policy.assert_called_once()
        policy_arg = mock_client.set_missing_host_key_policy.call_args.args[0]
        assert isinstance(policy_arg, paramiko.client.RejectPolicy)

    def test_raises_host_key_mismatch_error_on_fp_mismatch(self, db):
        profile = _make_profile(db)
        server_key = _make_ed25519_key()
        different_key = _make_ed25519_key()
        wrong_fp = _fingerprint_of(different_key)  # stored fp doesn't match server key
        mock_client, _, _ = _make_open_sftp_mocks(server_key)

        agent = _make_agent(db)

        with self._patch_keystore(server_key, wrong_fp):
            with patch("paramiko.SSHClient", return_value=mock_client):
                with pytest.raises(HostKeyMismatchError):
                    agent._open_sftp(profile)

    def test_closes_client_when_transport_is_none(self, db):
        profile = _make_profile(db)
        private_key = _make_ed25519_key()

        mock_client = MagicMock(spec=paramiko.SSHClient)
        mock_client.get_transport.return_value = None

        agent = _make_agent(db)

        with self._patch_keystore(private_key, "any-fp"):
            with patch("paramiko.SSHClient", return_value=mock_client):
                with pytest.raises(paramiko.SSHException):
                    agent._open_sftp(profile)

        mock_client.close.assert_called()

    def test_closes_client_on_connect_exception(self, db):
        profile = _make_profile(db)
        private_key = _make_ed25519_key()

        mock_client = MagicMock(spec=paramiko.SSHClient)
        mock_client.connect.side_effect = paramiko.AuthenticationException("auth fail")

        agent = _make_agent(db)

        with self._patch_keystore(private_key, "any-fp"):
            with patch("paramiko.SSHClient", return_value=mock_client):
                with pytest.raises(paramiko.AuthenticationException):
                    agent._open_sftp(profile)

        mock_client.close.assert_called()

    def test_open_sftp_called_after_fingerprint_verified(self, db):
        """open_sftp() must only be reached after fingerprint check passes."""
        profile = _make_profile(db)
        server_key = _make_ed25519_key()
        correct_fp = _fingerprint_of(server_key)
        mock_client, _, mock_sftp = _make_open_sftp_mocks(server_key)

        agent = _make_agent(db)

        with self._patch_keystore(server_key, correct_fp):
            with patch("paramiko.SSHClient", return_value=mock_client):
                result = agent._open_sftp(profile)

        mock_client.open_sftp.assert_called_once()
        assert result is mock_sftp

    def test_open_sftp_not_called_on_fingerprint_mismatch(self, db):
        """open_sftp() must NOT be called when fingerprint does not match."""
        profile = _make_profile(db)
        server_key = _make_ed25519_key()
        different_key = _make_ed25519_key()
        wrong_fp = _fingerprint_of(different_key)

        mock_transport = MagicMock(spec=paramiko.Transport)
        mock_transport.get_remote_server_key.return_value = server_key
        mock_client = MagicMock(spec=paramiko.SSHClient)
        mock_client.get_transport.return_value = mock_transport

        agent = _make_agent(db)

        with self._patch_keystore(server_key, wrong_fp):
            with patch("paramiko.SSHClient", return_value=mock_client):
                with pytest.raises(HostKeyMismatchError):
                    agent._open_sftp(profile)

        mock_client.open_sftp.assert_not_called()
