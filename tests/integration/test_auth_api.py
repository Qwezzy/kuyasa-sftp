"""Integration tests for auth config and protected routes."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app


def test_auth_config_is_public():
    app = create_app(start_scheduler=False)
    client = TestClient(app)

    response = client.get("/api/v1/auth/config")
    assert response.status_code == 200
    assert "auth_mode" in response.json()


def test_dashboard_requires_auth():
    app = create_app(start_scheduler=False)
    client = TestClient(app)

    response = client.get("/api/v1/dashboard")
    assert response.status_code == 401