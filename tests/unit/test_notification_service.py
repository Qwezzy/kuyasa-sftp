"""
tests/unit/test_notification_service.py — Unit tests for NotificationService.

Tests cover:
- AlertEvent enum values (10.1)
- send_alert no-ops gracefully when profile not found (10.2)
- email channel dispatched when alert_email is set (10.2, 10.3)
- sms channel dispatched when alert_sms is set (10.2, 10.4)
- both channels dispatched together (10.2)
- SMTP config missing → warning, no crash (10.3)
- SMS config missing → warning, no crash (10.4)
- SMTP exception → warning, no crash (10.3)
- SMS gateway error → warning, no crash (10.4)
- Alert rows inserted in DB (10.5)
- AuditLogger.log_event called with ALERT_SENT (10.5)
"""

from __future__ import annotations

import json
import smtplib
import unittest
import urllib.error
import uuid
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, call, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.models.models import Alert, H2HProfile, SystemConfig
from app.services.audit_logger import AuditLogger
from app.services.notification_service import AlertEvent, NotificationService


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_engine():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine


def _smtp_config_rows() -> list[tuple[str, str]]:
    return [
        ("smtp_host", '"smtp.example.com"'),
        ("smtp_port", '"587"'),
        ("smtp_username", '"user@example.com"'),
        ("smtp_password", '"s3cr3t"'),
        ("smtp_from_address", '"noreply@example.com"'),
    ]


def _sms_config_rows() -> list[tuple[str, str]]:
    return [
        ("sms_gateway_url", '"https://sms.example.com/send"'),
        ("sms_gateway_api_key", '"apikey123"'),
    ]


def _insert_system_config(db, rows: list[tuple[str, str]]) -> None:
    for key, value in rows:
        row = SystemConfig(
            key=key,
            value=value,
            updated_at=datetime.utcnow(),
            updated_by="test",
        )
        db.add(row)
    db.commit()


def _make_profile(db, alert_email=None, alert_sms=None) -> H2HProfile:
    profile = H2HProfile(
        id=str(uuid.uuid4()),
        bank_name="Test Bank",
        hostname="sftp.testbank.co.za",
        port=22,
        remote_push_dir="/outbox",
        transfer_mode="PUSH",
        key_ref=str(uuid.uuid4()),
        archive_dir="archive",
        staging_dir="staging",
        cron_expressions=[],
        alert_email=alert_email,
        alert_sms=alert_sms,
        is_active=True,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        updated_by="test",
    )
    db.add(profile)
    db.commit()
    return profile


# ---------------------------------------------------------------------------
# Test cases
# ---------------------------------------------------------------------------


class TestAlertEvent(unittest.TestCase):
    def test_enum_values(self):
        assert AlertEvent.TRANSFER_MAX_RETRIES_EXCEEDED.value == "TRANSFER_MAX_RETRIES_EXCEEDED"
        assert AlertEvent.HOST_KEY_MISMATCH.value == "HOST_KEY_MISMATCH"
        assert AlertEvent.IP_MISMATCH_WARNING.value == "IP_MISMATCH_WARNING"

    def test_is_str_subclass(self):
        # str mixin means the enum value can be used as a plain string
        assert AlertEvent.HOST_KEY_MISMATCH == "HOST_KEY_MISMATCH"


class TestSendAlertProfileNotFound(unittest.TestCase):
    def setUp(self):
        engine = _make_engine()
        Session = sessionmaker(bind=engine)
        self.db = Session()
        self.audit = AuditLogger(self.db)
        self.svc = NotificationService(self.db, self.audit)

    def tearDown(self):
        self.db.close()

    def test_noop_when_profile_missing(self):
        # Should not raise
        self.svc.send_alert("nonexistent-uuid", AlertEvent.HOST_KEY_MISMATCH)
        # No Alert rows should have been created
        assert self.db.query(Alert).count() == 0


