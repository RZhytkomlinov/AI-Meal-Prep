"""phase 0: normalise user schema

Revision ID: a1b2c3d4e5f6
Revises: 88953f9aec73
Create Date: 2026-12-08

What this changes and why
-------------------------
* ``user.created_at`` was ``VARCHAR(50)`` holding the token's ``iat`` claim as
  text. That is the token issue time, not the account creation time, and as a
  string every date comparison was lexical. The column is dropped and
  recreated as ``DATETIME`` with a server default. The old values are not
  migrated on purpose: they do not mean what the column name claims.
* ``user.preferences VARCHAR(150)`` becomes the ``user_preference`` table,
  because the agent state expects a list of weighted preferences.
* ``allergies`` had ``unique=True`` on ``user_id`` (so one allergy per user)
  and no foreign key. Replaced by ``allergy`` with a composite unique
  constraint and ``ON DELETE CASCADE``.
* ``user.sub`` becomes ``NOT NULL``: it is the real identity and every row is
  created from a verified token, so a null there is a bug.
* ``user_favorite_recipes`` FK is recreated with ``ON DELETE CASCADE``.
* ``tenant_id`` is added nullable, reserved for the organisation model.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: str | Sequence[str] | None = "88953f9aec73"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NOW = sa.text("SYSUTCDATETIME()")

# Drops the server-named UNIQUE constraint on [user].[username], whatever it is
# called on this server. Written as T-SQL because the name differs per database.
DROP_UNNAMED_USERNAME_UQ = """
DECLARE @constraint NVARCHAR(256);
SELECT @constraint = kc.name
FROM sys.key_constraints AS kc
WHERE kc.parent_object_id = OBJECT_ID(N'[user]')
  AND kc.type = 'UQ'
  AND EXISTS (
      SELECT 1
      FROM sys.index_columns AS ic
      JOIN sys.columns AS c
        ON c.object_id = ic.object_id AND c.column_id = ic.column_id
      WHERE ic.object_id = kc.parent_object_id
        AND ic.index_id = kc.unique_index_id
        AND c.name = 'username'
  );
IF @constraint IS NOT NULL
    EXEC(N'ALTER TABLE [user] DROP CONSTRAINT [' + @constraint + N']');
"""


def upgrade() -> None:
    # --- user ---------------------------------------------------------------
    op.drop_column("user", "created_at")
    op.add_column(
        "user", sa.Column("created_at", sa.DateTime(), nullable=False, server_default=_NOW)
    )
    op.add_column(
        "user", sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=_NOW)
    )
    op.add_column("user", sa.Column("email", sa.String(length=320), nullable=True))
    op.add_column("user", sa.Column("display_name", sa.String(length=255), nullable=True))
    op.add_column("user", sa.Column("tenant_id", sa.String(length=64), nullable=True))
    op.create_index("ix_user_tenant_id", "user", ["tenant_id"])

    # SQL Server refuses ALTER COLUMN while an index or unique constraint
    # references the column, so both uniques come off first. The one on
    # username was created inline (unique=True) in the init migration and
    # therefore has a server-generated name - look it up rather than guess.
    op.execute(sa.text(DROP_UNNAMED_USERNAME_UQ))
    op.drop_constraint("uq_user_sub", "user", type_="unique")

    # Widen username: 50 chars does not fit a UPN. No longer unique - Entra
    # guest accounts can collide on preferred_username, and sub is the identity.
    op.alter_column(
        "user", "username", type_=sa.String(length=255), existing_type=sa.String(length=50),
        existing_nullable=True,
    )

    # Rows predating Entra login cannot be authenticated; remove them so the
    # NOT NULL below succeeds. (Dev data only - there is no way to associate
    # an orphaned row with a subject.)
    op.execute(sa.text("DELETE FROM [user] WHERE [sub] IS NULL"))
    op.alter_column(
        "user", "sub", type_=sa.String(length=255), existing_type=sa.String(length=255),
        nullable=False,
    )
    op.create_unique_constraint("uq_user_sub", "user", ["sub"])
    op.create_index("ix_user_username", "user", ["username"])

    op.drop_column("user", "preferences")

    # --- allergy ------------------------------------------------------------
    op.drop_table("allergies")
    op.create_table(
        "allergy",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False, server_default="avoid"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_allergy")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"],
            name=op.f("fk_allergy_user_id_user"), ondelete="CASCADE",
        ),
        sa.UniqueConstraint("user_id", "label", name="uq_allergy_user_id_label"),
    )
    op.create_index("ix_allergy_user_id", "allergy", ["user_id"])

    # --- user_preference ----------------------------------------------------
    op.create_table(
        "user_preference",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.String(length=255), nullable=False),
        sa.Column("weight", sa.Float(), nullable=False, server_default="1.0"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_preference")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"],
            name=op.f("fk_user_preference_user_id_user"), ondelete="CASCADE",
        ),
        sa.UniqueConstraint("user_id", "key", name="uq_user_preference_user_id_key"),
    )
    op.create_index("ix_user_preference_user_id", "user_preference", ["user_id"])

    # --- user_favorite_recipes: add cascade ---------------------------------
    op.drop_constraint(
        "fk_user_favorite_recipes_user_id_user", "user_favorite_recipes", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_user_favorite_recipes_user_id_user",
        "user_favorite_recipes", "user",
        ["user_id"], ["id"], ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_user_favorite_recipes_user_id_user", "user_favorite_recipes", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_user_favorite_recipes_user_id_user",
        "user_favorite_recipes", "user", ["user_id"], ["id"],
    )

    op.drop_index("ix_user_preference_user_id", table_name="user_preference")
    op.drop_table("user_preference")

    op.drop_index("ix_allergy_user_id", table_name="allergy")
    op.drop_table("allergy")
    op.create_table(
        "allergies",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("allergy", sa.String(length=50), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_allergies")),
        sa.UniqueConstraint("user_id", name=op.f("uq_allergies_user_id")),
    )

    op.add_column("user", sa.Column("preferences", sa.String(length=150), nullable=True))
    op.drop_index("ix_user_username", table_name="user")
    op.drop_constraint("uq_user_sub", "user", type_="unique")
    op.alter_column(
        "user", "sub", type_=sa.String(length=255), existing_type=sa.String(length=255),
        nullable=True,
    )
    op.alter_column(
        "user", "username", type_=sa.String(length=50), existing_type=sa.String(length=255),
        existing_nullable=True,
    )
    op.create_unique_constraint("uq_user_sub", "user", ["sub"])
    op.create_unique_constraint("uq_user_username", "user", ["username"])
    op.drop_index("ix_user_tenant_id", table_name="user")
    op.drop_column("user", "tenant_id")
    op.drop_column("user", "display_name")
    op.drop_column("user", "email")
    op.drop_column("user", "updated_at")
    op.drop_column("user", "created_at")
    op.add_column("user", sa.Column("created_at", sa.String(length=50), nullable=True))
