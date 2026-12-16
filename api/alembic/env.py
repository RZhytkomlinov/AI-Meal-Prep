"""
Alembic environment.

Rewritten because the previous version imported ``config.db_settings`` (now
folded into ``config.settings``), called ``Database`` with an old signature,
and fell back to ``sqlalchemy.url`` in alembic.ini, which is still the
``driver://user:pass@localhost/dbname`` placeholder.

Migrations run on a *synchronous* pyodbc engine built from the same settings
the app uses, so there is one source of truth for the connection, and the
Managed Identity token listener is attached when MI is enabled.
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig

from sqlalchemy import create_engine, event

from alembic import context

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# Importing the package registers every model on Base.metadata.
import models  # noqa: F401
from config.settings import Settings, get_settings
from config.sqlalchemy_config import AzureSQLTokenListener, build_azure_sql_url
from models.base import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _url(settings: Settings) -> str:
    return build_azure_sql_url(settings.sql, use_sync=True).render_as_string(hide_password=False)


def run_migrations_offline(settings: Settings) -> None:
    context.configure(
        url=_url(settings),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online(settings: Settings) -> None:
    engine = create_engine(build_azure_sql_url(settings.sql, use_sync=True))

    listener: AzureSQLTokenListener | None = None
    if settings.sql.use_mi:
        listener = AzureSQLTokenListener(client_id=settings.sql.mi_id)
        event.listen(engine, "do_connect", listener)

    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
        if listener is not None:
            listener.close()


# Composition root: alembic is its own process, so it resolves settings once here.
if context.is_offline_mode():
    run_migrations_offline(get_settings())
else:
    run_migrations_online(get_settings())
