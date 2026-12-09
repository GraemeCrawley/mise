"""recipe flow: cached step tree for the recipe-table view

Revision ID: c4e8a2f6b901
Revises: b7d2f4a9c113
Create Date: 2026-12-08 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c4e8a2f6b901'
down_revision: Union[str, Sequence[str], None] = 'b7d2f4a9c113'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'recipeflow',
        sa.Column('recipe_id', sa.Integer(), sa.ForeignKey('recipe.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('content_hash', sa.String(), nullable=False),
        sa.Column('flow', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('recipeflow')
