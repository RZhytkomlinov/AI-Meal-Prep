"""Liveness and readiness probes.

``/health/live`` answers without touching a dependency - it only says the
process is up. ``/health/ready`` probes each backing service, because a
container that cannot reach SQL should not receive traffic.

**A readiness check that cannot fail is worse than no readiness check**, and
this endpoint used to be mostly those. Four of its five entries reported "ok"
when a client *object* had been constructed, which happens at startup from
configuration alone and says nothing about whether the service is reachable or
the identity is allowed to call it. The fifth ran ``SELECT 1``, which a
database answers whatever its schema holds.

Both halves of that were demonstrated on the same afternoon, on the deployed
stack, with this endpoint returning 200 and every check "ok":

* the apps' managed identity had no ``Search Index Data Contributor``
  assignment, so every data-plane call to Azure AI Search answered 403 and the
  worker gave up on each document after four attempts - while ``search`` read
  "ok", because the ``SearchClient`` had been built;
* the database was a migration behind, so every query naming
  ``recipe_document.ocr_pages`` failed with "Invalid column name" - while
  ``sql`` read "ok", because ``SELECT 1`` does not name a column.

So each dependency now makes one real, cheap metadata call with the credential
it would use for work, and the SQL check compares ``alembic_version`` against
the revision this code was written for.

Three things about *how* that is done matter more than the checks themselves,
and each exists because the obvious version is worse.

**Only SQL decides readiness.** The verdict used to be "every check is ok",
which was harmless when four of them could not fail and is not harmless now:
these are shared dependencies, so a two-minute blip in Azure AI Search would
fail the probe on every replica at once, Container Apps would drop them all
out of the load balancer, and the API would serve nothing - including
``/auth/me``, allergies and the recipe list, none of which touch search. SQL
is the one dependency without which no request can be served, so it alone
gates traffic; the rest are reported in the body, where a human and a
dashboard can see them, and ``degraded`` says so in one word.

**The result is cached for a few seconds.** This endpoint is unauthenticated,
publicly reachable and deliberately exempt from rate limiting - ``main.py``
explains why - which was free when it cost one ``SELECT 1`` and is not when it
costs five calls against quota-metered services. Without a cache, one GET from
anybody who knows the URL becomes five Azure data-plane calls, with no token
and no limit: a trivial flood exhausts a free-tier search service's queries
and a Cosmos account's RUs from the outside. A probe answering from a
five-second-old check is still enormously more truthful than one that never
called anything, and the platform's own interval is ten seconds, so nothing is
lost.

**A schema *ahead* of this code is not a failure.** Migrations here are the
admin's job and are run before the image that needs them is deployed, so for
the minutes between the two every running replica is older than the database.
Treating that as unready would mean a routine additive migration took the
application offline, and that a rollback could never become ready again. Only
a database *behind* this code breaks queries, and "behind" means the
database's revision is one this image has a migration file for.

The failure message is logged rather than returned. The endpoint is public, so
the body says only which dependency failed and with what exception type -
enough to tell a 403 from a timeout - while the line that actually names the
problem goes to the log. The first version of this endpoint threw the message
away entirely, and a plain login failure arrived as a bare ``InterfaceError``,
which cost an ``az containerapp exec`` and a hand-written reproduction inside
the container to identify. The traceback is logged the first time a check
starts failing and not on every repeat: at one probe per ten seconds a
dependency that stays broken over a weekend is 35,000 identical stack traces
in an Application Insights workspace whose free allowance is 5 GB a month.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text

from config.settings import Settings
from dependencies.db_deps import get_app_settings, get_external
from external_services import ExternalServices
from models.schema_version import EXPECTED_REVISION, KNOWN_REVISIONS
from schemas.health import HealthOut, ReadinessOut

logger = logging.getLogger("app.health")

router = APIRouter(prefix="/health", tags=["health"])

NOT_CONFIGURED = "not configured"

# How long a completed set of checks may be reused. Shorter than the platform's
# ten-second probe interval, so a probe never sees a cached answer, while a
# flood of anonymous requests is collapsed into one round of real calls.
CACHE_SECONDS = 5.0

# Which dependency decides whether this replica gets traffic. See the module
# docstring: everything else is reported, not enforced.
REQUIRED = ("sql",)

# Dependencies whose check is currently failing, so the traceback is logged on
# the transition into failure rather than on every probe.
_failing: set[str] = set()


def _failure(name: str, exc: Exception) -> str:
    """Log what went wrong; return only what is safe to publish."""
    first = name not in _failing
    _failing.add(name)
    logger.warning(
        "Readiness check %s failed: %s", name, exc, exc_info=first, extra={"check": name}
    )
    return f"error: {type(exc).__name__}"


def _recovered(name: str) -> None:
    if name in _failing:
        _failing.discard(name)
        logger.info("Readiness check %s recovered", name, extra={"check": name})


@router.get("/live", response_model=HealthOut)
async def live(settings: Settings = Depends(get_app_settings)) -> HealthOut:
    return HealthOut(status="ok", app_env=settings.app_env)


async def _check_sql(external: ExternalServices) -> str:
    database = external.database
    if database is None:
        return NOT_CONFIGURED
    try:
        async with database.session() as session:
            await session.execute(text("SELECT 1"))
            result = await session.execute(text("SELECT version_num FROM alembic_version"))
            revision = result.scalar_one_or_none()
    except Exception as exc:
        return _failure("sql", exc)

    if revision is None:
        logger.warning("Readiness check sql: the database has no alembic_version row")
        return "error: SchemaNotMigrated"
    if revision != EXPECTED_REVISION:
        if revision in KNOWN_REVISIONS:
            # Behind: this image has a migration file for where the database
            # is, so columns this code names do not exist there yet and every
            # request that touches them is a 500. Hold traffic back.
            logger.warning(
                "Readiness check sql: schema is at %s, this code expects %s",
                revision,
                EXPECTED_REVISION,
            )
            return f"error: SchemaBehind ({revision} != {EXPECTED_REVISION})"
        # Ahead, or at least somewhere this image has never heard of - which
        # is what a migration applied before its deployment looks like, and
        # what a rollback looks like. Say so, but serve: the alternative is
        # that running a migration takes the application down.
        logger.info(
            "Readiness check sql: schema is at %s, ahead of this image's %s",
            revision,
            EXPECTED_REVISION,
        )
        return f"ok (schema ahead: {revision})"
    return "ok"


async def _check_search(external: ExternalServices) -> str:
    client = external.clients.search_client
    if client is None:
        return NOT_CONFIGURED
    try:
        await client.get_document_count()
    except Exception as exc:
        return _failure("search", exc)
    return "ok"


async def _check_blob(external: ExternalServices) -> str:
    if external.clients.blob_client is None:
        return NOT_CONFIGURED
    try:
        await external.clients.require_blob_container().get_container_properties()
    except Exception as exc:
        return _failure("blob", exc)
    return "ok"


async def _check_cosmos(external: ExternalServices) -> str:
    database = external.clients.cosmos_db
    if database is None:
        return NOT_CONFIGURED
    try:
        await database.read()
    except Exception as exc:
        return _failure("cosmos", exc)
    return "ok"


async def _check_queue(external: ExternalServices) -> str:
    queue = external.ingestion_queue
    if queue is None:
        return NOT_CONFIGURED
    try:
        await queue.ping()
    except Exception as exc:
        return _failure("ingestion_queue", exc)
    return "ok"


# Name to check, in one structure. Two parallel sequences - a tuple of names
# and a separately written `gather` - would be aligned by hand, and a
# permutation would report every dependency under the wrong name with nothing
# failing to say so.
CHECKS: dict[str, Callable[[ExternalServices], Awaitable[str]]] = {
    "sql": _check_sql,
    "cosmos": _check_cosmos,
    "search": _check_search,
    "blob": _check_blob,
    "ingestion_queue": _check_queue,
}

_cache: tuple[float, dict[str, str]] | None = None
_lock = asyncio.Lock()


async def run_checks(external: ExternalServices) -> dict[str, str]:
    """Every check, concurrently, at most once per ``CACHE_SECONDS``.

    Concurrently, because five sequential round trips to five services is a
    probe that times out on a cold serverless database before it has asked the
    other four. Under a lock, so a burst of requests waits for one round of
    calls rather than each starting its own.
    """
    global _cache

    now = time.monotonic()
    cached = _cache
    if cached is not None and now - cached[0] < CACHE_SECONDS:
        return cached[1]

    async with _lock:
        # Somebody may have refreshed it while this request waited.
        cached = _cache
        now = time.monotonic()
        if cached is not None and now - cached[0] < CACHE_SECONDS:
            return cached[1]

        names = list(CHECKS)
        results = await asyncio.gather(*(CHECKS[name](external) for name in names))
        checks = dict(zip(names, results, strict=True))
        for name, result in checks.items():
            if not result.startswith("error"):
                _recovered(name)
        _cache = (time.monotonic(), checks)
        return checks


@router.get("/ready", response_model=ReadinessOut)
async def ready(
    response: Response, external: ExternalServices = Depends(get_external)
) -> ReadinessOut:
    checks = await run_checks(external)

    is_ready = all(not checks[name].startswith("error") for name in REQUIRED)
    degraded = any(value.startswith("error") for value in checks.values())
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessOut(ready=is_ready, degraded=degraded, checks=checks)
