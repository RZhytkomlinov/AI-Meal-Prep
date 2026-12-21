"""
Application startup/shutdown.

All the wiring lives in ``external_services.ExternalServices``; this only attaches the
result to ``app.state`` for the dependencies in ``dependencies/`` to read, and
closes it on shutdown. Previously every resource was a module-level global
built during import, which meant importing a router opened connection pools,
tests could not run without live Azure credentials, and nothing was closed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from external_services import ExternalServices
from observability.logger import get_logger
from observability.tracing import shutdown_tracing

logger = get_logger("app.lifespan")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = app.state.settings  # attached by create_app
    logger.info("Starting API (app_env=%s)", settings.app_env)

    external = await ExternalServices.create(settings)
    app.state.external = external
    try:
        yield
    finally:
        logger.info("Shutting down API")
        await external.aclose()
        await shutdown_tracing()
