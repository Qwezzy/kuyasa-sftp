"""
app/services/notification_service.py — Operator alert notification service.

Dispatches alerts via email (SMTP) and/or SMS (HTTP gateway) when critical
events occur during SFTP transfers.  All failures in the delivery path are
caught and logged as warnings so that a notification failure never propagates
back to the caller (e.g. the Transfer Agent must not abort a retry loop
because the SMTP server is unreachable).

Requirements covered: 10.1, 10.2, 10.3, 10.4, 10.5
"""

from __future__ import annotations

import json
import logging
import smtplib
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from sqlalchemy.orm import Session

from app.models.models import Alert, H2HProfile, SystemConfig
from app.services.audit_logger import AuditLogger

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Alert event type constants
# ---------------------------------------------------------------------------


class AlertEvent(str, Enum):
    """
    Enumeration of alert event types that the Notification Service can dispatch.

    Using ``str`` as a mixin allows the value to be used directly wherever a
    plain string is expected (e.g. as an ORM column value or JSON field).
    """

    TRANSFER_MAX_RETRIES_EXCEEDED = "TRANSFER_MAX_RETRIES_EXCEEDED"
    HOST_KEY_MISMATCH = "HOST_KEY_MISMATCH"
    IP_MISMATCH_WARNING = "IP_MISMATCH_WARNING"


# ---------------------------------------------------------------------------
# NotificationService
# ---------------------------------------------------------------------------


