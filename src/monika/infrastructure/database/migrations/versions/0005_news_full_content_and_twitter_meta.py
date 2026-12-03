"""Add full_content and metadata_json columns to news_items.

Revision ID: 0005_news_full_content_and_twitter_meta
Revises: 0004_agent_rooms_memories_skills
Create Date: 2026-12-04 05:35:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005_news_full_content_and_twitter_meta"
down_revision: Union[str, None] = "0004_agent_rooms_memories_skills"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NEWS_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    ("full_content", sa.Text()),
    ("metadata_json", sa.Text()),
)


def _inspect_news_table() -> tuple[bool, set[str], set[str], bool]:
    ctx = op.get_context()
    if ctx.as_sql:
        return True, set(), set(), True
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    if "news_items" not in tables:
        return False, set(), set(), False
    cols = {str(c.get("name")) for c in insp.get_columns("news_items") if c.get("name")}
    indexes = {str(idx.get("name")) for idx in insp.get_indexes("news_items") if idx.get("name")}
    return True, cols, indexes, False


def upgrade() -> None:
    has_table, existing_cols, existing_indexes, offline = _inspect_news_table()
    if not has_table and not offline:
        return
    for col_name, col_type in _NEWS_COLUMNS:
        if offline or col_name not in existing_cols:
            op.add_column("news_items", sa.Column(col_name, col_type, nullable=True))
    if not offline and "ix_news_items_source" not in existing_indexes:
        op.create_index("ix_news_items_source", "news_items", ["source"], unique=False)


def downgrade() -> None:
    has_table, existing_cols, _existing_indexes, offline = _inspect_news_table()
    if not has_table and not offline:
        return
    for col_name, _col_type in reversed(_NEWS_COLUMNS):
        if offline:
            op.drop_column("news_items", col_name)
        elif col_name in existing_cols:
            with op.batch_alter_table("news_items") as batch_op:
                batch_op.drop_column(col_name)
