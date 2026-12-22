"""What `/health/ready` is allowed to call "ok".

The point of these is narrow and was learned the expensive way: a check that
reports "ok" because an object exists tells a platform probe nothing, and the
two failures that actually took the deployed stack down - a managed identity
with no data-plane role on Azure AI Search, and a database one migration
behind - both sailed past the previous version of this endpoint with a 200.
"""

from __future__ import annotations

import asyncio
import pathlib
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies.db_deps import get_external
from models.schema_version import EXPECTED_REVISION, KNOWN_REVISIONS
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


@pytest.fixture(autouse=True)
def _no_cached_result():
    """Each test gets a cold endpoint.

    The cache is module state - one set of checks shared by every request, so
    an anonymous flood cannot turn one GET into five Azure calls - and a test
    inheriting the previous test's answer would assert on nothing.
    """
    health._cache = None
    health._failing.clear()
    yield
    health._cache = None
    health._failing.clear()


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


def test_a_search_service_that_refuses_the_identity_is_reported_but_still_serves():
    """The exact failure that indexed nothing for an afternoon.

    `Search Index Data Contributor` was missing, so every data-plane call
    answered 403 - while the old check reported "ok" because a `SearchClient`
    had been constructed from configuration. It is visible now. It must not,
    however, take the replica out of the load balancer: search is shared, so
    every replica would fail together and the SQL-only half of the API - sign
    in, allergies, the recipe list - would stop with it.
    """
    external = _FakeExternal(
        database=_FakeDatabase(EXPECTED_REVISION),
        clients=_FakeClients(search=_FakeSearch(raises=PermissionError("Forbidden"))),
    )
    response = _client(external).get("/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["degraded"] is True
    assert body["checks"]["search"] == "error: PermissionError"


def test_only_sql_holds_traffic_back():
    external = _FakeExternal(database=_FakeDatabase(None, raises=RuntimeError("login failed")))
    response = _client(external).get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "ready": False,
        "degraded": True,
        "checks": {
            "sql": "error: RuntimeError",
            "cosmos": "not configured",
            "search": "not configured",
            "blob": "not configured",
            "ingestion_queue": "not configured",
        },
    }


def test_a_database_behind_the_migrations_is_not_ready():
    """`SELECT 1` succeeds against any schema, which is why it is not enough.

    "Behind" means this image has a migration file for where the database is,
    so the columns its queries name are not there yet.
    """
    behind = "b2c3d4e5f6a7"
    assert behind in KNOWN_REVISIONS and behind != EXPECTED_REVISION
    external = _FakeExternal(database=_FakeDatabase(behind))
    response = _client(external).get("/health/ready")

    assert response.status_code == 503
    sql = response.json()["checks"]["sql"]
    assert sql.startswith("error: SchemaBehind")
    # The body names both revisions, because "which one" is the whole question.
    assert behind in sql and EXPECTED_REVISION in sql