class NotificationService:
    """
    Dispatches operator alerts for critical SFTP transfer events.

    For each alert, the service:
    1. Loads the H2HProfile from the database to discover ``alert_email`` and
       ``alert_sms`` contact fields.
    2. Sends an email via SMTP if ``alert_email`` is set.
    3. Sends an SMS via an HTTP gateway if ``alert_sms`` is set.
    4. Inserts an ``Alert`` row into the database for each channel used.
    5. Calls ``AuditLogger.log_event("ALERT_SENT")`` after each successful
       dispatch.

    All network failures are caught and logged as warnings — this class never
    raises an exception to its callers.

    Parameters
    ----------
    db:
        A live SQLAlchemy :class:`~sqlalchemy.orm.Session`.  The caller
        retains ownership and is responsible for session lifecycle.
    audit_logger:
        An :class:`~app.services.audit_logger.AuditLogger` instance used to
        record ``ALERT_SENT`` audit events.
    """

    def __init__(self, db: Session, audit_logger: AuditLogger) -> None:
        self._db = db
        self._audit = audit_logger

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def send_alert(
        self,
        profile_id: str,
        event: AlertEvent | str,
        transfer_id: Optional[str] = None,
    ) -> None:
        """
        Dispatch an alert for *event* to all configured channels of *profile_id*.

        Loads the H2H profile, then iterates over available channels
        (``alert_email``, ``alert_sms``).  Each successful dispatch inserts an
        ``Alert`` row and writes an ``ALERT_SENT`` audit entry.

        If the profile does not exist the call is a no-op (logged at warning
        level).  Failures in individual channels are also swallowed so that
        the remaining channels are still attempted.

        Parameters
        ----------
        profile_id:
            UUID string identifying the H2H profile whose contacts should be
            alerted.
        event:
            The :class:`AlertEvent` (or equivalent string) describing what
            happened.
        transfer_id:
            Optional UUID string of the associated ``TransferRecord``.  Stored
            on the ``Alert`` row for traceability.
        """
        # Normalise to plain string for storage / logging
        event_str: str = event.value if isinstance(event, AlertEvent) else str(event)

        profile = self._db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
        if profile is None:
            logger.warning(
                "NotificationService.send_alert: profile %s not found — alert skipped",
                profile_id,
            )
            return

        subject = f"[Kuyasa SFTP] {event_str} — Profile {profile_id}"
        body = (
            f"An alert has been triggered for H2H profile '{profile.bank_name}' "
            f"(ID: {profile_id}).\n\n"
            f"Event: {event_str}\n"
        )
        if transfer_id:
            body += f"Transfer ID: {transfer_id}\n"

        # --- Email channel -----------------------------------------------
        if profile.alert_email:
            self._dispatch_email(
                profile_id=profile_id,
                event_str=event_str,
                to=profile.alert_email,
                subject=subject,
                body=body,
                transfer_id=transfer_id,
            )

        # --- SMS channel -------------------------------------------------
        if profile.alert_sms:
            sms_body = f"[Kuyasa SFTP] {event_str} — Profile {profile_id}"
            if transfer_id:
                sms_body += f" (Transfer: {transfer_id})"
            self._dispatch_sms(
                profile_id=profile_id,
                event_str=event_str,
                to=profile.alert_sms,
                message=sms_body,
                transfer_id=transfer_id,
            )

    # ------------------------------------------------------------------
    # Private delivery helpers
    # ------------------------------------------------------------------

    def _dispatch_email(
        self,
        profile_id: str,
        event_str: str,
        to: str,
        subject: str,
        body: str,
        transfer_id: Optional[str],
    ) -> None:
        """Send email and, on success, persist ``Alert`` row + audit entry."""
        sent = self._send_email(to, subject, body)
        if sent:
            self._record_alert(
                profile_id=profile_id,
                event_str=event_str,
                recipient=to,
                channel="EMAIL",
                transfer_id=transfer_id,
            )
            self._audit.log_event(
                profile_id=profile_id,
                event_type="ALERT_SENT",
                detail=json.dumps(
                    {"event": event_str, "channel": "EMAIL", "recipient": to}
                ),
            )

    def _dispatch_sms(
        self,
        profile_id: str,
        event_str: str,
        to: str,
        message: str,
        transfer_id: Optional[str],
    ) -> None:
        """Send SMS and, on success, persist ``Alert`` row + audit entry."""
        sent = self._send_sms(to, message)
        if sent:
            self._record_alert(
                profile_id=profile_id,
                event_str=event_str,
                recipient=to,
                channel="SMS",
                transfer_id=transfer_id,
            )
            self._audit.log_event(
                profile_id=profile_id,
                event_type="ALERT_SENT",
                detail=json.dumps(
                    {"event": event_str, "channel": "SMS", "recipient": to}
                ),
            )

    def _send_email(self, to: str, subject: str, body: str) -> bool:
        """
        Deliver an email via SMTP using credentials from ``SystemConfig``.

        Required config keys: ``smtp_host``, ``smtp_port``, ``smtp_username``,
        ``smtp_password``, ``smtp_from_address``.

        If any key is absent from ``SystemConfig`` the method logs a warning
        and returns ``False`` without raising.  Any :class:`smtplib.SMTPException`
        (or other network error) is also caught and logged as a warning.

        Returns
        -------
        bool
            ``True`` if the email was accepted by the SMTP server, ``False``
            otherwise.
        """
        smtp_cfg = self._load_smtp_config()
        if smtp_cfg is None:
            return False

        host = smtp_cfg["smtp_host"]
        port = int(smtp_cfg["smtp_port"])
        username = smtp_cfg["smtp_username"]
        password = smtp_cfg["smtp_password"]
        from_addr = smtp_cfg["smtp_from_address"]

        message = (
            f"From: {from_addr}\r\n"
            f"To: {to}\r\n"
            f"Subject: {subject}\r\n"
            f"\r\n"
            f"{body}"
        )

        try:
            with smtplib.SMTP(host, port, timeout=15) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.login(username, password)
                smtp.sendmail(from_addr, [to], message)
            logger.info("Alert email sent to %s", to)
            return True
        except smtplib.SMTPException as exc:
            logger.warning("Failed to send alert email to %s: %s", to, exc)
            return False
        except OSError as exc:
            # Covers socket-level failures (connection refused, timeout, etc.)
            logger.warning("Network error sending alert email to %s: %s", to, exc)
            return False

    def _send_sms(self, to: str, message: str) -> bool:
        """
        Deliver an SMS via an HTTP gateway using credentials from ``SystemConfig``.

        Required config keys: ``sms_gateway_url``, ``sms_gateway_api_key``.

        The payload is POSTed as JSON: ``{"to": to, "message": message}``.
        The ``X-Api-Key`` request header carries the API key.

        If the config keys are absent the method logs a warning and returns
        ``False``.  Any HTTP or network error is also caught and logged.

        Returns
        -------
        bool
            ``True`` if the gateway returned a 2xx status code, ``False``
            otherwise.
        """
        sms_cfg = self._load_sms_config()
        if sms_cfg is None:
            return False

        gateway_url = sms_cfg["sms_gateway_url"]
        api_key = sms_cfg["sms_gateway_api_key"]

        payload = json.dumps({"to": to, "message": message}).encode("utf-8")
        req = urllib.request.Request(
            url=gateway_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "X-Api-Key": api_key,
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                status = resp.status
            if 200 <= status < 300:
                logger.info("Alert SMS sent to %s (HTTP %s)", to, status)
                return True
            else:
                logger.warning(
                    "SMS gateway returned non-2xx status %s for recipient %s",
                    status,
                    to,
                )
                return False
        except urllib.error.HTTPError as exc:
            logger.warning("SMS gateway HTTP error for %s: %s", to, exc)
            return False
        except urllib.error.URLError as exc:
            logger.warning("SMS gateway URL error for %s: %s", to, exc)
            return False
        except OSError as exc:
            logger.warning("Network error sending SMS to %s: %s", to, exc)
            return False

    # ------------------------------------------------------------------
    # Database helpers
    # ------------------------------------------------------------------

    def _record_alert(
        self,
        profile_id: str,
        event_str: str,
        recipient: str,
        channel: str,
        transfer_id: Optional[str],
    ) -> None:
        """Insert an ``Alert`` row for a successfully dispatched notification."""
        row = Alert(
            id=str(uuid.uuid4()),
            profile_id=profile_id,
            event_type=event_str,
            recipient=recipient,
            channel=channel,
            sent_at=self._now_utc(),
            transfer_id=transfer_id,
        )
        self._db.add(row)
        self._db.commit()

    def _load_smtp_config(self) -> dict[str, str] | None:
        """
        Fetch SMTP configuration from ``SystemConfig``.

        Returns a dict with the five SMTP keys, or ``None`` if any key is
        missing (with a warning log per missing key).
        """
        required_keys = [
            "smtp_host",
            "smtp_port",
            "smtp_username",
            "smtp_password",
            "smtp_from_address",
        ]
        return self._load_config_keys(required_keys, context="SMTP")

    def _load_sms_config(self) -> dict[str, str] | None:
        """
        Fetch SMS gateway configuration from ``SystemConfig``.

        Returns a dict with the two SMS keys, or ``None`` if any key is
        missing.
        """
        required_keys = ["sms_gateway_url", "sms_gateway_api_key"]
        return self._load_config_keys(required_keys, context="SMS")

    def _load_config_keys(
        self, keys: list[str], context: str
    ) -> dict[str, str] | None:
        """
        Load a set of keys from ``SystemConfig``.

        Returns a plain dict of ``{key: value}`` where each ``value`` is the
        JSON-decoded string.  If any key is missing, logs a warning and
        returns ``None``.
        """
        rows = (
            self._db.query(SystemConfig)
            .filter(SystemConfig.key.in_(keys))
            .all()
        )
        found = {row.key: row.value for row in rows}
        missing = [k for k in keys if k not in found]
        if missing:
            logger.warning(
                "%s config incomplete — missing keys: %s — alert channel skipped",
                context,
                missing,
            )
            return None
        # Values are stored as JSON strings; unwrap simple string values
        return {k: self._unwrap_json_string(found[k]) for k in keys}

    # ------------------------------------------------------------------
    # Utilities
    # ------------------------------------------------------------------

    @staticmethod
    def _unwrap_json_string(value: str) -> str:
        """
        Decode a JSON-encoded string value from ``SystemConfig``.

        If the stored value is a JSON string (e.g. ``"\"smtp.example.com\""``),
        parse and return the inner string.  If it is already a plain string
        (no surrounding quotes), return it as-is.
        """
        try:
            decoded = json.loads(value)
            if isinstance(decoded, str):
                return decoded
            # Non-string JSON value (int, dict, list…) — convert to str
            return str(decoded)
        except (json.JSONDecodeError, ValueError):
            # Value not valid JSON — treat as raw string
            return value

    @staticmethod
    def _now_utc() -> datetime:
        """Return the current UTC time as a naive datetime (SQLite-compatible)."""
        return datetime.now(timezone.utc).replace(tzinfo=None)
