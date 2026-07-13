"""Integration tests for system configuration endpoints."""

from __future__ import annotations

import json
from unittest.mock import patch

from app.models.models import AuditLog, SystemConfig


def test_list_system_config(seeded_client):
    response = seeded_client.get("/api/v1/system/config")
    assert response.status_code == 200
    keys = {row["key"] for row in response.json()}
    assert "audit_retention_years" in keys
    assert "egress_ips_test" in keys


def test_update_system_config(api_client, db):
    response = api_client.put(
        "/api/v1/system/config/custom_flag",
        json={"value": "enabled", "updated_by": "integration-test"},
    )
    assert response.status_code == 200
    row = db.query(SystemConfig).filter(SystemConfig.key == "custom_flag").first()
    assert row is not None
    assert row.value == "enabled"


def test_ip_mismatch_warning_logged(seeded_client, seeded_db):
    row = (
        seeded_db.query(SystemConfig)
        .filter(SystemConfig.key == "egress_ips_prod")
        .first()
    )
    row.value = json.dumps("10.0.0.1")
    seeded_db.commit()

    with patch(
        "app.api.routers.system._observed_outbound_ip",
        return_value="192.168.1.50",
    ):
        response = seeded_client.get("/api/v1/system/ip-config")

    assert response.status_code == 200
    data = response.json()
    assert data["ip_mismatch_warning"] is True

    warnings = (
        seeded_db.query(AuditLog)
        .filter(AuditLog.event_type == "IP_MISMATCH_WARNING")
        .all()
    )
    assert len(warnings) >= 1