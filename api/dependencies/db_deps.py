"""Request-scoped database and settings dependencies."""

from __future__ import annotations

from collections.abc import AsyncGenerator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from config.clients import AzureClients
from config.database import Database
from config.settings import Settings, get_settings


def get_app_settings() -> Settings:
    """Settings are process-wide and cached; no request needed."""
    return get_settings()


def get_database(request: Request) -> Database:
    """The engine created in the application lifespan."""
    database: Database | None = getattr(request.app.state, "database", None)
    if database is None:
        raise RuntimeError("Database not initialised; check the application lifespan")
    return database


def get_azure_clients(request: Request) -> AzureClients:
    clients: AzureClients | None = getattr(request.app.state, "azure_clients", None)
    if clients is None:
        raise RuntimeError("Azure clients not initialised; check the application lifespan")
    return clients


async def get_db_session(request: Request) -> AsyncGenerator[AsyncSession, None]:
    """Yield a session per request, committed/rolled back by the caller."""
    async with get_database(request).session() as session:
        yield session


def get_graph(request: Request):
    """The compiled agent graph from the application lifespan."""
    graph = getattr(request.app.state, "graph", None)
    if graph is None:
        raise RuntimeError(
            "Agent graph not initialised; check the application lifespan and "
            "the logs for a compilation failure"
        )
    return graph


def get_agent_store(request: Request):
    """The long-term memory store, or None if unavailable."""
    return getattr(request.app.state, "agent_store", None)