class TestEmailChannel(unittest.TestCase):
    def setUp(self):
        engine = _make_engine()
        Session = sessionmaker(bind=engine)
        self.db = Session()
        self.audit = AuditLogger(self.db)
        self.svc = NotificationService(self.db, self.audit)
        _insert_system_config(self.db, _smtp_config_rows())
        self.profile = _make_profile(self.db, alert_email="ops@kuyasa.co.za")

    def tearDown(self):
        self.db.close()

    @patch("smtplib.SMTP")
    def test_email_sent_and_alert_row_inserted(self, mock_smtp_cls):
        mock_smtp = MagicMock()
        mock_smtp_cls.return_value.__enter__ = lambda s: mock_smtp
        mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

        self.svc.send_alert(self.profile.id, AlertEvent.HOST_KEY_MISMATCH)

        mock_smtp.sendmail.assert_called_once()
        # Alert row should exist
        alerts = self.db.query(Alert).all()
        assert len(alerts) == 1
        alert = alerts[0]
        assert alert.profile_id == self.profile.id
        assert alert.channel == "EMAIL"
        assert alert.event_type == "HOST_KEY_MISMATCH"
        assert alert.recipient == "ops@kuyasa.co.za"

    @patch("smtplib.SMTP")
    def test_audit_log_entry_created(self, mock_smtp_cls):
        mock_smtp = MagicMock()
        mock_smtp_cls.return_value.__enter__ = lambda s: mock_smtp
        mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

        from app.models.models import AuditLog
        before = self.db.query(AuditLog).count()
        self.svc.send_alert(self.profile.id, AlertEvent.TRANSFER_MAX_RETRIES_EXCEEDED)
        after = self.db.query(AuditLog).count()
        assert after == before + 1
        entry = self.db.query(AuditLog).order_by(AuditLog.id.desc()).first()
        assert entry.event_type == "ALERT_SENT"
        detail = json.loads(entry.detail)
        assert detail["channel"] == "EMAIL"
        assert detail["event"] == "TRANSFER_MAX_RETRIES_EXCEEDED"

    @patch("smtplib.SMTP")
    def test_subject_line_format(self, mock_smtp_cls):
        mock_smtp = MagicMock()
        mock_smtp_cls.return_value.__enter__ = lambda s: mock_smtp
        mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

        self.svc.send_alert(self.profile.id, AlertEvent.IP_MISMATCH_WARNING)

        _, call_args, _ = mock_smtp.sendmail.mock_calls[0]
        raw_message: str = call_args[2]
        expected_subject = f"[Kuyasa SFTP] IP_MISMATCH_WARNING — Profile {self.profile.id}"
        assert expected_subject in raw_message

    def test_smtp_config_missing_skips_without_raising(self):
        # Remove SMTP config
        self.db.query(SystemConfig).delete()
        self.db.commit()
        # Should not raise
        self.svc.send_alert(self.profile.id, AlertEvent.HOST_KEY_MISMATCH)
        assert self.db.query(Alert).count() == 0

    @patch("smtplib.SMTP")
    def test_smtp_exception_logged_not_raised(self, mock_smtp_cls):
        mock_smtp = MagicMock()
        mock_smtp.sendmail.side_effect = smtplib.SMTPException("connection refused")
        mock_smtp_cls.return_value.__enter__ = lambda s: mock_smtp
        mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

        # Should not raise
        self.svc.send_alert(self.profile.id, AlertEvent.HOST_KEY_MISMATCH)
        # No Alert row should be recorded for a failed send
        assert self.db.query(Alert).count() == 0


