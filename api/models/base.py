"""Declarative base, naming conventions and a portable UTC timestamp.

Two things here earn their keep:

* The naming convention. Without it Alembic autogenerate emits
  ``DROP CONSTRAINT None`` for inline constraints on SQL Server and
  downgrades are unusable.
* ``utcnow()``. Writing ``server_default=text("SYSUTCDATETIME()")`` hardcodes
  a T-SQL function into the model, so the schema can only ever be created on
  SQL Server - which forces every test to run against live Azure SQL. This
  compiles per dialect instead, so the same models build on SQLite in tests
  and on SQL Server in production.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, MetaData
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql import expression

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class utcnow(expression.FunctionElement):
    """Server-side "now, in UTC", rendered per dialect."""

    type = DateTime()
    inherit_cache = True


@compiles(utcnow, "mssql")
def _utcnow_mssql(element, compiler, **kw) -> str:
    return "SYSUTCDATETIME()"


@compiles(utcnow, "sqlite")
def _utcnow_sqlite(element, compiler, **kw) -> str:
    return "(STRFTIME('%Y-%m-%d %H:%M:%f', 'NOW'))"


@compiles(utcnow, "postgresql")
def _utcnow_postgresql(element, compiler, **kw) -> str:
    return "(NOW() AT TIME ZONE 'utc')"


@compiles(utcnow)
def _utcnow_default(element, compiler, **kw) -> str:
    return "CURRENT_TIMESTAMP"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """Server-set timestamps, so values do not depend on the app server clock."""

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=utcnow())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=utcnow(), onupdate=utcnow()
    )
