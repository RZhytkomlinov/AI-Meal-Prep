"""
Entra ID bearer-token authentication.

Fixes over the first version:
* ``PyJWKClient`` was rebuilt on every request, so each call re-fetched the
  JWKS document over the network. It is now built once and caches keys.
* Settings were re-read per request through a dependency that also pulled in
  the user service, making the dependency graph circular-ish and slow.
* Token errors echoed the raw exception text back to the caller. The client
  now gets a generic 401; details go to the log only.
* The authenticated principal arrives with allergies already loaded, so
  downstream code never lazy-loads on a closed session.
"""

from __future__ import annotations

from typing import Any

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient

from config.settings import EntraSettings, Settings
from dependencies.db_deps import get_app_settings, get_external
from dependencies.service_deps import get_user_service
from external_services import ExternalServices
from models.user import User
from observability.logger import logger
from observability.request_metadata import user_id_var
from services.user import UserService

_bearer = HTTPBearer(auto_error=True)

# Entra tokens are RS256; accepting anything else would allow algorithm
# confusion attacks (e.g. a token signed HS256 with the public key as secret).
_ALGORITHMS = ["RS256"]


def get_jwk_client(external: ExternalServices = Depends(get_external)) -> PyJWKClient:
    """The tenant's JWKS client, built once in ``ExternalServices``."""
    return external.jwk_client


def verify_token(token: str, entra: EntraSettings, jwk_client: PyJWKClient) -> dict[str, Any]:
    """Validate signature, audience, issuer and expiry. Raises 401 on failure."""
    if not entra.client_id:
        # Configuration error, not the caller's fault.
        logger.error("ENTRA_CLIENT_ID is not configured; cannot validate tokens")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Authentication is not configured",
        )

    try:
        signing_key = jwk_client.get_signing_key_from_jwt(token).key
        return jwt.decode(
            token,
            signing_key,
            algorithms=_ALGORITHMS,
            audience=entra.client_id,
            issuer=entra.issuer,
            options={"require": ["exp", "sub", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        # Log the reason, tell the caller nothing beyond "invalid".
        logger.warning("Rejected token: %s: %s", type(exc).__name__, exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except Exception as exc:
        logger.exception("Token validation failed unexpectedly")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not verify credentials",
        ) from exc


def get_token_claims(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
    settings: Settings = Depends(get_app_settings),
    jwk_client: PyJWKClient = Depends(get_jwk_client),
) -> dict[str, Any]:
    """Validated claims, with no database in the dependency graph.

    Separate from ``get_current_user`` on purpose. FastAPI resolves
    sub-dependencies in declaration order, so putting token validation in its
    own dependency and declaring it first means a request with a bad token is
    rejected before ``get_user_service`` opens a session. Validating inside
    ``get_current_user`` instead meant every unauthenticated request still
    opened a database transaction first.
    """
    return verify_token(credentials.credentials, settings.entra, jwk_client)


async def get_current_user(
    request: Request,
    claims: dict[str, Any] = Depends(get_token_claims),
    user_service: UserService = Depends(get_user_service),
) -> User:
    """Primary auth dependency: validated token -> application user."""
    user = await user_service.get_or_create_user_from_sso(claims)
    # Make the subject available to logging and tracing. The context variable
    # is what puts user_id on every log line emitted from here on, including
    # lines from libraries; RequestMetadataMiddleware resets it when the
    # request ends, so nothing leaks into the next one on this task.
    request.state.user_id = user.id
    user_id_var.set(str(user.id))
    return user
