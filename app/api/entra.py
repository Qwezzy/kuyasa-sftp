"""Microsoft Entra ID (Azure AD) JWT validation for API requests."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from jwt import PyJWKClient

from app.config import (
    AZURE_AD_ALLOWED_TENANT_IDS,
    AZURE_AD_CLIENT_ID,
    AZURE_AD_TENANT_ID,
)

_JWKS_CLIENTS: dict[str, PyJWKClient] = {}


@dataclass(frozen=True)
class EntraPrincipal:
    """Authenticated Entra user or service principal."""

    subject: str
    name: str | None
    email: str | None
    tenant_id: str
    roles: tuple[str, ...]


def _allowed_tenant_ids() -> set[str]:
    tenants = {AZURE_AD_TENANT_ID}
    tenants.update(AZURE_AD_ALLOWED_TENANT_IDS)
    return {tenant for tenant in tenants if tenant}


def _jwks_client(tenant_id: str) -> PyJWKClient:
    if tenant_id not in _JWKS_CLIENTS:
        jwks_url = (
            f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"
        )
        _JWKS_CLIENTS[tenant_id] = PyJWKClient(jwks_url, cache_keys=True)
    return _JWKS_CLIENTS[tenant_id]


def _decode_unverified(token: str) -> dict[str, Any]:
    return jwt.decode(
        token,
        options={
            "verify_signature": False,
            "verify_aud": False,
            "verify_iss": False,
            "verify_exp": False,
        },
        algorithms=["RS256"],
    )


def _issuer_for_tenant(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/v2.0"


def validate_entra_token(token: str) -> EntraPrincipal:
    """Validate a Microsoft Entra access token and return the principal.

    Raises ``jwt.PyJWTError`` on invalid tokens and ``PermissionError`` when the
    tenant is not in the allow list.
    """
    unverified = _decode_unverified(token)
    tenant_id = str(unverified.get("tid") or "")
    if not tenant_id:
        raise jwt.InvalidTokenError("Token is missing tenant id (tid)")

    allowed = _allowed_tenant_ids()
    if tenant_id not in allowed:
        raise PermissionError(f"Tenant {tenant_id!r} is not authorized")

    signing_key = _jwks_client(tenant_id).get_signing_key_from_jwt(token)
    claims = jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        audience=AZURE_AD_CLIENT_ID,
        issuer=_issuer_for_tenant(tenant_id),
        leeway=60,
        options={"require": ["exp", "iss", "aud", "sub"]},
    )

    if claims.get("nbf") and claims["nbf"] > time.time() + 60:
        raise jwt.ImmatureSignatureError("Token not yet valid")

    roles = tuple(claims.get("roles") or ())
    return EntraPrincipal(
        subject=str(claims["sub"]),
        name=claims.get("name"),
        email=claims.get("preferred_username") or claims.get("upn"),
        tenant_id=tenant_id,
        roles=roles,
    )


def fetch_openid_configuration(tenant_id: str) -> dict[str, Any]:
    """Fetch OIDC metadata (useful for diagnostics)."""
    url = (
        f"https://login.microsoftonline.com/{tenant_id}/v2.0/.well-known/openid-configuration"
    )
    response = httpx.get(url, timeout=10.0)
    response.raise_for_status()
    return response.json()