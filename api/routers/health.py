"""Liveness and readiness probes.

``/health/live`` answers without touching a dependency - it only says the
process is up. ``/health/ready`` probes each backing service, because a
container that cannot reach SQL should not receive traffic.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import text

from config.settings import Settings
from dependencies.db_deps import get_app_settings
from schemas.health import HealthOut, ReadinessOut

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live", response_model=HealthOut)
async def live(settings: Settings = Depends(get_app_settings)) -> HealthOut:
    return HealthOut(status="ok", app_env=settings.app_env)


@router.get("/ready", response_model=ReadinessOut)
async def ready(request: Request, response: Response) -> ReadinessOut:
    checks: dict[str, str] = {}

    database = getattr(request.app.state, "database", None)
    if database is None:
        checks["sql"] = "not configured"
    else:
        try:
            async with database.session() as session:
                await session.execute(text("SELECT 1"))
            checks["sql"] = "ok"
        except Exception as exc:
            checks["sql"] = f"error: {type(exc).__name__}"

    clients = getattr(request.app.state, "azure_clients", None)
    if clients is None:
        checks["azure"] = "not initialised"
    else:
        checks["cosmos"] = "ok" if clients.cosmos_db is not None else "not configured"
        checks["search"] = "ok" if clients.search is not None else "not configured"
        checks["blob"] = "ok" if clients.blob is not None else "not configured"

    queue = getattr(request.app.state, "ingestion_queue", None)
    checks["ingestion_queue"] = "ok" if queue is not None else "not configured"

    is_ready = all(not v.startswith("error") for v in checks.values())
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessOut(ready=is_ready, checks=checks)
