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
the revision this code was written for. A probe runs every ten seconds against
at most two replicas; a HEAD on a container, a document count and a one-row
select are rounding errors next to that, and they are the only thing that
distinguishes "configured" from "working".

The failure message is logged rather than returned. The endpoint is public, so
the body says only which dependency failed and with what exception type -
enough to tell a 403 from a timeout - while the line that actually names the
problem goes to the log, where a request id joins it to everything else. The
first version of this endpoint threw the message away entirely, and a plain
login failure cost an ``az containerapp exec`` and a hand-written reproduction
inside the container to identify.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text

from config.settings import Settings
from dependencies.db_deps import get_app_settings, get_external
from external_services import ExternalServices
from models.schema_version import EXPECTED_REVISION
from schemas.health import HealthOut, ReadinessOut

logger = logging.getLogger("app.health")

router = APIRouter(prefix="/health", tags=["health"])

NOT_CONFIGURED = "not configured"


def _failure(name: str, exc: Exception) -> str:
    """Log what went wrong; return only what is safe to publish."""
    logger.warning("Readiness check %s failed: %s", name, exc, exc_info=True)
    return f"error: {type(exc).__name__}"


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
        # Reachable, but nothing has ever been migrated into it.
        logger.warning("Readiness check sql: the database has no alembic_version row")
        return "error: SchemaNotMigrated"
    if revision != EXPECTED_REVISION:
        # Not a warning about tidiness: the application's own queries name
        # columns a behind-schema database does not have, so every request
        # that touches them is a 500. Holding traffic back is correct.
        logger.warning(
            "Readiness check sql: schema is at %s, this code expects %s",
            revision,
            EXPECTED_REVISION,
        )
        return f"error: SchemaMismatch ({revision} != {EXPECTED_REVISION})"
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


@router.get("/ready", response_model=ReadinessOut)
async def ready(
    response: Response, external: ExternalServices = Depends(get_external)
) -> ReadinessOut:
    # Concurrently, because five sequential round trips to five services is a
    # probe that times out on a cold serverless database before it has asked
    # the other four.
    names = ("sql", "cosmos", "search", "blob", "ingestion_queue")
    results = await asyncio.gather(
        _check_sql(external),
        _check_cosmos(external),
        _check_search(external),
        _check_blob(external),
        _check_queue(external),
    )
    checks = dict(zip(names, results, strict=True))

    is_ready = all(not v.startswith("error") for v in checks.values())
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessOut(ready=is_ready, checks=checks)
