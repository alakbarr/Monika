"""Add performance indexes for news_items, news_digest, and fedwatch_probabilities.

Revision ID: 0002_scraper_perf_indexes
Revises: 0001_initial_schema
Create Date: 2026-11-28 00:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_scraper_perf_indexes"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEX_SPECS: tuple[tuple[str, str, list[str]], ...] = (
    ("idx_news_fetched_at", "news_items", ["fetched_at"]),
    ("idx_news_impact_fetched", "news_items", ["impact", "fetched_at"]),
    ("idx_news_digest_generated_at", "news_digest", ["generated_at"]),
    ("idx_fedwatch_fetched_at", "fedwatch_probabilities", ["fetched_at"]),
)


def _get_existing_tables_and_indexes() -> tuple[set[str], dict[str, set[str]], bool]:
    ctx = op.get_context()
    if ctx.as_sql:
        return set(), {}, True
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    indexes: dict[str, set[str]] = {}
    for tbl in tables:
        indexes[tbl] = {name for idx in insp.get_indexes(tbl) if isinstance(name := idx.get("name"), str)}
    return tables, indexes, False


def upgrade() -> None:
    existing_tables, existing_indexes, offline = _get_existing_tables_and_indexes()
    for idx_name, table_name, columns in _INDEX_SPECS:
        if offline or (table_name in existing_tables and idx_name not in existing_indexes.get(table_name, set())):
            op.create_index(idx_name, table_name, columns, unique=False)


def downgrade() -> None:
    existing_tables, existing_indexes, offline = _get_existing_tables_and_indexes()
    for idx_name, table_name, _columns in reversed(_INDEX_SPECS):
        if offline or (table_name in existing_tables and idx_name in existing_indexes.get(table_name, set())):
            op.drop_index(idx_name, table_name=table_name)
