"""
migrations/env.py — Alembic environment configuration.

This module is executed by Alembic for both online migrations (connecting to a
live database) and offline migrations (generating SQL scripts). It imports the
SQLAlchemy metadata from ``app.models`` so that Alembic can auto-detect schema
changes when ``--autogenerate`` is used.
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# ---------------------------------------------------------------------------
# Make sure the project root is on sys.path so `app.*` imports work when
# Alembic is invoked from the command line.
# ---------------------------------------------------------------------------
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# ---------------------------------------------------------------------------
# Import metadata AFTER adjusting sys.path.
# We must import all model modules so their tables are registered on Base.metadata.
# ---------------------------------------------------------------------------
from app.models.base import Base  # noqa: E402
import app.models.models  # noqa: F401, E402  (registers all ORM classes)

# ---------------------------------------------------------------------------
# Alembic Config object — gives access to values in alembic.ini.
# ---------------------------------------------------------------------------
config = context.config

# Override the sqlalchemy.url from the application config (not from alembic.ini)
# so that migrations always use the same database as the running service.
# We deliberately do NOT import app.config here to avoid triggering the
# mandatory-env-var check during test runs; instead we read the env var directly.
_database_url = os.environ.get("DATABASE_URL", "sqlite:///./kuyasa_sftp.db")
config.set_main_option("sqlalchemy.url", _database_url)

# Interpret the config file for Python logging, if present.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


# ---------------------------------------------------------------------------
# Run migrations in "offline" mode (no live DB connection; emit SQL only).
# ---------------------------------------------------------------------------


def run_migrations_offline() -> None:
    """Run migrations without a DBAPI connection."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


# ---------------------------------------------------------------------------
# Run migrations in "online" mode (live DB connection).
# ---------------------------------------------------------------------------


def run_migrations_online() -> None:
    """Run migrations with an active DBAPI connection."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        # Enable foreign-key enforcement for SQLite.
        if _database_url.startswith("sqlite"):
            connection.execute(
                __import__("sqlalchemy").text("PRAGMA foreign_keys=ON")
            )

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
