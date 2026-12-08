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

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from config.clients import AzureClients
from config.database import Database
from config.logger import get_logger
from config.settings import Settings, get_settings
from rags.ingestion_queue import create_queue_backend

logger = get_logger("app.lifespan")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = get_settings()
    app.state.settings = settings
    app.state.database = None
    app.state.azure_clients = None
    app.state.ingestion_queue = None
    app.state.ingestion_worker_task = None

    logger.info("Starting API (app_env=%s)", settings.app_env)

    if settings.sql.configured:
        app.state.database = Database(settings.sql)
    else:
        logger.warning("Azure SQL not configured; database-backed routes will fail")

    app.state.azure_clients = await AzureClients.create(settings)

    # The ingestion queue is only reachable when Blob Storage is configured,
    # since queues live on the same storage account. Upload returns a clear
    # error if it is missing rather than failing startup.
    if app.state.azure_clients.blob is not None:
        try:
            app.state.ingestion_queue = await create_queue_backend(settings)
        except Exception:
            logger.exception("Could not create the ingestion queue; uploads will fail")
    else:
        logger.warning("Blob Storage not configured; recipe uploads are unavailable")

    worker = None
    if (
        settings.ingestion.use_in_process_queue
        and app.state.ingestion_queue is not None
        and app.state.database is not None
    ):
        # Local development convenience only: run the worker inside the API so
        # there is one process to start. Deployed, the worker is its own
        # container (python -m rags.worker).
        from rags.worker import IngestionWorker

        worker = IngestionWorker(
            queue=app.state.ingestion_queue,
            clients=app.state.azure_clients,
            database=app.state.database,
            settings=settings,
        )
        app.state.ingestion_worker_task = asyncio.create_task(worker.run())
        logger.info("In-process ingestion worker started")

    try:
        yield
    finally:
        logger.info("Shutting down API")

        if worker is not None:
            worker.request_stop()
        task = app.state.ingestion_worker_task
        if task is not None:
            # Give the worker a moment to finish the message in hand, then
            # stop waiting: shutdown must not hang on a slow embedding call.
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=10)
            if not task.done():
                task.cancel()

        if app.state.ingestion_queue is not None:
            await app.state.ingestion_queue.aclose()
        if app.state.azure_clients is not None:
            await app.state.azure_clients.aclose()
        if app.state.database is not None:
            await app.state.database.dispose()
