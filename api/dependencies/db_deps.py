"""Request-scoped database and settings dependencies."""

from __future__ import annotations

from collections.abc import AsyncGenerator

from fastapi import Depends, Request
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from sqlalchemy.ext.asyncio import AsyncSession

from config.clients import AzureClients
from config.database import Database
from config.settings import Settings
from external_services import ExternalServices


def get_app_settings(request: Request) -> Settings:
    """The settings the application was created with (see ``create_app``).

    Tests override this with ``app.dependency_overrides`` or simply build the
    app from their own ``Settings``.
    """
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is None:
        raise RuntimeError("Settings not attached; build the app with create_app(settings)")
    return settings


def get_external(request: Request) -> ExternalServices:
    """The container built in the application lifespan."""
    external: ExternalServices | None = getattr(request.app.state, "external", None)
    if external is None:
        raise RuntimeError("External services not initialised; check the application lifespan")
    return external


def get_database(external: ExternalServices = Depends(get_external)) -> Database:
    if external.database is None:
        raise RuntimeError("Database not configured; set the AZURE_SQL_* settings")
    return external.database


def get_azure_clients(external: ExternalServices = Depends(get_external)) -> AzureClients:
    return external.clients


async def get_db_session(
    database: Database = Depends(get_database),
) -> AsyncGenerator[AsyncSession, None]:
    """Yield a session per request, committed/rolled back by the caller."""
    async with database.session() as session:
        yield session


def get_graph(external: ExternalServices = Depends(get_external)) -> CompiledStateGraph:
    """The compiled agent graph."""
    if external.graph is None:
        raise RuntimeError(
            "Agent graph not initialised; check the application lifespan and "
            "the logs for a compilation failure"
        )
    return external.graph


def get_agent_store(external: ExternalServices = Depends(get_external)) -> BaseStore:
    """The long-term memory store. Built with the graph, so missing only if that failed."""
    if external.agent_store is None:
        raise RuntimeError("Agent store not initialised; check the logs for a graph failure")
    return external.agent_store
