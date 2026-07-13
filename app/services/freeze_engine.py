"""
app/services/freeze_engine.py — Freeze Window Engine.

Pure-function module: no I/O dependencies, fully unit-testable.

The engine uses a lightweight dataclass (FreezeWindowDC) for all
in-memory / pure-logic operations, and bridges to the ORM model only
in load_windows().
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy.orm import Session


class FreezeWindowActiveError(Exception):
    """Raised when an ad-hoc transfer is requested during an active freeze window."""

    def __init__(self, window_name: str, end_date: date) -> None:
        self.window_name = window_name
        self.end_date = end_date
        super().__init__(
            f"Transfer blocked by freeze window '{window_name}' until {end_date.isoformat()}"
        )

# ---------------------------------------------------------------------------
# Dataclass used by the pure functions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FreezeWindowDC:
    """
    Immutable value object representing a calendar blackout range.

    Attributes
    ----------
    name:       Human-readable label, e.g. "Month-End 2025-06".
    start_date: First blocked calendar date (inclusive).
    end_date:   Last blocked calendar date (inclusive).
    """

    name: str
    start_date: date
    end_date: date


# ---------------------------------------------------------------------------
# Core predicate
# ---------------------------------------------------------------------------


def is_frozen(
    dt: datetime,
    windows: list[FreezeWindowDC],
) -> tuple[bool, FreezeWindowDC | None]:
    """
    Return ``(True, window)`` when *dt* falls within any freeze window,
    otherwise ``(False, None)``.

    Comparison is performed on the **calendar date** of *dt*; no
    timezone conversion is applied, which is correct because freeze
    windows are policy dates rather than UTC instants.

    Parameters
    ----------
    dt:
        The moment to test.
    windows:
        Collection of active freeze windows to evaluate.

    Returns
    -------
    tuple[bool, FreezeWindowDC | None]
        First element is True iff *dt.date()* is inside at least one
        window.  Second element is the first matching window, or None.
    """
    today = dt.date()
    for w in windows:
        if w.start_date <= today <= w.end_date:
            return True, w
    return False, None


# ---------------------------------------------------------------------------
# Window generators
# ---------------------------------------------------------------------------


def month_end_windows(year: int) -> list[FreezeWindowDC]:
    """
    Generate the 12 month-end freeze windows for *year*.

    Each window runs from the **21st of month M** through the **4th of
    month M+1** (inclusive).  The December window wraps into January of
    *year + 1*.

    Parameters
    ----------
    year:
        The calendar year for which to generate windows.

    Returns
    -------
    list[FreezeWindowDC]
        Exactly 12 windows, one per calendar month.
    """
    windows: list[FreezeWindowDC] = []
    for month in range(1, 13):
        start = date(year, month, 21)
        if month == 12:
            end = date(year + 1, 1, 4)
        else:
            end = date(year, month + 1, 4)
        windows.append(
            FreezeWindowDC(
                name=f"Month-End {year}-{month:02d}",
                start_date=start,
                end_date=end,
            )
        )
    return windows


def year_end_window(year: int) -> FreezeWindowDC:
    """
    Return the year-end freeze window for *year*.

    The window spans **October 31** of *year* through **January 14** of
    *year + 1* (inclusive).

    Parameters
    ----------
    year:
        The calendar year whose year-end window is required.

    Returns
    -------
    FreezeWindowDC
    """
    return FreezeWindowDC(
        name=f"Year-End {year}",
        start_date=date(year, 10, 31),
        end_date=date(year + 1, 1, 14),
    )


# ---------------------------------------------------------------------------
# Database loader
# ---------------------------------------------------------------------------


def load_windows(db: Session) -> list[FreezeWindowDC]:
    """
    Query the ``freeze_window`` table and return only active rows as
    :class:`FreezeWindowDC` instances.

    Parameters
    ----------
    db:
        An active SQLAlchemy session.

    Returns
    -------
    list[FreezeWindowDC]
        One entry per ``is_active=True`` row in ``freeze_window``,
        ordered by ``start_date`` ascending.
    """
    # Import here to avoid a circular dependency at module load time.
    from app.models.models import FreezeWindow as FreezeWindowORM  # noqa: PLC0415

    rows = (
        db.query(FreezeWindowORM)
        .filter(FreezeWindowORM.is_active.is_(True))
        .order_by(FreezeWindowORM.start_date)
        .all()
    )
    return [
        FreezeWindowDC(
            name=row.name,
            start_date=row.start_date
            if isinstance(row.start_date, date)
            else row.start_date.date(),  # handle DateTime columns
            end_date=row.end_date
            if isinstance(row.end_date, date)
            else row.end_date.date(),
        )
        for row in rows
    ]
