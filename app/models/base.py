"""
app/models/base.py — SQLAlchemy declarative base for all ORM models.
"""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Shared declarative base; all ORM models inherit from this class."""
    pass
