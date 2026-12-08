"""
Shared fixtures.

The whole suite runs against in-memory SQLite and fakes every network call, so
``pytest`` needs no Azure resources, no ODBC driver and no credentials. That is
only possible because the models no longer hardcode T-SQL functions and the
clients are injected rather than built at import time.
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

# Settings are read at import time by some modules, so the environment has to
# be in place before the application packages are imported.
# Point settings at a path that does not exist, so the developer's real
# api/.env never takes part in a test run. Must happen before any import of
# config.settings, which resolves the env file at import time.
os.environ["API_ENV_FILE"] = str(Path(__file__).parent / "nonexistent.env")
os.environ.setdefault("APP_ENV", "local")
os.environ.setdefault("ENTRA_TENANT_ID", "test-tenant")
os.environ.setdefault("ENTRA_CLIENT_ID", "test-client-id")

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from config.settings import Settings, get_settings
from cruds.user import UserCRUD
from models.base import Base
from services.user import UserService

TEST_TENANT = "test-tenant"
TEST_CLIENT_ID = "test-client-id"


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    """``get_settings`` is ``lru_cache``d; without this a test that changes the
    environment would leak its settings into the next test."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def settings() -> Settings:
    """A fresh Settings with no .env behind it, safe for monkeypatching."""
    return Settings(_env_file=None)


@pytest.fixture
async def session() -> AsyncGenerator[AsyncSession, None]:
    """A fresh in-memory database per test.

    ``StaticPool`` is essential: with the default pool each new connection to
    ``:memory:`` gets its own empty database, so the tables created here would
    not exist on the connection the session later checks out.
    """
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )

    # SQLite ignores foreign keys unless asked, and we want cascade behaviour
    # to resemble SQL Server.
    @event.listens_for(engine.sync_engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db_session:
        yield db_session

    await engine.dispose()


@pytest.fixture
def user_crud(session: AsyncSession) -> UserCRUD:
    return UserCRUD(session)


@pytest.fixture
def user_service(user_crud: UserCRUD) -> UserService:
    return UserService(user_crud)


# --- token helpers ---------------------------------------------------------


@pytest.fixture(scope="session")
def rsa_keypair() -> tuple[Any, Any]:
    """A throwaway RSA key, generated per test session.

    Real Entra tokens are RS256 signed by keys published at a JWKS endpoint.
    Signing test tokens with our own key and pointing the JWKS lookup at its
    public half exercises the real verification path - signature, audience,
    issuer and expiry - without any network access.
    """
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


@pytest.fixture
def make_token(rsa_keypair):
    """Build a signed token, with overridable claims."""
    import jwt

    private_key, _ = rsa_keypair

    def _make(**overrides: Any) -> str:
        now = datetime.now(UTC)
        claims: dict[str, Any] = {
            "sub": "test-subject-001",
            "aud": TEST_CLIENT_ID,
            "iss": f"https://login.microsoftonline.com/{TEST_TENANT}/v2.0",
            "iat": now,
            "exp": now + timedelta(hours=1),
            "preferred_username": "dev@example.com",
            "name": "Dev User",
            "email": "dev@example.com",
        }
        claims.update(overrides)
        return jwt.encode(claims, private_key, algorithm="RS256")

    return _make


@pytest.fixture
def patched_jwks(rsa_keypair, monkeypatch):
    """Point the JWKS lookup at the test key instead of login.microsoftonline.com."""
    _, public_key = rsa_keypair

    class _FakeSigningKey:
        key = public_key

    class _FakeJWKClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def get_signing_key_from_jwt(self, token: str) -> _FakeSigningKey:
            return _FakeSigningKey()

    import dependencies.auth_deps as auth_deps

    auth_deps._jwk_client.cache_clear()
    monkeypatch.setattr(auth_deps, "PyJWKClient", _FakeJWKClient)
    yield
    auth_deps._jwk_client.cache_clear()
