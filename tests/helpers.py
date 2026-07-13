"""Shared test factories for unit and integration tests."""

from __future__ import annotations

import io
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import paramiko
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.models import (
    Direction,
    H2HProfile,
    KeyStoreEntry,
    TransferMode,
    TransferRecord,
    TransferStatus,
)
from app.services.key_store import KeyStore, _pem_bytes_from_pkey


def make_memory_db() -> tuple[Session, sessionmaker]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, connection_record) -> None:  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = factory()
    return session, factory


def make_ed25519_key() -> paramiko.Ed25519Key:
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption())
    return paramiko.Ed25519Key.from_private_key(io.StringIO(pem.decode()))


def make_profile(
    db: Session,
    *,
    profile_id: str | None = None,
    bank_name: str = "Test Bank",
    archive_dir: str | None = None,
    transfer_mode: TransferMode = TransferMode.PUSH,
    remote_pull_dir: str | None = None,
    cron_expressions: list[str] | None = None,
) -> H2HProfile:
    pid = profile_id or str(uuid.uuid4())
    archive = archive_dir or "archive"

    with TemporaryDirectory() as tmpdir:
        salt_path = Path(tmpdir) / "salt.bin"
        ks = KeyStore(db, passphrase="test-passphrase-for-dev", salt_path=salt_path)

        key = make_ed25519_key()
        pem_bytes = _pem_bytes_from_pkey(key)

        profile = H2HProfile(
            id=pid,
            bank_name=bank_name,
            hostname="sftp.test.example.com",
            port=22,
            remote_push_dir="/outbox",
            remote_pull_dir=remote_pull_dir,
            transfer_mode=transfer_mode,
            key_ref=pid,
            compression=False,
            max_retries=3,
            retry_backoff_s=1,
            archive_dir=archive,
            staging_dir="staging",
            cron_expressions=cron_expressions or ["0 9 * * *"],
            alert_email="ops@kuyasa.example.com",
            updated_by="test",
        )
        db.add(profile)
        db.commit()

        ks.store_private_key(pid, pem_bytes)
        ks.store_fingerprint(pid, "aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99")

        entry = db.query(KeyStoreEntry).filter(KeyStoreEntry.profile_id == pid).first()
        profile.key_ref = entry.id
        db.commit()

    return db.query(H2HProfile).filter(H2HProfile.id == pid).first()


def make_transfer_record(
    db: Session,
    *,
    profile_id: str,
    local_path: str,
    remote_path: str,
    local_size_b: int = 100,
    status: TransferStatus = TransferStatus.PENDING,
    direction: Direction = Direction.PUSH,
    is_acknowledged: bool = False,
    completed_at: datetime | None = None,
    queued_at: datetime | None = None,
) -> TransferRecord:
    now = queued_at or datetime.now(timezone.utc).replace(tzinfo=None)
    record = TransferRecord(
        id=str(uuid.uuid4()),
        profile_id=profile_id,
        direction=direction,
        filename=os.path.basename(local_path),
        local_path=local_path,
        remote_path=remote_path,
        local_size_b=local_size_b,
        status=status,
        attempt_count=0,
        queued_at=now,
        completed_at=completed_at,
        is_acknowledged=is_acknowledged,
    )
    db.add(record)
    db.commit()
    return record