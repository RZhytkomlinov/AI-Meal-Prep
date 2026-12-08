"""
Application startup/shutdown.

Every long-lived resource (SQL engine, Azure clients, MCP client) is created
here and attached to ``app.state``, then closed on shutdown. Previously these
were module-level globals built during import, which meant importing a router
opened connection pools, tests could not run without live Azure credentials,
and nothing was ever closed.

Startup is tolerant: a service that is not configured logs a warning and is
left unset rather than killing the process, so the API still boots for local
work on one slice of the system. ``/health/ready`` reports what is missing.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from config.clients import AzureClients
from config.database import Database
from config.logger import get_logger
from config.settings import Settings, get_settings

logger = get_logger("app.lifespan")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = get_settings()
    app.state.settings = settings
    app.state.database = None
    app.state.azure_clients = None

    logger.info("Starting API (app_env=%s)", settings.app_env)

    if settings.sql.configured:
        app.state.database = Database(settings.sql)
    else:
        logger.warning("Azure SQL not configured; database-backed routes will fail")

    app.state.azure_clients = await AzureClients.create(settings)

    try:
        yield
    finally:
        logger.info("Shutting down API")
        if app.state.azure_clients is not None:
            await app.state.azure_clients.aclose()
        if app.state.database is not None:
            await app.state.database.dispose()
