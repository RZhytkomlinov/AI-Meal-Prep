"""add sub to user

Revision ID: 9d5e1c72a1d1
Revises: fe8d2b678fce
Create Date: 2026-08-19 13:20:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9d5e1c72a1d1'
down_revision: Union[str, Sequence[str], None] = 'fe8d2b678fce'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('user', sa.Column('sub', sa.String(length=255), nullable=True))
    op.create_unique_constraint('uq_user_sub', 'user', ['sub'])


def downgrade() -> None:
    op.drop_constraint('uq_user_sub', 'user', type_='unique')
    op.drop_column('user', 'sub')
