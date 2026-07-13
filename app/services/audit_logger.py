"""
app/services/audit_logger.py — Append-only audit logging service.

Provides:
  - AuditQuery   : dataclass for filtering audit log entries
  - AuditEntry   : dataclass mirroring the AuditLog ORM row (returned by query/export)
  - AuditLogger  : thin write-through layer over the ``audit_log`` table

Requirements covered: 8.1, 8.2, 8.4, 8.5
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.models import AuditLog


# ---------------------------------------------------------------------------
# Data transfer objects
# ---------------------------------------------------------------------------


@dataclass
class AuditQuery:
    """
    Filters for :meth:`AuditLogger.query`.

    All fields are optional.  Omitting a field (leaving it ``None``) applies
    no restriction on that column.  All supplied filters are ANDed together.

    Parameters
    ----------
    date_range:
        A ``(start, end)`` pair of naive UTC datetimes (inclusive on both ends).
        Rows where ``event_time < start`` or ``event_time > end`` are excluded.
    profile_id:
        Exact match on the ``profile_id`` column.
    filename:
        Exact match on the ``filename`` column.
    outcome:
        Exact match on the ``outcome`` column (e.g. ``"SUCCESS"``, ``"FAILURE"``).
    """

    date_range: tuple[datetime, datetime] | None = None
    profile_id: str | None = None
    filename: str | None = None
    outcome: str | None = None


@dataclass
class AuditEntry:
    """
    Read-only representation of a single ``audit_log`` row.

    All fields mirror the :class:`~app.models.models.AuditLog` ORM columns.
    """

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


# ---------------------------------------------------------------------------
# CSV column order (used by export_csv)
# ---------------------------------------------------------------------------

_CSV_FIELDS: list[str] = [
    "id",
    "event_time",
    "profile_id",
    "event_type",
    "direction",
    "filename",
    "file_size_b",
    "outcome",
    "error_message",
    "operator",
    "detail",
]


# ---------------------------------------------------------------------------
# AuditLogger
# ---------------------------------------------------------------------------


class AuditLogger:
    """
    Thin write-through layer over the ``audit_log`` table.

    All writes are pure INSERTs; the database-level trigger prevents any
    UPDATE or DELETE, enforcing append-only semantics (Requirement 8.2).

    Parameters
    ----------
    db:
        A live SQLAlchemy :class:`~sqlalchemy.orm.Session`.  The caller
        retains ownership and is responsible for session lifecycle.
    """

    def __init__(self, db: Session) -> None:
        self._db = db

    # ------------------------------------------------------------------
    # Write helpers
    # ------------------------------------------------------------------

    def log_transfer(
        self,
        profile_id: str | None,
        direction: str | None,
        filename: str | None,
        size: int | None,
        outcome: str,
        error_msg: str | None = None,
    ) -> None:
        """
        Insert a transfer-specific audit row.

        The ``event_type`` is derived automatically from *outcome*:

        =========== ===================
        outcome     event_type
        =========== ===================
        SUCCESS     TRANSFER_SUCCESS
        FAILURE     TRANSFER_FAIL
        SUPPRESSED  SUPPRESSED
        *(other)*   TRANSFER_ATTEMPT
        =========== ===================

        Parameters
        ----------
        profile_id:
            UUID string of the H2H profile that triggered the transfer, or
            ``None`` if not associated with a specific profile.
        direction:
            ``"PUSH"`` or ``"PULL"``, or ``None``.
        filename:
            Name of the payload file being transferred, or ``None``.
        size:
            File size in bytes, or ``None`` if unknown.
        outcome:
            ``"SUCCESS"``, ``"FAILURE"``, or ``"SUPPRESSED"``.
        error_msg:
            Human-readable error description; ``None`` on success.

        Raises
        ------
        sqlalchemy.exc.SQLAlchemyError
            Propagated from the underlying session on DB failure.
        """
        _OUTCOME_TO_EVENT = {
            "SUCCESS": "TRANSFER_SUCCESS",
            "FAILURE": "TRANSFER_FAIL",
            "SUPPRESSED": "SUPPRESSED",
        }
        event_type = _OUTCOME_TO_EVENT.get(outcome, "TRANSFER_ATTEMPT")

        entry = AuditLog(
            event_time=self._now_utc(),
            profile_id=profile_id,
            event_type=event_type,
            direction=direction,
            filename=filename,
            file_size_b=size,
            outcome=outcome,
            error_message=error_msg,
        )
        self._db.add(entry)
        self._db.commit()

    def log_event(
        self,
        profile_id: str | None,
        event_type: str,
        detail: str | None = None,
    ) -> None:
        """
        Insert a generic (non-transfer) audit row.

        Use this for system events such as ``PROFILE_CHANGE``,
        ``KEY_REGISTERED``, ``FREEZE_ENTER``, ``FREEZE_EXIT``,
        ``HOST_KEY_MISMATCH``, etc.

        Parameters
        ----------
        profile_id:
            UUID string of the relevant H2H profile, or ``None``.
        event_type:
            One of the event type constants defined in the design
            (e.g. ``"KEY_REGISTERED"``, ``"HOST_KEY_MISMATCH"``).
        detail:
            Optional JSON-serialisable string providing extra context.

        Raises
        ------
        sqlalchemy.exc.SQLAlchemyError
            Propagated from the underlying session on DB failure.
        """
        entry = AuditLog(
            event_time=self._now_utc(),
            profile_id=profile_id,
            event_type=event_type,
            detail=detail,
        )
        self._db.add(entry)
        self._db.commit()

    # ------------------------------------------------------------------
    # Read helpers
    # ------------------------------------------------------------------

    def query(self, filters: AuditQuery) -> list[AuditEntry]:
        """
        Return :class:`AuditEntry` objects matching *filters*.

        All filter conditions are ANDed.  Omitted (``None``) filters impose
        no restriction.  Results are ordered by ``event_time`` ascending
        (oldest first).

        Parameters
        ----------
        filters:
            An :class:`AuditQuery` instance describing the desired subset.

        Returns
        -------
        list[AuditEntry]
            Possibly empty list of matching entries.
        """
        q = self._db.query(AuditLog)

        if filters.date_range is not None:
            start_dt, end_dt = filters.date_range
            q = q.filter(AuditLog.event_time >= start_dt)
            q = q.filter(AuditLog.event_time <= end_dt)

        if filters.profile_id is not None:
            q = q.filter(AuditLog.profile_id == filters.profile_id)

        if filters.filename is not None:
            q = q.filter(AuditLog.filename == filters.filename)

        if filters.outcome is not None:
            q = q.filter(AuditLog.outcome == filters.outcome)

        q = q.order_by(AuditLog.event_time.asc())

        return [self._orm_to_entry(row) for row in q.all()]

    def export_csv(self, start_dt: datetime, end_dt: datetime) -> io.StringIO:
        """
        Export audit log entries within a date range as CSV.

        The output buffer contains:
        - A header row with field names matching :data:`_CSV_FIELDS`.
        - One data row per matching entry, ordered by ``event_time`` ascending.

        Parameters
        ----------
        start_dt:
            Inclusive start of the date range (naive UTC datetime).
        end_dt:
            Inclusive end of the date range (naive UTC datetime).

        Returns
        -------
        io.StringIO
            In-memory buffer positioned at the start (after ``seek(0)``).
            The caller can read from it or pass it directly to an HTTP
            response.

        Notes
        -----
        This method delegates to :meth:`query` so that all filtering logic
        is centralised in one place.
        """
        entries = self.query(AuditQuery(date_range=(start_dt, end_dt)))

        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=_CSV_FIELDS,
            lineterminator="\r\n",  # RFC 4180 line endings
            extrasaction="ignore",
        )
        writer.writeheader()

        for entry in entries:
            writer.writerow(
                {
                    "id": entry.id,
                    "event_time": entry.event_time.isoformat() if entry.event_time else "",
                    "profile_id": entry.profile_id or "",
                    "event_type": entry.event_type,
                    "direction": entry.direction or "",
                    "filename": entry.filename or "",
                    "file_size_b": entry.file_size_b if entry.file_size_b is not None else "",
                    "outcome": entry.outcome or "",
                    "error_message": entry.error_message or "",
                    "operator": entry.operator or "",
                    "detail": entry.detail or "",
                }
            )

        buf.seek(0)
        return buf

    # ------------------------------------------------------------------
    # Internal utilities
    # ------------------------------------------------------------------

    @staticmethod
    def _now_utc() -> datetime:
        """Return the current UTC time as a naive datetime (SQLite-compatible)."""
        return datetime.now(timezone.utc).replace(tzinfo=None)

    @staticmethod
    def _orm_to_entry(row: AuditLog) -> AuditEntry:
        """Convert a :class:`~app.models.models.AuditLog` ORM row to an :class:`AuditEntry`."""
        return AuditEntry(
            id=row.id,
            event_time=row.event_time,
            profile_id=row.profile_id,
            event_type=row.event_type,
            direction=row.direction,
            filename=row.filename,
            file_size_b=row.file_size_b,
            outcome=row.outcome,
            error_message=row.error_message,
            operator=row.operator,
            detail=row.detail,
        )
