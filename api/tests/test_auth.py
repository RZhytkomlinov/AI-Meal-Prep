"""
Token verification.

These are the tests that matter most in the whole suite: everything else in
the API trusts whatever ``verify_token`` returns.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import HTTPException

from config.settings import EntraSettings
from dependencies.auth_deps import verify_token
from tests.conftest import TEST_CLIENT_ID, TEST_TENANT


@pytest.fixture
def entra() -> EntraSettings:
    return EntraSettings(_env_file=None, tenant_id=TEST_TENANT, client_id=TEST_CLIENT_ID)


def test_valid_token_returns_claims(make_token, patched_jwks, entra):
    claims = verify_token(make_token(), entra, patched_jwks)
    assert claims["sub"] == "test-subject-001"
    assert claims["preferred_username"] == "dev@example.com"


def test_expired_token_is_rejected(make_token, patched_jwks, entra):
    past = datetime.now(UTC) - timedelta(hours=2)
    token = make_token(exp=past, iat=past - timedelta(hours=1))
    with pytest.raises(HTTPException) as exc:
        verify_token(token, entra, patched_jwks)
    assert exc.value.status_code == 401


def test_wrong_audience_is_rejected(make_token, patched_jwks, entra):
    """A token minted for another application must not open this one."""
    with pytest.raises(HTTPException) as exc:
        verify_token(make_token(aud="some-other-app"), entra, patched_jwks)
    assert exc.value.status_code == 401


def test_wrong_issuer_is_rejected(make_token, patched_jwks, entra):
    token = make_token(iss="https://login.microsoftonline.com/evil-tenant/v2.0")
    with pytest.raises(HTTPException) as exc:
        verify_token(token, entra, patched_jwks)
    assert exc.value.status_code == 401


def test_token_missing_sub_is_rejected(make_token, patched_jwks, entra):
    """``sub`` is in the required-claims list, so a token without it fails
    verification rather than reaching the user lookup."""
    token = make_token()
    payload = jwt.decode(token, options={"verify_signature": False})
    payload.pop("sub")
    unsigned = jwt.encode(payload, "x", algorithm="HS256")
    with pytest.raises(HTTPException):
        verify_token(unsigned, entra, patched_jwks)


def test_hs256_token_is_rejected(patched_jwks, entra):
    """Algorithm confusion: a token signed HS256 must never be accepted, even
    if an attacker knows the public key. Only RS256 is allowed."""
    now = datetime.now(UTC)
    forged = jwt.encode(
        {
            "sub": "attacker",
            "aud": TEST_CLIENT_ID,
            "iss": f"https://login.microsoftonline.com/{TEST_TENANT}/v2.0",
            "iat": now,
            "exp": now + timedelta(hours=1),
        },
        "public-key-as-secret",
        algorithm="HS256",
    )
    with pytest.raises(HTTPException) as exc:
        verify_token(forged, entra, patched_jwks)
    assert exc.value.status_code == 401


def test_garbage_token_is_rejected(patched_jwks, entra):
    with pytest.raises(HTTPException):
        verify_token("not.a.token", entra, patched_jwks)


def test_unconfigured_client_id_is_a_server_error(make_token, patched_jwks):
    """Missing ENTRA_CLIENT_ID is our misconfiguration, not a bad request, so
    it must not be reported to the caller as an auth failure."""
    unconfigured = EntraSettings(_env_file=None, tenant_id=TEST_TENANT, client_id="")
    with pytest.raises(HTTPException) as exc:
        verify_token(make_token(), unconfigured, patched_jwks)
    assert exc.value.status_code == 500


def test_error_detail_does_not_leak_internals(make_token, patched_jwks, entra):
    """The first version returned f"Invalid token: {exc}" to the client."""
    with pytest.raises(HTTPException) as exc:
        verify_token(make_token(aud="other"), entra, patched_jwks)
    assert exc.value.detail == "Invalid or expired token"
