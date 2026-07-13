"""
app/config.py — Application configuration.

Loads required environment variables at import time and fails fast
if any mandatory secret is absent, preventing the service from starting
in a misconfigured state.
"""

from __future__ import annotations

import os

# Vercel sets VERCEL=1 in serverless runtimes.
IS_VERCEL: bool = os.environ.get("VERCEL") == "1"


def _require_env(name: str) -> str:
    """Return the value of *name* from the environment.

    Raises ``RuntimeError`` immediately if the variable is not set or is
    an empty string, so the service never starts without its secrets.
    """
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(
            f"Required environment variable '{name}' is not set. "
            "Set it before starting the service."
        )
    return value


# ---------------------------------------------------------------------------
# Mandatory secrets — the service will not start without these.
# ---------------------------------------------------------------------------

#: Passphrase used to derive the Fernet master key for SSH private-key
#: encryption (PBKDF2-HMAC-SHA256, 480 000 iterations).
KUYASA_KEY_PASSPHRASE: str = _require_env("KUYASA_KEY_PASSPHRASE")

# ---------------------------------------------------------------------------
# Optional / defaulted settings — safe to read after the secrets block.
# ---------------------------------------------------------------------------

#: JWT secret for signing API bearer tokens.
#: Defaults to a placeholder; MUST be overridden in production.
KUYASA_API_SECRET: str = os.environ.get("KUYASA_API_SECRET", "change-me-in-production")

#: SQLite database URL (can be overridden to a PostgreSQL URL in production).
_default_database_url = (
    "sqlite:////tmp/kuyasa_sftp.db" if IS_VERCEL else "sqlite:///./kuyasa_sftp.db"
)
DATABASE_URL: str = os.environ.get("DATABASE_URL", _default_database_url)

#: Directory for storing the Fernet salt and other key material.
KEY_MATERIAL_DIR: str = os.environ.get(
    "KEY_MATERIAL_DIR", "/tmp/key_material" if IS_VERCEL else "key_material"
)

#: Directory where successfully sent files are archived.
ARCHIVE_DIR: str = os.environ.get(
    "ARCHIVE_DIR", "/tmp/archive" if IS_VERCEL else "archive"
)

#: Directory where downloaded files are staged for processing.
STAGING_DIR: str = os.environ.get(
    "STAGING_DIR", "/tmp/staging" if IS_VERCEL else "staging"
)

# ---------------------------------------------------------------------------
# Microsoft Entra ID (Azure AD) — optional operator authentication.
# ---------------------------------------------------------------------------

#: ``static`` — bearer token only (default).
#: ``entra`` — Entra JWT only.
#: ``either`` — accept Entra JWT or static bearer (useful during migration).
AUTH_MODE: str = os.environ.get("AUTH_MODE", "static").strip().lower()

if AUTH_MODE not in {"static", "entra", "either"}:
    raise RuntimeError(
        f"AUTH_MODE must be 'static', 'entra', or 'either'; got {AUTH_MODE!r}"
    )

AZURE_AD_ENABLED: bool = AUTH_MODE in {"entra", "either"}

#: Kuyasa Entra tenant ID (GUID).
AZURE_AD_TENANT_ID: str = os.environ.get("AZURE_AD_TENANT_ID", "").strip()

#: App registration client ID — API audience for access tokens.
AZURE_AD_CLIENT_ID: str = os.environ.get("AZURE_AD_CLIENT_ID", "").strip()

#: Comma-separated extra tenant IDs (e.g. Standard Bank B2B guest home tenants).
_extra_tenants = os.environ.get("AZURE_AD_ALLOWED_TENANT_IDS", "").strip()
AZURE_AD_ALLOWED_TENANT_IDS: list[str] = [
    tenant.strip() for tenant in _extra_tenants.split(",") if tenant.strip()
]

#: Entra app roles required on the access token (comma-separated). Empty = any
#: authenticated user in an allowed tenant.
_required_roles = os.environ.get("AZURE_AD_REQUIRED_ROLES", "").strip()
AZURE_AD_REQUIRED_ROLES: list[str] = [
    role.strip() for role in _required_roles.split(",") if role.strip()
]

if AUTH_MODE == "entra":
    if not AZURE_AD_TENANT_ID or not AZURE_AD_CLIENT_ID:
        raise RuntimeError(
            "AUTH_MODE='entra' requires AZURE_AD_TENANT_ID and AZURE_AD_CLIENT_ID"
        )
