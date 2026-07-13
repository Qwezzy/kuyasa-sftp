"""
tests/unit/test_profile_service.py — Unit tests for app.services.profile_service.

Covers:
  - validate_profile: valid profiles, each individual invalid field, key_ref lookup
  - ProfileValidationError: exception carries the correct field set
  - save_profile: persists profile, stamps updated_at / updated_by, emits audit entry
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.models.models import AuditLog, H2HProfile, KeyStoreEntry, TransferMode
from app.services.profile_service import (
    ProfileValidationError,
    save_profile,
    validate_profile,
)

# ---------------------------------------------------------------------------
# In-memory SQLite test fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def db():
    """Yield a fresh in-memory SQLite session for each test."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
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


def _make_key_entry(db, profile_id: str) -> KeyStoreEntry:
    """Insert a minimal KeyStoreEntry and return it."""
    entry = KeyStoreEntry(
        id=str(uuid.uuid4()),
        profile_id=profile_id,
        encrypted_key_blob=b"dummy-encrypted-blob",
        key_algorithm="ED25519",
        host_fingerprint="aa:bb:cc:dd",
        public_key_openssh="ssh-ed25519 AAAA...",
    )
    db.add(entry)
    db.commit()
    return entry


def _make_profile(key_ref: str = "") -> H2HProfile:
    """Return a valid H2HProfile in-memory (not persisted)."""
    profile_id = str(uuid.uuid4())
    return H2HProfile(
        id=profile_id,
        bank_name="Test Bank",
        hostname="sftp.example.com",
        port=22,
        remote_push_dir="/Outbox",
        transfer_mode=TransferMode.PUSH,
        key_ref=key_ref,
        compression=False,
        max_retries=3,
        retry_backoff_s=30,
        archive_dir="archive/",
        staging_dir="staging/",
        cron_expressions=[],
        is_active=True,
        updated_by="",
    )


# ---------------------------------------------------------------------------
# validate_profile — happy path
# ---------------------------------------------------------------------------


