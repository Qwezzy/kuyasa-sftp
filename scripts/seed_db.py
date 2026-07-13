#!/usr/bin/env python3
"""
Seed the Kuyasa SFTP database with demo / development reference data.

Usage:
    set KUYASA_KEY_PASSPHRASE=your-passphrase
    python scripts/seed_db.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import KUYASA_KEY_PASSPHRASE  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.models.base import Base  # noqa: E402
from app.seed_data import seed_database  # noqa: E402


def main() -> None:
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        summary = seed_database(db, passphrase=KUYASA_KEY_PASSPHRASE)
        print("Database seeded successfully:")
        print(f"  Profiles: {', '.join(summary['profiles'])}")
        print(f"  New freeze windows: {summary['freeze_windows_created']}")
        print(f"  System config keys: {summary['system_config_keys']}")
    finally:
        db.close()


if __name__ == "__main__":
    main()