def test_a_database_ahead_of_this_image_still_serves():
    """Migrations run before the image that needs them, and rollbacks happen.

    For the minutes between `alembic upgrade head` and the deploy, every
    running replica is older than the database. Refusing traffic for that
    would mean a routine additive migration took the application down, and
    that a rollback could never become ready again.
    """
    external = _FakeExternal(database=_FakeDatabase("d4e5f6a7b8c9"))
    response = _client(external).get("/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["degraded"] is False
    assert body["checks"]["sql"] == "ok (schema ahead: d4e5f6a7b8c9)"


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
    assert body["degraded"] is False
    assert set(body["checks"].values()) == {"not configured"}


def test_a_burst_of_requests_makes_one_round_of_calls():
    """The endpoint is public, unauthenticated and deliberately unlimited.

    Without the cache one anonymous GET is five Azure data-plane calls, so a
    trivial flood exhausts a free-tier search service's queries and a Cosmos
    account's RUs from the outside, at no cost to the caller.
    """
    search = _FakeSearch()
    container = _FakeContainer()
    queue = _FakeQueue()
    external = _FakeExternal(
        database=_FakeDatabase(EXPECTED_REVISION),
        clients=_FakeClients(search=search, container=container),
        queue=queue,
    )
    client = _client(external)
    for _ in range(20):
        assert client.get("/health/ready").status_code == 200

    assert (search.calls, container.calls, queue.calls) == (1, 1, 1)


def test_the_cache_expires():
    search = _FakeSearch()
    external = _FakeExternal(
        database=_FakeDatabase(EXPECTED_REVISION),
        clients=_FakeClients(search=search),
    )
    client = _client(external)
    client.get("/health/ready")
    # Pretend the cached round happened longer ago than the window allows.
    assert health._cache is not None
    health._cache = (health._cache[0] - health.CACHE_SECONDS - 1, health._cache[1])
    client.get("/health/ready")

    assert search.calls == 2


def test_a_repeated_failure_logs_one_traceback(caplog):
    """A dependency that stays broken must not fill the log with repeats.

    At one probe every ten seconds, a weekend of failure is ~35,000 identical
    stack traces in a workspace whose free allowance is 5 GB a month - and the
    first occurrence, the only one worth reading, is buried under them.
    """
    external = _FakeExternal(
        database=_FakeDatabase(EXPECTED_REVISION),
        clients=_FakeClients(search=_FakeSearch(raises=PermissionError("Forbidden"))),
    )
    client = _client(external)
    with caplog.at_level("WARNING", logger="app.health"):
        for _ in range(3):
            health._cache = None
            client.get("/health/ready")

    search_warnings = [
        r for r in caplog.records if r.name == "app.health" and r.levelname == "WARNING"
    ]
    assert len(search_warnings) == 3, "every failure is still reported"
    assert sum(1 for r in search_warnings if r.exc_info) == 1, "but only one traceback"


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


def test_known_revisions_matches_the_versions_directory():
    """`KNOWN_REVISIONS` is what tells "behind" from "ahead".

    If it drifts, a database the image genuinely cannot serve is waved
    through as "ahead" - which is the failure mode this whole check exists to
    stop, arriving by the back door.
    """
    versions = pathlib.Path(__file__).resolve().parent.parent / "alembic" / "versions"
    found = set()
    for path in versions.glob("*.py"):
        match = re.search(
            r"""^revision(?::[^=]+)?\s*=\s*['"]([^'"]+)['"]""",
            path.read_text(encoding="utf-8"),
            re.M,
        )
        assert match is not None, f"{path.name} declares no revision"
        found.add(match.group(1))

    assert found == set(KNOWN_REVISIONS), (
        "models/schema_version.py lists revisions that do not match "
        f"alembic/versions: missing {found - set(KNOWN_REVISIONS)}, "
        f"unknown {set(KNOWN_REVISIONS) - found}"
    )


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


def test_every_required_check_exists():
    """`REQUIRED` names keys of `CHECKS`, or the handler raises `KeyError`.

    A rename would turn the one endpoint that explains an outage into a 500
    that explains nothing - and it would look like an application crash
    rather than a one-word typo.
    """
    assert set(health.REQUIRED) <= set(health.CHECKS)


def test_a_hanging_dependency_does_not_hold_the_probe():
    """Failing is handled; hanging is the shape an Azure incident takes.

    No client here sets a timeout, so azure-core's default read timeout of 300
    seconds applies. Without a deadline the whole round waits, the platform's
    five-second probe times out, and after twelve of those the replica leaves
    the load balancer - which is exactly what `REQUIRED` exists to prevent,
    arriving by a route `REQUIRED` cannot see.
    """

    class _HangingSearch:
        async def get_document_count(self) -> int:
            await asyncio.sleep(30)
            raise AssertionError("should have been cut off")

    external = _FakeExternal(
        database=_FakeDatabase(EXPECTED_REVISION),
        clients=_FakeClients(search=_HangingSearch()),
    )
    health.CHECK_TIMEOUT_SECONDS = 0.05
    try:
        response = _client(external).get("/health/ready")
    finally:
        health.CHECK_TIMEOUT_SECONDS = 3.0

    # Answered at all, which is the point - and said what was wrong.
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True, "a hung non-required dependency must not hold traffic back"
    assert body["degraded"] is True
    assert body["checks"]["search"] == "error: TimeoutError"


def test_a_hanging_required_dependency_is_not_ready():
    class _HangingDatabase:
        def session(self):
            raise AssertionError("not reached")

    async def _hang(external):
        await asyncio.sleep(30)
        return "ok"

    original = health.CHECKS["sql"]
    health.CHECKS["sql"] = _hang
    health.CHECK_TIMEOUT_SECONDS = 0.05
    try:
        response = _client(_FakeExternal(database=_HangingDatabase())).get("/health/ready")
    finally:
        health.CHECKS["sql"] = original
        health.CHECK_TIMEOUT_SECONDS = 3.0

    assert response.status_code == 503
    assert response.json()["checks"]["sql"] == "error: TimeoutError"


def test_a_schema_behind_its_image_warns_once(caplog):
    """A forgotten migration lasts hours; it must not log once per probe."""
    external = _FakeExternal(database=_FakeDatabase("b2c3d4e5f6a7"))
    client = _client(external)
    with caplog.at_level("WARNING", logger="app.health"):
        for _ in range(4):
            health._cache = None
            assert client.get("/health/ready").status_code == 503

    warnings = [r for r in caplog.records if r.name == "app.health"]
    assert len(warnings) == 1, "the schema warning repeated on every probe"
    assert "b2c3d4e5f6a7" in warnings[0].getMessage()
