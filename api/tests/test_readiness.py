"""What `/health/ready` is allowed to call "ok".

The point of these is narrow and was learned the expensive way: a check that
reports "ok" because an object exists tells a platform probe nothing, and the
two failures that actually took the deployed stack down - a managed identity
with no data-plane role on Azure AI Search, and a database one migration
behind - both sailed past the previous version of this endpoint with a 200.
"""

from __future__ import annotations

import pathlib
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies.db_deps import get_external
from models.schema_version import EXPECTED_REVISION
from routers import health


class _FakeSession:
    def __init__(self, revision: str | None, *, raises: Exception | None = None) -> None:
        self._revision = revision
        self._raises = raises

    async def execute(self, statement):
        if self._raises is not None:
            raise self._raises
        return _FakeResult(self._revision if "alembic_version" in str(statement) else 1)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _FakeDatabase:
    def __init__(self, revision: str | None, *, raises: Exception | None = None) -> None:
        self._revision = revision
        self._raises = raises

    def session(self):
        return _FakeSession(self._revision, raises=self._raises)


class _FakeSearch:
    def __init__(self, *, raises: Exception | None = None) -> None:
        self.raises = raises
        self.calls = 0

    async def get_document_count(self) -> int:
        self.calls += 1
        if self.raises is not None:
            raise self.raises
        return 7


class _FakeContainer:
    def __init__(self, *, raises: Exception | None = None) -> None:
        self.raises = raises
        self.calls = 0

    async def get_container_properties(self) -> dict[str, str]:
        self.calls += 1
        if self.raises is not None:
            raise self.raises
        return {"name": "recipe-uploads"}


class _FakeClients:
    def __init__(self, *, search=None, container=None, cosmos=None) -> None:
        self.search_client = search
        self.blob_client = object() if container is not None else None
        self.cosmos_db = cosmos
        self._container = container

    def require_blob_container(self):
        return self._container


class _FakeQueue:
    def __init__(self, *, raises: Exception | None = None) -> None:
        self.raises = raises
        self.calls = 0

    async def ping(self) -> None:
        self.calls += 1
        if self.raises is not None:
            raise self.raises


class _FakeExternal:
    def __init__(self, *, database=None, clients=None, queue=None) -> None:
        self.database = database
        self.clients = clients if clients is not None else _FakeClients()
        self.ingestion_queue = queue


def _client(external: _FakeExternal) -> TestClient:
    app = FastAPI()
    app.include_router(health.router)
    app.dependency_overrides[get_external] = lambda: external
    return TestClient(app)


def test_a_reachable_dependency_is_actually_called():
    search = _FakeSearch()
    container = _FakeContainer()
    queue = _FakeQueue()
    external = _FakeExternal(
        database=_FakeDatabase(EXPECTED_REVISION),
        clients=_FakeClients(search=search, container=container),
        queue=queue,
    )
    body = _client(external).get("/health/ready").json()

    assert body["ready"] is True
    assert body["checks"]["search"] == "ok"
    assert body["checks"]["blob"] == "ok"
    assert body["checks"]["ingestion_queue"] == "ok"
    # The point of the change: "ok" means a call was made and answered.
    assert (search.calls, container.calls, queue.calls) == (1, 1, 1)


def test_a_search_service_that_refuses_the_identity_is_not_ready():
    """The exact failure that indexed nothing for an afternoon.

    `Search Index Data Contributor` was missing, so every data-plane call
    answered 403 - while the old check reported "ok" because a `SearchClient`
    had been constructed from configuration.
    """
    external = _FakeExternal(
        database=_FakeDatabase(EXPECTED_REVISION),
        clients=_FakeClients(search=_FakeSearch(raises=PermissionError("Forbidden"))),
    )
    response = _client(external).get("/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["ready"] is False
    assert body["checks"]["search"] == "error: PermissionError"


def test_a_database_behind_the_migrations_is_not_ready():
    """`SELECT 1` succeeds against any schema, which is why it is not enough."""
    external = _FakeExternal(database=_FakeDatabase("b2c3d4e5f6a7"))
    response = _client(external).get("/health/ready")

    assert response.status_code == 503
    assert response.json()["checks"]["sql"].startswith("error: SchemaMismatch")
    # The body names both revisions, because "which one" is the whole question.
    assert "b2c3d4e5f6a7" in response.json()["checks"]["sql"]
    assert EXPECTED_REVISION in response.json()["checks"]["sql"]


def test_a_database_with_no_migrations_at_all_is_not_ready():
    external = _FakeExternal(database=_FakeDatabase(None))
    response = _client(external).get("/health/ready")

    assert response.status_code == 503
    assert response.json()["checks"]["sql"] == "error: SchemaNotMigrated"


def test_an_unconfigured_dependency_is_not_an_error():
    """A laptop configures almost none of this, and must still be ready."""
    response = _client(_FakeExternal()).get("/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert set(body["checks"].values()) == {"not configured"}


def test_the_failure_message_is_logged_but_not_returned(caplog):
    """The endpoint is public, so the detail goes to the log, not the body."""
    secret = "Login failed for user '<token-identified principal>' on server aib2bsaas"
    external = _FakeExternal(database=_FakeDatabase(None, raises=RuntimeError(secret)))
    with caplog.at_level("WARNING", logger="app.health"):
        response = _client(external).get("/health/ready")

    assert response.json()["checks"]["sql"] == "error: RuntimeError"
    assert secret not in response.text
    assert secret in caplog.text


@pytest.mark.parametrize("name", ["sql", "cosmos", "search", "blob", "ingestion_queue"])
def test_every_dependency_is_reported(name):
    body = _client(_FakeExternal()).get("/health/ready").json()
    assert name in body["checks"]


def test_the_expected_revision_is_alembics_head():
    """Keeps `EXPECTED_REVISION` honest when somebody adds a migration.

    Reading the versions directory is the fragile half of this check, so it
    lives here - where being wrong costs a red tick - rather than in the
    container, where it would depend on the working directory and on files
    that are only present because the Dockerfile copies everything.
    """
    versions = pathlib.Path(__file__).resolve().parent.parent / "alembic" / "versions"
    revisions: set[str] = set()
    parents: set[str] = set()
    for path in versions.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        # Both quote styles: the older migrations were written by
        # `alembic revision`, which single-quotes, and the later ones by hand.
        revision = re.search(r"""^revision(?::[^=]+)?\s*=\s*['"]([^'"]+)['"]""", text, re.M)
        down = re.search(r"""^down_revision(?::[^=]+)?\s*=\s*['"]([^'"]+)['"]""", text, re.M)
        assert revision is not None, f"{path.name} declares no revision"
        revisions.add(revision.group(1))
        if down is not None:
            parents.add(down.group(1))

    heads = revisions - parents
    assert heads == {EXPECTED_REVISION}, (
        f"alembic's head is {heads}, but models/schema_version.py says "
        f"{EXPECTED_REVISION}. Update the constant in the same change as the "
        "migration, or a deployed replica will refuse traffic it could serve."
    )
