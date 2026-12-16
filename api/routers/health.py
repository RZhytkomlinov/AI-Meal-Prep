"""Liveness and readiness probes.

``/health/live`` answers without touching a dependency - it only says the
process is up. ``/health/ready`` probes each backing service, because a
container that cannot reach SQL should not receive traffic.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text

from config.settings import Settings
from dependencies.db_deps import get_app_settings, get_external
from external_services import ExternalServices
from schemas.health import HealthOut, ReadinessOut

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live", response_model=HealthOut)
async def live(settings: Settings = Depends(get_app_settings)) -> HealthOut:
    return HealthOut(status="ok", app_env=settings.app_env)


@router.get("/ready", response_model=ReadinessOut)
async def ready(
    response: Response, external: ExternalServices = Depends(get_external)
) -> ReadinessOut:
    checks: dict[str, str] = {}

    database = external.database
    if database is None:
        checks["sql"] = "not configured"
    else:
        try:
            async with database.session() as session:
                await session.execute(text("SELECT 1"))
            checks["sql"] = "ok"
        except Exception as exc:
            checks["sql"] = f"error: {type(exc).__name__}"

    clients = external.clients
    checks["cosmos"] = "ok" if clients.cosmos_db is not None else "not configured"
    checks["search"] = "ok" if clients.search_client is not None else "not configured"
    checks["blob"] = "ok" if clients.blob_client is not None else "not configured"

    queue = external.ingestion_queue
    checks["ingestion_queue"] = "ok" if queue is not None else "not configured"

    is_ready = all(not v.startswith("error") for v in checks.values())
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessOut(ready=is_ready, checks=checks)
