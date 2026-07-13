"""Integration tests for GET /api/v1/dashboard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models.models import TransferStatus
from app.seed_data import STANDARD_BANK_TEST_ID
from tests.helpers import make_transfer_record


def test_dashboard_requires_auth(db):
    from app.db import get_db
    from app.main import create_app
    from fastapi.testclient import TestClient

    application = create_app(start_scheduler=False)

    def override_get_db():
        try:
            yield db
        finally:
            pass

    application.dependency_overrides[get_db] = override_get_db

    with TestClient(application) as client:
        response = client.get("/api/v1/dashboard")

    assert response.status_code in (401, 403)


def test_dashboard_lists_seeded_profiles(seeded_client):
    response = seeded_client.get("/api/v1/dashboard")
    assert response.status_code == 200
    data = response.json()
    assert len(data["profiles"]) == 3
    names = {p["bank_name"] for p in data["profiles"]}
    assert "Standard Bank (Test)" in names
    assert "Postbank" in names


def test_dashboard_shows_most_recent_transfer(seeded_client, seeded_db):
    profile_id = STANDARD_BANK_TEST_ID
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    make_transfer_record(
        seeded_db,
        profile_id=profile_id,
        local_path="/tmp/old.csv",
        remote_path="/outbox/old.csv",
        status=TransferStatus.SUCCESS,
        queued_at=now - timedelta(hours=2),
        completed_at=now - timedelta(hours=2),
    )
    make_transfer_record(
        seeded_db,
        profile_id=profile_id,
        local_path="/tmp/new.csv",
        remote_path="/outbox/new.csv",
        status=TransferStatus.FAILED,
        queued_at=now,
        completed_at=now,
        is_acknowledged=False,
    )

    response = seeded_client.get("/api/v1/dashboard")
    assert response.status_code == 200

    profile = next(
        p for p in response.json()["profiles"] if p["profile_id"] == profile_id
    )
    assert profile["last_transfer_outcome"] == "FAILURE"
    assert profile["highlight_failure"] is True


def test_acknowledge_clears_highlight(seeded_client, seeded_db):
    profile_id = STANDARD_BANK_TEST_ID
    record = make_transfer_record(
        seeded_db,
        profile_id=profile_id,
        local_path="/tmp/fail.csv",
        remote_path="/outbox/fail.csv",
        status=TransferStatus.FAILED,
        is_acknowledged=False,
    )

    before = seeded_client.get("/api/v1/dashboard").json()
    profile_before = next(
        p for p in before["profiles"] if p["profile_id"] == profile_id
    )
    assert profile_before["highlight_failure"] is True

    ack = seeded_client.post(f"/api/v1/transfers/{record.id}/acknowledge")
    assert ack.status_code == 200

    after = seeded_client.get("/api/v1/dashboard").json()
    profile_after = next(
        p for p in after["profiles"] if p["profile_id"] == profile_id
    )
    assert profile_after["highlight_failure"] is False