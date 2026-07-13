"""One-time database bootstrap for ephemeral Vercel serverless instances."""

from __future__ import annotations

import os
from pathlib import Path

from app.config import IS_VERCEL, KUYASA_KEY_PASSPHRASE


def _marker_path() -> Path:
    return Path("/tmp/kuyasa_bootstrap.done")


def ensure_vercel_runtime() -> None:
    """Create schema and seed demo data on first cold start."""
    if not IS_VERCEL:
        return

    for directory in (
        Path(os.environ.get("KEY_MATERIAL_DIR", "/tmp/key_material")),
        Path(os.environ.get("ARCHIVE_DIR", "/tmp/archive")),
        Path(os.environ.get("STAGING_DIR", "/tmp/staging")),
    ):
        directory.mkdir(parents=True, exist_ok=True)

    if _marker_path().exists():
        return

    from app.db import SessionLocal, engine
    from app.models.base import Base
    from app.models.models import H2HProfile
    from app.seed_data import seed_database

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if db.query(H2HProfile).count() == 0:
            seed_database(db, passphrase=KUYASA_KEY_PASSPHRASE)
    finally:
        db.close()

    _marker_path().touch()