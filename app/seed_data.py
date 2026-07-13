"""
app/seed_data.py — Idempotent database seed for development and demos.

Populates:
  - SystemConfig (contacts, egress IPs, audit retention, onboarding fields)
  - Freeze windows (month-end + year-end for the current year)
  - H2H profiles for Standard Bank (test + prod) and Postbank
  - Ed25519 SSH keys in the Key Store for each profile
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from sqlalchemy.orm import Session

from app.config import ARCHIVE_DIR, STAGING_DIR
from app.models.models import FreezeType, FreezeWindow, H2HProfile, SystemConfig, TransferMode
from app.services.freeze_engine import month_end_windows, year_end_window
from app.services.key_store import KeyStore

# Stable UUIDs so re-running the seed is idempotent.
STANDARD_BANK_TEST_ID = "11111111-1111-4111-8111-111111111101"
STANDARD_BANK_PROD_ID = "11111111-1111-4111-8111-111111111102"
POSTBANK_ID = "22222222-2222-4222-8222-222222222201"

SB_TEST_FINGERPRINT = "67:8f:1b:c4:7e:f1:49:e1:8a:73:87:10:7e:95:03:3e"
SB_PROD_FINGERPRINT = "24:06:2e:15:a7:ae:7d:36:04:dc:e7:b8:88:1c:7e:fe"


def _now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _json_value(value: str) -> str:
    return json.dumps(value)


def _upsert_config(
    db: Session,
    key: str,
    value: str,
    *,
    updated_by: str = "seed",
) -> None:
    row = db.query(SystemConfig).filter(SystemConfig.key == key).first()
    now = _now_utc()
    if row is None:
        db.add(
            SystemConfig(
                key=key,
                value=value,
                updated_at=now,
                updated_by=updated_by,
            )
        )
    else:
        row.value = value
        row.updated_at = now
        row.updated_by = updated_by


def _generate_ed25519_pem() -> bytes:
    priv = Ed25519PrivateKey.generate()
    return priv.private_bytes(Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption())


def _seed_profile(
    db: Session,
    *,
    profile_id: str,
    bank_name: str,
    hostname: str,
    port: int,
    transfer_mode: TransferMode,
    remote_push_dir: str,
    remote_pull_dir: str | None,
    fingerprint: str,
    h2h_user_id: str,
    cron_expressions: list[str],
    alert_email: str,
    key_store: KeyStore,
) -> H2HProfile:
    existing = db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
    now = _now_utc()

    if existing is None:
        profile = H2HProfile(
            id=profile_id,
            bank_name=bank_name,
            hostname=hostname,
            port=port,
            remote_push_dir=remote_push_dir,
            remote_pull_dir=remote_pull_dir,
            transfer_mode=transfer_mode,
            key_ref=profile_id,
            h2h_user_id=h2h_user_id,
            compression=True,
            max_retries=3,
            retry_backoff_s=30,
            archive_dir=ARCHIVE_DIR,
            staging_dir=STAGING_DIR,
            cron_expressions=cron_expressions,
            alert_email=alert_email,
            alert_sms=None,
            is_active=True,
            created_at=now,
            updated_at=now,
            updated_by="seed",
        )
        db.add(profile)
        db.commit()
    else:
        profile = existing
        profile.hostname = hostname
        profile.port = port
        profile.remote_push_dir = remote_push_dir
        profile.remote_pull_dir = remote_pull_dir
        profile.transfer_mode = transfer_mode
        profile.h2h_user_id = h2h_user_id
        profile.cron_expressions = cron_expressions
        profile.alert_email = alert_email
        profile.updated_at = now
        profile.updated_by = "seed"
        db.commit()

    pem_bytes = _generate_ed25519_pem()

    from app.models.models import KeyStoreEntry

    existing_entry = (
        db.query(KeyStoreEntry).filter(KeyStoreEntry.profile_id == profile_id).first()
    )
    if existing_entry is None:
        key_store.store_private_key(profile_id, pem_bytes)
    key_store.store_fingerprint(profile_id, fingerprint)

    entry = (
        db.query(KeyStoreEntry).filter(KeyStoreEntry.profile_id == profile_id).first()
    )
    if entry is not None:
        profile.key_ref = entry.id
        db.commit()

    return profile


def seed_system_config(db: Session) -> None:
    configs = {
        "customer_id": "KUYASA-001",
        "egress_ips_test": "203.0.113.10",
        "egress_ips_prod": "203.0.113.20",
        "contact_designated": "Payroll Operations Lead",
        "contact_pm": "H2H Project Manager",
        "contact_connectivity": "IT Connectivity Team",
        "contact_dev": "Development Team",
        "contact_test": "Test Analyst",
        "distribution_email": "h2h-alerts@kuyasa.example.com",
        "max_transactions_per_file": "50000",
        "file_frequency": "Daily",
        "audit_retention_years": "7",
    }
    for key, value in configs.items():
        _upsert_config(db, key, _json_value(value))


def seed_freeze_windows(db: Session, year: int | None = None) -> int:
    year = year or datetime.now().year
    created = 0

    for window in month_end_windows(year) + [year_end_window(year)]:
        existing = (
            db.query(FreezeWindow)
            .filter(FreezeWindow.name == window.name)
            .first()
        )
        if existing is not None:
            continue

        window_type = (
            FreezeType.YEAR_END
            if window.name.startswith("Year-End")
            else FreezeType.MONTH_END
        )
        db.add(
            FreezeWindow(
                id=str(uuid.uuid4()),
                name=window.name,
                window_type=window_type,
                start_date=window.start_date,
                end_date=window.end_date,
                is_active=True,
                created_by="seed",
                created_at=_now_utc(),
            )
        )
        created += 1

    db.commit()
    return created


def seed_h2h_profiles(db: Session, key_store: KeyStore) -> list[H2HProfile]:
    profiles = [
        _seed_profile(
            db,
            profile_id=STANDARD_BANK_TEST_ID,
            bank_name="Standard Bank (Test)",
            hostname="h2htest.standardbank.co.za",
            port=22,
            transfer_mode=TransferMode.PUSH_PUSH,
            remote_push_dir="/Outbox",
            remote_pull_dir="/Inbox",
            fingerprint=SB_TEST_FINGERPRINT,
            h2h_user_id="KUYASA_TEST",
            cron_expressions=["0 6 * * 1-5", "0 14 * * 1-5"],
            alert_email="sb-test-alerts@kuyasa.example.com",
            key_store=key_store,
        ),
        _seed_profile(
            db,
            profile_id=STANDARD_BANK_PROD_ID,
            bank_name="Standard Bank (Prod)",
            hostname="h2h.standardbank.co.za",
            port=22,
            transfer_mode=TransferMode.PUSH_PUSH,
            remote_push_dir="/Outbox",
            remote_pull_dir="/Inbox",
            fingerprint=SB_PROD_FINGERPRINT,
            h2h_user_id="KUYASA_PROD",
            cron_expressions=["0 7 * * 1-5"],
            alert_email="sb-prod-alerts@kuyasa.example.com",
            key_store=key_store,
        ),
        _seed_profile(
            db,
            profile_id=POSTBANK_ID,
            bank_name="Postbank",
            hostname="sftp.postbank.co.za",
            port=22,
            transfer_mode=TransferMode.PUSH,
            remote_push_dir="/incoming",
            remote_pull_dir=None,
            fingerprint="00:11:22:33:44:55:66:77:88:99:aa:bb:cc:dd:ee:ff",
            h2h_user_id="KUYASA_PB",
            cron_expressions=["30 8 * * 1-5"],
            alert_email="postbank-alerts@kuyasa.example.com",
            key_store=key_store,
        ),
    ]
    return profiles


def seed_database(db: Session, *, passphrase: str | None = None) -> dict[str, int | list[str]]:
    """
    Seed all reference data. Safe to run multiple times.

    Returns a summary dict with counts of seeded entities.
    """
    key_store = KeyStore(db, passphrase=passphrase)
    seed_system_config(db)
    freeze_created = seed_freeze_windows(db)
    profiles = seed_h2h_profiles(db, key_store)

    return {
        "profiles": [p.bank_name for p in profiles],
        "freeze_windows_created": freeze_created,
        "system_config_keys": 11,
    }