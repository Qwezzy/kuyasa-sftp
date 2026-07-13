"""Auth configuration and static bearer tests."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app


def test_auth_config_endpoint():
    app = create_app(start_scheduler=False)
    client = TestClient(app)

    response = client.get("/api/v1/auth/config")
    assert response.status_code == 200
    body = response.json()
    assert body["auth_mode"] == "static"
    assert body["entra_enabled"] is False


def test_static_bearer_rejects_invalid_token():
    app = create_app(start_scheduler=False)
    client = TestClient(app)

    response = client.get(
        "/api/v1/dashboard",
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert response.status_code == 401