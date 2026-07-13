"""Smoke test: audit retention config is seeded to 7 years."""

from __future__ import annotations

import json

from tests.helpers import make_memory_db
from app.seed_data import seed_database


def test_audit_retention_years_defaults_to_seven():
    db, _ = make_memory_db()
    try:
        seed_database(db, passphrase="test-passphrase-for-dev")
        from app.models.models import SystemConfig

        row = (
            db.query(SystemConfig)
            .filter(SystemConfig.key == "audit_retention_years")
            .first()
        )
        assert row is not None
        assert json.loads(row.value) == "7"
    finally:
        db.close()