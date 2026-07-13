"""Integration tests for profile CRUD endpoints."""

from __future__ import annotations

from app.seed_data import STANDARD_BANK_TEST_ID


def test_list_profiles(seeded_client):
    response = seeded_client.get("/api/v1/profiles")
    assert response.status_code == 200
    assert len(response.json()) == 3


def test_get_seeded_standard_bank_profile(seeded_client):
    response = seeded_client.get("/api/v1/profiles")
    profiles = response.json()
    sb_test = next(p for p in profiles if p["id"] == STANDARD_BANK_TEST_ID)
    assert sb_test["hostname"] == "h2htest.standardbank.co.za"
    assert sb_test["transfer_mode"] == "PUSH_PUSH"