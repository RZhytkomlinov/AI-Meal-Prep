"""phase 1: recipe_document upload tracking

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-08

Ingestion became asynchronous, so the upload request returns before the file
is searchable. This table is what the client polls and where a failed
ingestion is recorded; without it a file that fails to parse just never shows
up in search with no explanation.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: str | Sequence[str] | None = "a1b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NOW = sa.text("SYSUTCDATETIME()")


def upgrade() -> None:
    op.create_table(
        "recipe_document",
        # A UUID, not an identity column: it doubles as the AI Search
        # document_id and chunk ids derive from it, so it must exist before
        # the row is written.
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("source_blob", sa.String(length=512), nullable=False),
        sa.Column("content_type", sa.String(length=128), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("visibility", sa.String(length=16), nullable=False, server_default="private"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column("recipe_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("indexed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=_NOW),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=_NOW),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recipe_document")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user.id"],
            name=op.f("fk_recipe_document_user_id_user"),
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_recipe_document_user_id", "recipe_document", ["user_id"])
    op.create_index(
        "ix_recipe_document_user_id_created_at", "recipe_document", ["user_id", "created_at"]
    )
    op.create_index("ix_recipe_document_status", "recipe_document", ["status"])


def downgrade() -> None:
    op.drop_index("ix_recipe_document_status", table_name="recipe_document")
    op.drop_index("ix_recipe_document_user_id_created_at", table_name="recipe_document")
    op.drop_index("ix_recipe_document_user_id", table_name="recipe_document")
    op.drop_table("recipe_document")
