"""
app/services/profile_service.py — H2H Profile validation and persistence.

Provides:
  - ProfileValidationError   : raised when one or more profile fields are invalid
  - validate_profile()       : returns the set of failing field names (empty = valid)
  - save_profile()           : validate → merge/commit → emit PROFILE_CHANGE audit entry
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.models import AuditLog, H2HProfile, KeyStoreEntry


# ---------------------------------------------------------------------------
# Exception
# ---------------------------------------------------------------------------


class ProfileValidationError(Exception):
    """
    Raised by :func:`save_profile` (and optionally by callers of
    :func:`validate_profile`) when one or more H2HProfile fields are invalid.

    Parameters
    ----------
    invalid_fields:
        The set of field names that failed validation.  Never empty.
    """

    def __init__(self, invalid_fields: set[str]) -> None:
        self.invalid_fields: set[str] = invalid_fields
        super().__init__(
            f"Profile validation failed for field(s): {', '.join(sorted(invalid_fields))}"
        )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_profile(profile: H2HProfile, db: Session) -> set[str]:
    """
    Validate an :class:`~app.models.models.H2HProfile` instance against the
    business rules defined in Requirements 1.2 / 1.3.

    Parameters
    ----------
    profile:
        The profile to validate.  The instance does **not** need to be
        persisted; validation is performed purely on its attribute values.
    db:
        SQLAlchemy session used only for the ``key_ref`` look-up.

    Returns
    -------
    set[str]
        The set of field names that failed validation.
        An **empty set** means the profile is valid.

    Validation rules
    ----------------
    - ``hostname``       : non-empty string after stripping whitespace
    - ``port``           : integer in the closed interval [1, 65535]
    - ``remote_push_dir``: non-empty string after stripping whitespace
    - ``key_ref``        : UUID string that resolves to a
                           :class:`~app.models.models.KeyStoreEntry` row in the DB
    """
    failing: set[str] = set()

    # hostname — non-empty after strip
    hostname = getattr(profile, "hostname", None)
    if not isinstance(hostname, str) or not hostname.strip():
        failing.add("hostname")

    # port — integer in [1, 65535]
    port = getattr(profile, "port", None)
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        failing.add("port")

    # remote_push_dir — non-empty after strip
    remote_push_dir = getattr(profile, "remote_push_dir", None)
    if not isinstance(remote_push_dir, str) or not remote_push_dir.strip():
        failing.add("remote_push_dir")

    # key_ref — must resolve to a KeyStoreEntry row
    key_ref = getattr(profile, "key_ref", None)
    if not key_ref:
        failing.add("key_ref")
    else:
        entry = (
            db.query(KeyStoreEntry)
            .filter(KeyStoreEntry.id == key_ref)
            .first()
        )
        if entry is None:
            failing.add("key_ref")

    return failing


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def save_profile(
    profile: H2HProfile,
    operator: str,
    db: Session,
) -> None:
    """
    Validate, persist, and audit an :class:`~app.models.models.H2HProfile`.

    Steps
    -----
    1. Run :func:`validate_profile`; raise :exc:`ProfileValidationError` on
       any failure.
    2. Stamp ``updated_at`` (UTC) and ``updated_by`` (operator) on the profile.
    3. Merge the profile into the session and commit.
    4. Insert a ``PROFILE_CHANGE`` entry into :class:`~app.models.models.AuditLog`.

    Parameters
    ----------
    profile:
        The :class:`~app.models.models.H2HProfile` to save.  May be either a
        new (transient) instance or an already-managed (persistent) instance.
    operator:
        Identity string of the operator performing the change (e.g. username).
    db:
        SQLAlchemy session.  The caller retains ownership; this function
        commits once but does **not** close the session.

    Raises
    ------
    ProfileValidationError
        If one or more profile fields are invalid.
    """
    # 1. Validate
    failing = validate_profile(profile, db)
    if failing:
        raise ProfileValidationError(failing)

    # 2. Stamp metadata
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)  # naive UTC for SQLite
    profile.updated_at = now_utc
    profile.updated_by = operator

    # 3. Persist
    db.merge(profile)
    db.commit()

    # 4. Emit audit log entry (insert directly via ORM — AuditLogger may not
    #    be available at this stage; append-only writes are safe at this layer)
    audit_entry = AuditLog(
        event_time=now_utc,
        profile_id=profile.id,
        event_type="PROFILE_CHANGE",
        operator=operator,
    )
    db.add(audit_entry)
    db.commit()
