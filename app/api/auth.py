"""Authentication for the REST API — static bearer and/or Microsoft Entra ID."""

from __future__ import annotations

from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.entra import EntraPrincipal, validate_entra_token
from app.config import (
    AUTH_MODE,
    AZURE_AD_ENABLED,
    AZURE_AD_REQUIRED_ROLES,
    KUYASA_API_SECRET,
)

_bearer = HTTPBearer(auto_error=True)


def _validate_static_token(token: str) -> str:
    if token != KUYASA_API_SECRET:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing bearer token",
        )
    return token


def _validate_entra_token(token: str) -> EntraPrincipal:
    try:
        principal = validate_entra_token(token)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid Entra access token: {exc}",
        ) from exc

    if AZURE_AD_REQUIRED_ROLES:
        if not principal.roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Token is missing required app roles",
            )
        missing = [
            role for role in AZURE_AD_REQUIRED_ROLES if role not in principal.roles
        ]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required roles: {', '.join(missing)}",
            )

    return principal


def require_auth(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
) -> str | EntraPrincipal:
    """Authenticate the request using the configured AUTH_MODE."""
    token = credentials.credentials

    if AUTH_MODE == "static":
        return _validate_static_token(token)

    if AUTH_MODE == "entra":
        return _validate_entra_token(token)

    # AUTH_MODE == "either" — try Entra first (JWT shape), then static bearer.
    if token.count(".") == 2:
        try:
            return _validate_entra_token(token)
        except HTTPException:
            pass
    return _validate_static_token(token)


AuthPrincipal = Annotated[str | EntraPrincipal, Depends(require_auth)]