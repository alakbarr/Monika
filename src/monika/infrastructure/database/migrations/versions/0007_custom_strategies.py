"""Add custom_strategies table for Lab Strategy Backtest persistence.

Revision ID: 0007_custom_strategies
Revises: 0006_chart_drawings_and_pending_orders
Create Date: 2026-12-04 08:15:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_custom_strategies"
down_revision: Union[str, None] = "0006_chart_drawings_and_pending_orders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE_NAME = "custom_strategies"
_INDEXES = (
    ("idx_custom_strategies_mode_sym", ["mode", "symbol"]),
    ("idx_custom_strategies_updated", ["updated_at"]),
)


def _list_indexes_raw(bind: Any, table_name: str) -> set[str]:
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect_name == "sqlite":
        rows = bind.execute(
            sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :tbl"),
            {"tbl": table_name},
        ).fetchall()
    else:
        rows = bind.execute(
            sa.text("SELECT indexname FROM pg_indexes WHERE tablename = :tbl"),
            {"tbl": table_name},
        ).fetchall()
    return {str(r[0]) for r in rows if r and r[0]}


def _inspect_state() -> tuple[set[str], set[str], bool]:
    ctx = op.get_context()
    if ctx.as_sql:
        return set(), set(), True
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    indexes = _list_indexes_raw(bind, _TABLE_NAME) if _TABLE_NAME in tables else set()
    return tables, indexes, False


def upgrade() -> None:
    tables, indexes, offline = _inspect_state()

    if offline or _TABLE_NAME not in tables:
        op.create_table(
            _TABLE_NAME,
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("mode", sa.String(20), nullable=False),
            sa.Column("symbol", sa.String(20), nullable=False),
            sa.Column("timeframe", sa.String(10), nullable=False),
            sa.Column("visual_rules_json", sa.Text(), nullable=True),
            sa.Column("python_code", sa.Text(), nullable=True),
            sa.Column("compiled_code", sa.Text(), nullable=True),
            sa.Column("last_validation_status", sa.String(24), nullable=False),
            sa.Column("last_validation_error", sa.Text(), nullable=True),
            sa.Column("last_backtest_run_id", sa.Integer(), nullable=True),
            sa.Column("created_by", sa.String(64), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    for idx_name, cols in _INDEXES:
        if offline or idx_name not in indexes:
            op.create_index(idx_name, _TABLE_NAME, cols, unique=False)


def downgrade() -> None:
    tables, indexes, offline = _inspect_state()

    for idx_name, _cols in reversed(_INDEXES):
        if offline or idx_name in indexes:
            op.drop_index(idx_name, table_name=_TABLE_NAME)

    if offline or _TABLE_NAME in tables:
        op.drop_table(_TABLE_NAME)
