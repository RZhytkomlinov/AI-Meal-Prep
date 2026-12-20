"""Async SQLAlchemy engine/session management for Azure SQL."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from config.settings import AzureSQLSettings
from config.sqlalchemy_config import AzureSQLTokenListener, build_azure_sql_url
from observability.logger import logger


class Database:
    """Owns one async engine and its sessionmaker.

    Created once in the application lifespan rather than at import time, so
    importing a module never opens a connection pool (which made tests and
    alembic slow and made the first request time out).
    """

    def __init__(self, sql: AzureSQLSettings) -> None:
        self._token_listener: AzureSQLTokenListener | None = None

        self.engine: AsyncEngine = create_async_engine(
            build_azure_sql_url(sql, use_sync=False),
            echo=sql.echo,
            pool_pre_ping=True,
            pool_recycle=1800,
        )

        if sql.use_mi:
            self._token_listener = AzureSQLTokenListener(client_id=sql.mi_id)
            event.listen(self.engine.sync_engine, "do_connect", self._token_listener)
            logger.info("Azure SQL: Managed Identity / DefaultAzureCredential auth")
        else:
            logger.warning("Azure SQL: username+password auth (prefer Managed Identity)")

        self._session_factory = async_sessionmaker(
            bind=self.engine, class_=AsyncSession, expire_on_commit=False
        )

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[AsyncSession, None]:
        """Context manager yielding a session, rolling back on error."""
        async with self._session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def dispose(self) -> None:
        await self.engine.dispose()
        if self._token_listener is not None:
            self._token_listener.close()
