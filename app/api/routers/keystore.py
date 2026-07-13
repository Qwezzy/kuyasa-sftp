"""SSH key import and public key export router."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.api.auth import require_auth
from app.api.deps import get_db
from app.config import KUYASA_KEY_PASSPHRASE
from app.services.audit_logger import AuditLogger
from app.services.key_store import KeyStore

router = APIRouter(prefix="/api/v1/keys", tags=["keystore"])


@router.post("", status_code=201)
async def import_private_key(
    profile_id: str = Form(...),
    passphrase: str | None = Form(None),
    pem_file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> dict[str, str]:
    pem_bytes = await pem_file.read()
    key_store = KeyStore(db, KUYASA_KEY_PASSPHRASE)
    try:
        key_store.store_private_key(profile_id, pem_bytes, passphrase or None)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    audit = AuditLogger(db)
    audit.log_event(profile_id, "KEY_REGISTERED")
    return {"profile_id": profile_id, "status": "registered"}


@router.get("/{profile_id}/public")
def export_public_key(
    profile_id: str,
    db: Session = Depends(get_db),
    _: str = Depends(require_auth),
) -> dict[str, str]:
    key_store = KeyStore(db, KUYASA_KEY_PASSPHRASE)
    try:
        public_key = key_store.export_public_key(profile_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"profile_id": profile_id, "public_key": public_key}