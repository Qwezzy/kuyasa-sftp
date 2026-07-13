"""
tests/unit/test_freeze_engine.py — Unit tests for app.services.freeze_engine.

Covers:
  - is_frozen: inside/outside window, multiple windows, boundary dates, empty list
  - month_end_windows: count, start/end dates, December wrap, names
  - year_end_window: start/end dates, name, year boundary
  - load_windows: filters is_active, maps ORM → dataclass, ordering
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.models.models import FreezeType, FreezeWindow as FreezeWindowORM
from app.services.freeze_engine import (
    FreezeWindowDC,
    is_frozen,
    load_windows,
    month_end_windows,
    year_end_window,
)


# ---------------------------------------------------------------------------
# In-memory SQLite fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def db():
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


def _orm_window(
    db,
    name: str,
    start: date,
    end: date,
    is_active: bool = True,
    window_type: FreezeType = FreezeType.CUSTOM,
) -> FreezeWindowORM:
    row = FreezeWindowORM(
        id=str(uuid.uuid4()),
        name=name,
        window_type=window_type,
        start_date=start,
        end_date=end,
        is_active=is_active,
        created_by="test",
    )
    db.add(row)
    db.commit()
    return row


def _dt(d: date) -> datetime:
    """Convert a date to a midnight datetime for testing."""
    return datetime(d.year, d.month, d.day, 0, 0, 0)


# ---------------------------------------------------------------------------
# is_frozen
# ---------------------------------------------------------------------------


class TestIsFrozen:
    def test_returns_false_none_for_empty_windows(self):
        frozen, w = is_frozen(_dt(date(2025, 6, 15)), [])
        assert frozen is False
        assert w is None

    def test_date_strictly_before_window_is_not_frozen(self):
        window = FreezeWindowDC("W", date(2025, 6, 21), date(2025, 7, 4))
        frozen, w = is_frozen(_dt(date(2025, 6, 20)), [window])
        assert frozen is False
        assert w is None

    def test_date_strictly_after_window_is_not_frozen(self):
        window = FreezeWindowDC("W", date(2025, 6, 21), date(2025, 7, 4))
        frozen, w = is_frozen(_dt(date(2025, 7, 5)), [window])
        assert frozen is False
        assert w is None

    def test_date_on_start_boundary_is_frozen(self):
        window = FreezeWindowDC("W", date(2025, 6, 21), date(2025, 7, 4))
        frozen, w = is_frozen(_dt(date(2025, 6, 21)), [window])
        assert frozen is True
        assert w is window

    def test_date_on_end_boundary_is_frozen(self):
        window = FreezeWindowDC("W", date(2025, 6, 21), date(2025, 7, 4))
        frozen, w = is_frozen(_dt(date(2025, 7, 4)), [window])
        assert frozen is True
        assert w is window

    def test_date_inside_window_is_frozen(self):
        window = FreezeWindowDC("W", date(2025, 6, 21), date(2025, 7, 4))
        frozen, w = is_frozen(_dt(date(2025, 6, 25)), [window])
        assert frozen is True
        assert w is window

    def test_returns_first_matching_window_when_multiple_overlap(self):
        w1 = FreezeWindowDC("W1", date(2025, 6, 21), date(2025, 7, 4))
        w2 = FreezeWindowDC("W2", date(2025, 6, 25), date(2025, 7, 10))
        frozen, w = is_frozen(_dt(date(2025, 6, 27)), [w1, w2])
        assert frozen is True
        assert w is w1  # first match wins

    def test_second_window_matches_when_first_does_not(self):
        w1 = FreezeWindowDC("W1", date(2025, 6, 21), date(2025, 7, 4))
        w2 = FreezeWindowDC("W2", date(2025, 7, 10), date(2025, 7, 20))
        frozen, w = is_frozen(_dt(date(2025, 7, 15)), [w1, w2])
        assert frozen is True
        assert w is w2

    def test_non_midnight_time_uses_calendar_date(self):
        """Time-of-day component should not affect the date comparison."""
        window = FreezeWindowDC("W", date(2025, 6, 21), date(2025, 7, 4))
        dt_noon = datetime(2025, 6, 21, 12, 0, 0)
        frozen, w = is_frozen(dt_noon, [window])
        assert frozen is True


# ---------------------------------------------------------------------------
# month_end_windows
# ---------------------------------------------------------------------------


class TestMonthEndWindows:
    def test_returns_exactly_12_windows(self):
        windows = month_end_windows(2025)
        assert len(windows) == 12

    def test_each_window_starts_on_day_21(self):
        for i, w in enumerate(month_end_windows(2025), start=1):
            assert w.start_date.day == 21, f"Window {i} start day != 21"

    def test_non_december_windows_end_on_day_4_of_next_month(self):
        windows = month_end_windows(2025)
        for i, w in enumerate(windows[:11], start=1):  # Jan–Nov
            assert w.end_date.day == 4
            assert w.end_date.month == i + 1

    def test_december_window_ends_jan_4_of_next_year(self):
        windows = month_end_windows(2025)
        dec_window = windows[11]
        assert dec_window.start_date == date(2025, 12, 21)
        assert dec_window.end_date == date(2026, 1, 4)

    def test_window_names_include_year_and_zero_padded_month(self):
        windows = month_end_windows(2025)
        assert windows[0].name == "Month-End 2025-01"
        assert windows[11].name == "Month-End 2025-12"

    def test_january_window_correct_dates(self):
        w = month_end_windows(2025)[0]
        assert w.start_date == date(2025, 1, 21)
        assert w.end_date == date(2025, 2, 4)

    def test_windows_are_freeze_window_dc_instances(self):
        for w in month_end_windows(2025):
            assert isinstance(w, FreezeWindowDC)

    def test_different_years_generate_correct_dates(self):
        windows_2024 = month_end_windows(2024)
        assert windows_2024[11].end_date == date(2025, 1, 4)  # leap year Dec → Jan

        windows_2000 = month_end_windows(2000)
        assert windows_2000[11].end_date == date(2001, 1, 4)


# ---------------------------------------------------------------------------
# year_end_window
# ---------------------------------------------------------------------------


class TestYearEndWindow:
    def test_start_date_is_oct_31(self):
        w = year_end_window(2025)
        assert w.start_date == date(2025, 10, 31)

    def test_end_date_is_jan_14_of_next_year(self):
        w = year_end_window(2025)
        assert w.end_date == date(2026, 1, 14)

    def test_name_contains_year(self):
        w = year_end_window(2025)
        assert w.name == "Year-End 2025"

    def test_is_freeze_window_dc(self):
        assert isinstance(year_end_window(2024), FreezeWindowDC)

    def test_year_boundary_wraps_correctly(self):
        w = year_end_window(1999)
        assert w.start_date == date(1999, 10, 31)
        assert w.end_date == date(2000, 1, 14)

    def test_nov_1_is_inside_year_end_window(self):
        w = year_end_window(2025)
        frozen, matched = is_frozen(_dt(date(2025, 11, 15)), [w])
        assert frozen is True

    def test_oct_30_is_outside_year_end_window(self):
        w = year_end_window(2025)
        frozen, _ = is_frozen(_dt(date(2025, 10, 30)), [w])
        assert frozen is False

    def test_jan_14_is_inside_year_end_window(self):
        w = year_end_window(2025)
        frozen, _ = is_frozen(_dt(date(2026, 1, 14)), [w])
        assert frozen is True

    def test_jan_15_is_outside_year_end_window(self):
        w = year_end_window(2025)
        frozen, _ = is_frozen(_dt(date(2026, 1, 15)), [w])
        assert frozen is False


# ---------------------------------------------------------------------------
# load_windows
# ---------------------------------------------------------------------------


class TestLoadWindows:
    def test_returns_empty_list_when_no_rows(self, db):
        result = load_windows(db)
        assert result == []

    def test_returns_active_rows_only(self, db):
        _orm_window(db, "Active", date(2025, 6, 21), date(2025, 7, 4), is_active=True)
        _orm_window(db, "Inactive", date(2025, 7, 21), date(2025, 8, 4), is_active=False)

        result = load_windows(db)
        assert len(result) == 1
        assert result[0].name == "Active"

    def test_maps_orm_to_dataclass(self, db):
        _orm_window(db, "W", date(2025, 6, 21), date(2025, 7, 4))

        result = load_windows(db)
        assert len(result) == 1
        w = result[0]
        assert isinstance(w, FreezeWindowDC)
        assert w.name == "W"
        assert w.start_date == date(2025, 6, 21)
        assert w.end_date == date(2025, 7, 4)

    def test_ordered_by_start_date_ascending(self, db):
        _orm_window(db, "Later", date(2025, 8, 21), date(2025, 9, 4))
        _orm_window(db, "Earlier", date(2025, 6, 21), date(2025, 7, 4))

        result = load_windows(db)
        assert result[0].name == "Earlier"
        assert result[1].name == "Later"

    def test_multiple_active_rows_all_returned(self, db):
        for month in range(1, 4):
            _orm_window(
                db,
                f"W-{month}",
                date(2025, month, 21),
                date(2025, month + 1, 4),
            )

        result = load_windows(db)
        assert len(result) == 3

    def test_inactive_rows_excluded_even_when_date_matches(self, db):
        """An inactive window that spans today must not be returned."""
        _orm_window(
            db, "InactiveToday", date(2020, 1, 1), date(2099, 12, 31), is_active=False
        )

        result = load_windows(db)
        assert result == []
