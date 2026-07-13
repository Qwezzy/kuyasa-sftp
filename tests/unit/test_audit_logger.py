"""
tests/unit/test_audit_logger.py — Unit tests for app.services.audit_logger.

Covers:
  - AuditLogger.log_transfer  : inserts correct row, derives event_type, never updates
  - AuditLogger.log_event     : inserts generic row
  - AuditLogger.query         : each filter individually, combined filters, empty result
  - AuditLogger.export_csv    : header row, data rows, date-range filtering, seek(0)
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.models.models import AuditLog
from app.services.audit_logger import AuditEntry, AuditLogger, AuditQuery

# ---------------------------------------------------------------------------
# Fixtures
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


@pytest.fixture()
def logger(db):
    """Return an AuditLogger bound to the test session."""
    return AuditLogger(db)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _profile_id() -> str:
    return str(uuid.uuid4())


def _dt(offset_seconds: int = 0) -> datetime:
    """Return a naive UTC datetime offset from now."""
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=offset_seconds)


# ---------------------------------------------------------------------------
# log_transfer
# ---------------------------------------------------------------------------


class TestLogTransfer:
    def test_inserts_exactly_one_row(self, db, logger):
        logger.log_transfer(
            profile_id=_profile_id(),
            direction="PUSH",
            filename="payroll.dat",
            size=1024,
            outcome="SUCCESS",
        )
        assert db.query(AuditLog).count() == 1

    def test_success_outcome_maps_to_transfer_success(self, db, logger):
        logger.log_transfer(None, "PUSH", "f.dat", 512, "SUCCESS")
        row = db.query(AuditLog).one()
        assert row.event_type == "TRANSFER_SUCCESS"

    def test_failure_outcome_maps_to_transfer_fail(self, db, logger):
        logger.log_transfer(None, "PULL", "f.dat", 512, "FAILURE", "timeout")
        row = db.query(AuditLog).one()
        assert row.event_type == "TRANSFER_FAIL"

    def test_suppressed_outcome_maps_to_suppressed(self, db, logger):
        logger.log_transfer(None, "PUSH", "f.dat", None, "SUPPRESSED")
        row = db.query(AuditLog).one()
        assert row.event_type == "SUPPRESSED"

    def test_unknown_outcome_maps_to_transfer_attempt(self, db, logger):
        logger.log_transfer(None, "PUSH", "f.dat", None, "PENDING")
        row = db.query(AuditLog).one()
        assert row.event_type == "TRANSFER_ATTEMPT"

    def test_stores_all_supplied_fields(self, db, logger):
        pid = _profile_id()
        logger.log_transfer(
            profile_id=pid,
            direction="PULL",
            filename="salary.csv",
            size=4096,
            outcome="FAILURE",
            error_msg="Connection reset",
        )
        row = db.query(AuditLog).one()
        assert row.profile_id == pid
        assert row.direction == "PULL"
        assert row.filename == "salary.csv"
        assert row.file_size_b == 4096
        assert row.outcome == "FAILURE"
        assert row.error_message == "Connection reset"

    def test_event_time_is_set_and_recent(self, db, logger):
        before = datetime.now(timezone.utc).replace(tzinfo=None)
        logger.log_transfer(None, None, None, None, "SUCCESS")
        after = datetime.now(timezone.utc).replace(tzinfo=None)
        row = db.query(AuditLog).one()
        assert before <= row.event_time <= after

    def test_multiple_calls_each_insert_a_row(self, db, logger):
        for _ in range(5):
            logger.log_transfer(None, "PUSH", "f.dat", 1, "SUCCESS")
        assert db.query(AuditLog).count() == 5

    def test_rows_are_never_updated_after_insert(self, db, logger):
        """Calling log_transfer twice must not overwrite the first row."""
        logger.log_transfer(None, "PUSH", "first.dat", 1, "SUCCESS")
        logger.log_transfer(None, "PUSH", "second.dat", 2, "FAILURE")
        filenames = {r.filename for r in db.query(AuditLog).all()}
        assert "first.dat" in filenames
        assert "second.dat" in filenames

    def test_none_profile_id_is_accepted(self, db, logger):
        logger.log_transfer(None, "PUSH", "f.dat", 1, "SUCCESS")
        row = db.query(AuditLog).one()
        assert row.profile_id is None

    def test_none_size_stored_as_null(self, db, logger):
        logger.log_transfer(None, "PUSH", "f.dat", None, "SUCCESS")
        row = db.query(AuditLog).one()
        assert row.file_size_b is None


# ---------------------------------------------------------------------------
# log_event
# ---------------------------------------------------------------------------


class TestLogEvent:
    def test_inserts_exactly_one_row(self, db, logger):
        logger.log_event(_profile_id(), "KEY_REGISTERED")
        assert db.query(AuditLog).count() == 1

    def test_stores_event_type_and_profile_id(self, db, logger):
        pid = _profile_id()
        logger.log_event(pid, "HOST_KEY_MISMATCH")
        row = db.query(AuditLog).one()
        assert row.event_type == "HOST_KEY_MISMATCH"
        assert row.profile_id == pid

    def test_stores_detail_blob(self, db, logger):
        logger.log_event(None, "FREEZE_ENTER", detail='{"window": "Month-End 2025-06"}')
        row = db.query(AuditLog).one()
        assert row.detail == '{"window": "Month-End 2025-06"}'

    def test_detail_defaults_to_none(self, db, logger):
        logger.log_event(None, "CONNECTION_TEST")
        row = db.query(AuditLog).one()
        assert row.detail is None

    def test_event_time_is_recent(self, db, logger):
        before = datetime.now(timezone.utc).replace(tzinfo=None)
        logger.log_event(None, "ALERT_SENT")
        after = datetime.now(timezone.utc).replace(tzinfo=None)
        row = db.query(AuditLog).one()
        assert before <= row.event_time <= after

    def test_transfer_fields_absent_from_generic_event(self, db, logger):
        logger.log_event(None, "PROFILE_CHANGE")
        row = db.query(AuditLog).one()
        # Fields that should not be set for a generic event
        assert row.direction is None
        assert row.filename is None
        assert row.file_size_b is None
        assert row.outcome is None
        assert row.error_message is None


# ---------------------------------------------------------------------------
# query — no-filter baseline
# ---------------------------------------------------------------------------


class TestQueryNoFilter:
    def test_returns_all_rows_when_no_filters(self, db, logger):
        for _ in range(3):
            logger.log_transfer(None, "PUSH", "f.dat", 1, "SUCCESS")
        results = logger.query(AuditQuery())
        assert len(results) == 3

    def test_returns_empty_list_when_table_empty(self, logger):
        results = logger.query(AuditQuery())
        assert results == []

    def test_results_are_audit_entry_instances(self, db, logger):
        logger.log_transfer(None, "PUSH", "f.dat", 1, "SUCCESS")
        results = logger.query(AuditQuery())
        assert all(isinstance(r, AuditEntry) for r in results)

    def test_ordered_by_event_time_ascending(self, db, logger):
        """Rows should come back oldest-first."""
        for i in range(3):
            logger.log_transfer(None, "PUSH", f"file{i}.dat", i, "SUCCESS")
        results = logger.query(AuditQuery())
        times = [r.event_time for r in results]
        assert times == sorted(times)


# ---------------------------------------------------------------------------
# query — individual filters
# ---------------------------------------------------------------------------


class TestQueryFilters:
    def _seed(self, logger, pid_a: str, pid_b: str) -> None:
        """Insert a varied set of rows for filter tests."""
        # profile A — SUCCESS transfers
        logger.log_transfer(pid_a, "PUSH", "payroll_a.dat", 100, "SUCCESS")
        logger.log_transfer(pid_a, "PUSH", "payroll_a2.dat", 200, "SUCCESS")
        # profile B — one FAILURE, one SUPPRESSED
        logger.log_transfer(pid_b, "PUSH", "payroll_b.dat", 300, "FAILURE", "timeout")
        logger.log_transfer(pid_b, "PUSH", "payroll_b.dat", 300, "SUPPRESSED")
        # generic event (no filename, no outcome)
        logger.log_event(pid_a, "FREEZE_ENTER")

    def test_filter_by_profile_id(self, db, logger):
        pid_a, pid_b = _profile_id(), _profile_id()
        self._seed(logger, pid_a, pid_b)
        results = logger.query(AuditQuery(profile_id=pid_a))
        assert all(r.profile_id == pid_a for r in results)
        assert len(results) == 3  # 2 transfers + 1 event

    def test_filter_by_outcome_success(self, db, logger):
        pid_a, pid_b = _profile_id(), _profile_id()
        self._seed(logger, pid_a, pid_b)
        results = logger.query(AuditQuery(outcome="SUCCESS"))
        assert all(r.outcome == "SUCCESS" for r in results)
        assert len(results) == 2

    def test_filter_by_outcome_failure(self, db, logger):
        pid_a, pid_b = _profile_id(), _profile_id()
        self._seed(logger, pid_a, pid_b)
        results = logger.query(AuditQuery(outcome="FAILURE"))
        assert len(results) == 1
        assert results[0].error_message == "timeout"

    def test_filter_by_filename(self, db, logger):
        pid_a, pid_b = _profile_id(), _profile_id()
        self._seed(logger, pid_a, pid_b)
        results = logger.query(AuditQuery(filename="payroll_b.dat"))
        assert len(results) == 2  # FAILURE + SUPPRESSED both use same filename
        assert all(r.filename == "payroll_b.dat" for r in results)

    def test_filter_by_date_range(self, db, logger):
        """Rows outside the date range must be excluded."""
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        far_past = now - timedelta(days=365)
        far_future = now + timedelta(days=365)

        # Insert directly to control event_time
        old_row = AuditLog(
            event_time=far_past,
            event_type="TRANSFER_SUCCESS",
            outcome="SUCCESS",
        )
        new_row = AuditLog(
            event_time=far_future,
            event_type="TRANSFER_SUCCESS",
            outcome="SUCCESS",
        )
        db.add(old_row)
        db.add(new_row)
        db.commit()

        # Query for only the last hour — should include neither extreme
        range_start = now - timedelta(hours=1)
        range_end = now + timedelta(hours=1)
        results = logger.query(AuditQuery(date_range=(range_start, range_end)))
        assert len(results) == 0

    def test_date_range_inclusive_boundaries(self, db, logger):
        """A row whose event_time exactly equals start or end must be included."""
        t0 = datetime(2024, 1, 15, 12, 0, 0)  # exact start
        t1 = datetime(2024, 1, 15, 18, 0, 0)  # exact end

        db.add(AuditLog(event_time=t0, event_type="TRANSFER_SUCCESS", outcome="SUCCESS"))
        db.add(AuditLog(event_time=t1, event_type="TRANSFER_SUCCESS", outcome="SUCCESS"))
        db.commit()

        results = logger.query(AuditQuery(date_range=(t0, t1)))
        assert len(results) == 2

    def test_combined_filters_anded(self, db, logger):
        """profile_id AND outcome together should narrow results."""
        pid_a, pid_b = _profile_id(), _profile_id()
        self._seed(logger, pid_a, pid_b)

        results = logger.query(AuditQuery(profile_id=pid_a, outcome="SUCCESS"))
        assert len(results) == 2
        assert all(r.profile_id == pid_a for r in results)
        assert all(r.outcome == "SUCCESS" for r in results)

    def test_filter_returns_empty_when_no_match(self, db, logger):
        logger.log_transfer(None, "PUSH", "f.dat", 1, "SUCCESS")
        results = logger.query(AuditQuery(outcome="FAILURE"))
        assert results == []


# ---------------------------------------------------------------------------
# export_csv
# ---------------------------------------------------------------------------


class TestExportCsv:
    def _parse_csv(self, buf: io.StringIO) -> list[dict]:
        buf.seek(0)
        reader = csv.DictReader(buf)
        return list(reader)

    def test_returns_stringio(self, logger):
        result = logger.export_csv(
            datetime(2024, 1, 1), datetime(2024, 12, 31)
        )
        assert isinstance(result, io.StringIO)

    def test_buffer_seeked_to_start(self, logger):
        buf = logger.export_csv(datetime(2024, 1, 1), datetime(2024, 12, 31))
        assert buf.tell() == 0

    def test_empty_table_produces_header_only(self, logger):
        buf = logger.export_csv(datetime(2024, 1, 1), datetime(2024, 12, 31))
        rows = self._parse_csv(buf)
        assert rows == []
        # But we can re-read to confirm header exists
        buf.seek(0)
        content = buf.read()
        assert "event_time" in content
        assert "outcome" in content

    def test_header_contains_expected_columns(self, logger):
        buf = logger.export_csv(datetime(2024, 1, 1), datetime(2024, 12, 31))
        buf.seek(0)
        first_line = buf.readline().rstrip("\r\n")
        columns = first_line.split(",")
        expected = {
            "id", "event_time", "profile_id", "event_type",
            "direction", "filename", "file_size_b",
            "outcome", "error_message", "operator", "detail",
        }
        assert expected.issubset(set(columns))

    def test_data_rows_match_date_range(self, db, logger):
        t_inside = datetime(2024, 6, 15, 10, 0, 0)
        t_outside = datetime(2023, 1, 1, 10, 0, 0)

        db.add(AuditLog(event_time=t_inside, event_type="TRANSFER_SUCCESS", outcome="SUCCESS", filename="in.dat"))
        db.add(AuditLog(event_time=t_outside, event_type="TRANSFER_SUCCESS", outcome="SUCCESS", filename="out.dat"))
        db.commit()

        buf = logger.export_csv(
            datetime(2024, 1, 1), datetime(2024, 12, 31)
        )
        rows = self._parse_csv(buf)
        assert len(rows) == 1
        assert rows[0]["filename"] == "in.dat"

    def test_each_entry_produces_one_row(self, db, logger):
        pid = _profile_id()
        for i in range(4):
            logger.log_transfer(pid, "PUSH", f"file{i}.dat", i * 100, "SUCCESS")

        start = datetime(2000, 1, 1)
        end = datetime(2100, 1, 1)
        buf = logger.export_csv(start, end)
        rows = self._parse_csv(buf)
        assert len(rows) == 4

    def test_csv_row_fields_are_correct(self, db, logger):
        pid = _profile_id()
        logger.log_transfer(pid, "PUSH", "payroll.dat", 2048, "SUCCESS")

        buf = logger.export_csv(datetime(2000, 1, 1), datetime(2100, 1, 1))
        rows = self._parse_csv(buf)
        row = rows[0]

        assert row["profile_id"] == pid
        assert row["direction"] == "PUSH"
        assert row["filename"] == "payroll.dat"
        assert row["file_size_b"] == "2048"
        assert row["outcome"] == "SUCCESS"
        assert row["event_type"] == "TRANSFER_SUCCESS"

    def test_null_fields_exported_as_empty_string(self, db, logger):
        logger.log_event(None, "FREEZE_ENTER")
        buf = logger.export_csv(datetime(2000, 1, 1), datetime(2100, 1, 1))
        rows = self._parse_csv(buf)
        row = rows[0]
        assert row["profile_id"] == ""
        assert row["direction"] == ""
        assert row["filename"] == ""
        assert row["outcome"] == ""

    def test_rows_ordered_oldest_first(self, db, logger):
        t1 = datetime(2024, 3, 1, 9, 0, 0)
        t2 = datetime(2024, 3, 2, 9, 0, 0)
        t3 = datetime(2024, 3, 3, 9, 0, 0)

        # Insert in reverse order to verify ordering
        db.add(AuditLog(event_time=t3, event_type="TRANSFER_SUCCESS", filename="c.dat"))
        db.add(AuditLog(event_time=t1, event_type="TRANSFER_SUCCESS", filename="a.dat"))
        db.add(AuditLog(event_time=t2, event_type="TRANSFER_SUCCESS", filename="b.dat"))
        db.commit()

        buf = logger.export_csv(datetime(2000, 1, 1), datetime(2100, 1, 1))
        rows = self._parse_csv(buf)
        filenames = [r["filename"] for r in rows]
        assert filenames == ["a.dat", "b.dat", "c.dat"]