class TestValidateProfileValid:
    def test_returns_empty_set_for_valid_profile(self, db):
        """A fully valid profile should yield no failing fields."""
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id

        failing = validate_profile(profile, db)

        assert failing == set()

    def test_hostname_with_surrounding_whitespace_is_valid(self, db):
        """Leading/trailing whitespace on hostname should not trigger failure
        — the rule is 'non-empty after strip', not 'no whitespace'."""
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.hostname = "  sftp.example.com  "

        failing = validate_profile(profile, db)

        assert "hostname" not in failing

    def test_port_boundaries_1_and_65535_are_valid(self, db):
        """Ports 1 and 65535 are both within the valid range."""
        entry_for_1 = None
        entry_for_65535 = None

        for port in (1, 65535):
            profile = _make_profile()
            entry = _make_key_entry(db, profile.id)
            profile.key_ref = entry.id
            profile.port = port
            failing = validate_profile(profile, db)
            assert "port" not in failing, f"Port {port} should be valid"

    def test_remote_push_dir_with_whitespace_is_valid(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.remote_push_dir = "  /Outbox  "

        failing = validate_profile(profile, db)

        assert "remote_push_dir" not in failing


# ---------------------------------------------------------------------------
# validate_profile — individual field failures
# ---------------------------------------------------------------------------


class TestValidateProfileInvalidFields:
    def test_empty_hostname_rejected(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.hostname = ""

        failing = validate_profile(profile, db)

        assert "hostname" in failing

    def test_whitespace_only_hostname_rejected(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.hostname = "   "

        failing = validate_profile(profile, db)

        assert "hostname" in failing

    def test_port_zero_rejected(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.port = 0

        failing = validate_profile(profile, db)

        assert "port" in failing

    def test_port_65536_rejected(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.port = 65536

        failing = validate_profile(profile, db)

        assert "port" in failing

    def test_negative_port_rejected(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.port = -1

        failing = validate_profile(profile, db)

        assert "port" in failing

    def test_boolean_port_rejected(self, db):
        """True/False are bools (subclass of int) but must be rejected."""
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.port = True  # bool subclasses int; value is 1 but type is bool

        failing = validate_profile(profile, db)

        assert "port" in failing

    def test_string_port_rejected(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.port = "22"  # type: ignore[assignment]

        failing = validate_profile(profile, db)

        assert "port" in failing

    def test_empty_remote_push_dir_rejected(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.remote_push_dir = ""

        failing = validate_profile(profile, db)

        assert "remote_push_dir" in failing

    def test_whitespace_only_remote_push_dir_rejected(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.remote_push_dir = "   "

        failing = validate_profile(profile, db)

        assert "remote_push_dir" in failing

    def test_nonexistent_key_ref_rejected(self, db):
        profile = _make_profile()
        profile.key_ref = str(uuid.uuid4())  # random UUID with no matching row

        failing = validate_profile(profile, db)

        assert "key_ref" in failing

    def test_empty_key_ref_rejected(self, db):
        profile = _make_profile()
        profile.key_ref = ""

        failing = validate_profile(profile, db)

        assert "key_ref" in failing

    def test_multiple_invalid_fields_all_reported(self, db):
        """All failing fields must be reported — not just the first one."""
        profile = _make_profile()
        profile.hostname = ""
        profile.port = 0
        profile.remote_push_dir = "   "
        profile.key_ref = str(uuid.uuid4())  # non-existent

        failing = validate_profile(profile, db)

        assert failing == {"hostname", "port", "remote_push_dir", "key_ref"}

    def test_only_actually_failing_fields_reported(self, db):
        """Only fields that fail should be in the result — not extra names."""
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        profile.hostname = ""  # only hostname is invalid

        failing = validate_profile(profile, db)

        assert failing == {"hostname"}


# ---------------------------------------------------------------------------
# ProfileValidationError
# ---------------------------------------------------------------------------


class TestProfileValidationError:
    def test_carries_invalid_fields(self):
        fields = {"hostname", "port"}
        exc = ProfileValidationError(fields)
        assert exc.invalid_fields == fields

    def test_str_includes_field_names(self):
        exc = ProfileValidationError({"hostname"})
        assert "hostname" in str(exc)

    def test_is_exception_subclass(self):
        assert issubclass(ProfileValidationError, Exception)


# ---------------------------------------------------------------------------
# save_profile
# ---------------------------------------------------------------------------


class TestSaveProfile:
    def test_persists_new_profile(self, db):
        """A valid profile is inserted and retrievable after save."""
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id

        save_profile(profile, operator="alice", db=db)

        saved = db.query(H2HProfile).filter(H2HProfile.id == profile.id).first()
        assert saved is not None
        assert saved.hostname == "sftp.example.com"

    def test_stamps_updated_by(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id

        save_profile(profile, operator="bob", db=db)

        saved = db.query(H2HProfile).filter(H2HProfile.id == profile.id).first()
        assert saved.updated_by == "bob"

    def test_stamps_updated_at_as_recent_utc(self, db):
        before = datetime.now(timezone.utc).replace(tzinfo=None)
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id

        save_profile(profile, operator="carol", db=db)

        after = datetime.now(timezone.utc).replace(tzinfo=None)
        saved = db.query(H2HProfile).filter(H2HProfile.id == profile.id).first()
        assert before <= saved.updated_at <= after

    def test_emits_audit_log_entry(self, db):
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id

        save_profile(profile, operator="dave", db=db)

        audit_rows = db.query(AuditLog).all()
        assert len(audit_rows) == 1
        row = audit_rows[0]
        assert row.event_type == "PROFILE_CHANGE"
        assert row.profile_id == profile.id
        assert row.operator == "dave"

    def test_audit_entry_has_utc_timestamp(self, db):
        before = datetime.now(timezone.utc).replace(tzinfo=None)
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id

        save_profile(profile, operator="eve", db=db)

        after = datetime.now(timezone.utc).replace(tzinfo=None)
        row = db.query(AuditLog).first()
        assert before <= row.event_time <= after

    def test_raises_on_invalid_profile(self, db):
        profile = _make_profile()
        profile.hostname = ""  # invalid

        with pytest.raises(ProfileValidationError) as exc_info:
            save_profile(profile, operator="frank", db=db)

        assert "hostname" in exc_info.value.invalid_fields

    def test_no_profile_persisted_on_validation_failure(self, db):
        profile = _make_profile()
        profile.port = 0  # invalid

        with pytest.raises(ProfileValidationError):
            save_profile(profile, operator="grace", db=db)

        count = db.query(H2HProfile).filter(H2HProfile.id == profile.id).count()
        assert count == 0

    def test_no_audit_entry_on_validation_failure(self, db):
        profile = _make_profile()
        profile.remote_push_dir = ""  # invalid

        with pytest.raises(ProfileValidationError):
            save_profile(profile, operator="henry", db=db)

        assert db.query(AuditLog).count() == 0

    def test_updates_existing_profile(self, db):
        """Calling save_profile twice on the same ID should update, not duplicate."""
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id
        save_profile(profile, operator="irene", db=db)

        profile.hostname = "sftp.updated.example.com"
        save_profile(profile, operator="irene", db=db)

        rows = db.query(H2HProfile).filter(H2HProfile.id == profile.id).all()
        assert len(rows) == 1
        assert rows[0].hostname == "sftp.updated.example.com"

    def test_each_save_emits_one_audit_entry(self, db):
        """Each call to save_profile should add exactly one new audit row."""
        profile = _make_profile()
        entry = _make_key_entry(db, profile.id)
        profile.key_ref = entry.id

        save_profile(profile, operator="jake", db=db)
        save_profile(profile, operator="jake", db=db)

        assert db.query(AuditLog).count() == 2