class TestSmsChannel(unittest.TestCase):
    def setUp(self):
        engine = _make_engine()
        Session = sessionmaker(bind=engine)
        self.db = Session()
        self.audit = AuditLogger(self.db)
        self.svc = NotificationService(self.db, self.audit)
        _insert_system_config(self.db, _sms_config_rows())
        self.profile = _make_profile(self.db, alert_sms="+27821234567")

    def tearDown(self):
        self.db.close()

    @patch("urllib.request.urlopen")
    def test_sms_sent_and_alert_row_inserted(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_resp.status = 200
        mock_urlopen.return_value = mock_resp

        self.svc.send_alert(self.profile.id, AlertEvent.TRANSFER_MAX_RETRIES_EXCEEDED)

        mock_urlopen.assert_called_once()
        alerts = self.db.query(Alert).all()
        assert len(alerts) == 1
        alert = alerts[0]
        assert alert.channel == "SMS"
        assert alert.recipient == "+27821234567"

    @patch("urllib.request.urlopen")
    def test_audit_log_entry_created_for_sms(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_resp.status = 200
        mock_urlopen.return_value = mock_resp

        from app.models.models import AuditLog
        before = self.db.query(AuditLog).count()
        self.svc.send_alert(self.profile.id, AlertEvent.IP_MISMATCH_WARNING)
        after = self.db.query(AuditLog).count()
        assert after == before + 1
        entry = self.db.query(AuditLog).order_by(AuditLog.id.desc()).first()
        detail = json.loads(entry.detail)
        assert detail["channel"] == "SMS"

    def test_sms_config_missing_skips_without_raising(self):
        self.db.query(SystemConfig).delete()
        self.db.commit()
        self.svc.send_alert(self.profile.id, AlertEvent.HOST_KEY_MISMATCH)
        assert self.db.query(Alert).count() == 0

    @patch("urllib.request.urlopen")
    def test_http_error_logged_not_raised(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="https://sms.example.com/send",
            code=500,
            msg="Internal Server Error",
            hdrs=None,
            fp=None,
        )
        self.svc.send_alert(self.profile.id, AlertEvent.HOST_KEY_MISMATCH)
        assert self.db.query(Alert).count() == 0

    @patch("urllib.request.urlopen")
    def test_url_error_logged_not_raised(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError(reason="connection refused")
        self.svc.send_alert(self.profile.id, AlertEvent.HOST_KEY_MISMATCH)
        assert self.db.query(Alert).count() == 0

    @patch("urllib.request.urlopen")
    def test_non_2xx_response_no_alert_row(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_resp.status = 503
        mock_urlopen.return_value = mock_resp

        self.svc.send_alert(self.profile.id, AlertEvent.HOST_KEY_MISMATCH)
        assert self.db.query(Alert).count() == 0


class TestBothChannels(unittest.TestCase):
    def setUp(self):
        engine = _make_engine()
        Session = sessionmaker(bind=engine)
        self.db = Session()
        self.audit = AuditLogger(self.db)
        self.svc = NotificationService(self.db, self.audit)
        _insert_system_config(self.db, _smtp_config_rows() + _sms_config_rows())
        self.profile = _make_profile(
            self.db,
            alert_email="ops@kuyasa.co.za",
            alert_sms="+27821234567",
        )

    def tearDown(self):
        self.db.close()

    @patch("urllib.request.urlopen")
    @patch("smtplib.SMTP")
    def test_both_channels_produce_two_alert_rows(self, mock_smtp_cls, mock_urlopen):
        mock_smtp = MagicMock()
        mock_smtp_cls.return_value.__enter__ = lambda s: mock_smtp
        mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

        mock_resp = MagicMock()
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_resp.status = 200
        mock_urlopen.return_value = mock_resp

        self.svc.send_alert(self.profile.id, AlertEvent.HOST_KEY_MISMATCH)

        alerts = self.db.query(Alert).all()
        assert len(alerts) == 2
        channels = {a.channel for a in alerts}
        assert channels == {"EMAIL", "SMS"}

    @patch("urllib.request.urlopen")
    @patch("smtplib.SMTP")
    def test_transfer_id_stored_on_alert_rows(self, mock_smtp_cls, mock_urlopen):
        mock_smtp = MagicMock()
        mock_smtp_cls.return_value.__enter__ = lambda s: mock_smtp
        mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

        mock_resp = MagicMock()
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_resp.status = 200
        mock_urlopen.return_value = mock_resp

        transfer_id = str(uuid.uuid4())
        self.svc.send_alert(
            self.profile.id,
            AlertEvent.TRANSFER_MAX_RETRIES_EXCEEDED,
            transfer_id=transfer_id,
        )

        for alert in self.db.query(Alert).all():
            assert alert.transfer_id == transfer_id


class TestUnwrapJsonString(unittest.TestCase):
    def test_quoted_string(self):
        svc = NotificationService.__new__(NotificationService)
        assert svc._unwrap_json_string('"hello"') == "hello"

    def test_plain_string(self):
        svc = NotificationService.__new__(NotificationService)
        assert svc._unwrap_json_string("hello") == "hello"

    def test_integer_json(self):
        svc = NotificationService.__new__(NotificationService)
        assert svc._unwrap_json_string("587") == "587"


if __name__ == "__main__":
    unittest.main()
