"""Widen model and provider columns across token_usage_log, backtest_trade, and llm_benchmark_result.

Revision ID: 0009_widen_model_provider_columns
Revises: 0008_custom_indicators
Create Date: 2026-12-07 08:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009_widen_model_provider_columns"
down_revision: Union[str, None] = "0008_custom_indicators"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMN_SPECS: tuple[tuple[str, str, int, int, bool], ...] = (
    ("token_usage_log", "provider", 20, 64, False),
    ("token_usage_log", "model_name", 50, 160, False),
    ("token_usage_log", "cost_source", 32, 64, True),
    ("token_usage_log", "slot_name", 20, 40, False),
    ("backtest_trade", "model_used", 50, 160, True),
    ("llm_benchmark_result", "provider", 40, 64, False),
)


def _inspect_columns() -> tuple[dict[str, dict[str, int | None]], bool, str]:
    ctx = op.get_context()
    dialect_name = getattr(getattr(ctx, "dialect", None), "name", "")
    if ctx.as_sql:
        return {}, True, dialect_name
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    table_widths: dict[str, dict[str, int | None]] = {}
    for table_name in ("token_usage_log", "backtest_trade", "llm_benchmark_result"):
        if table_name not in tables:
            continue
        col_map: dict[str, int | None] = {}
        for col_info in insp.get_columns(table_name):
            col_type = col_info.get("type")
            length = getattr(col_type, "length", None)
            col_map[str(col_info["name"])] = int(length) if isinstance(length, int) else None
        table_widths[table_name] = col_map
    return table_widths, False, dialect_name


def _alter_column_width(
    table_name: str,
    col_name: str,
    from_len: int,
    to_len: int,
    nullable: bool,
    *,
    offline: bool,
    dialect_name: str,
) -> None:
    if offline:
        if dialect_name != "sqlite":
            op.alter_column(
                table_name,
                col_name,
                existing_type=sa.String(length=from_len),
                type_=sa.String(length=to_len),
                existing_nullable=nullable,
                nullable=nullable,
            )
        return
    with op.batch_alter_table(table_name) as batch_op:
        batch_op.alter_column(
            col_name,
            existing_type=sa.String(length=from_len),
            type_=sa.String(length=to_len),
            existing_nullable=nullable,
            nullable=nullable,
        )


def upgrade() -> None:
    """Widen model and provider columns idempotently for long router/harness IDs."""
    table_widths, offline, dialect_name = _inspect_columns()
    for table_name, col_name, old_len, new_len, nullable in _COLUMN_SPECS:
        if offline:
            _alter_column_width(
                table_name, col_name, old_len, new_len, nullable, offline=True, dialect_name=dialect_name
            )
            continue
        cols = table_widths.get(table_name)
        if cols is None or col_name not in cols:
            continue
        cur_len = cols[col_name]
        if cur_len is None or cur_len < new_len:
            _alter_column_width(
                table_name, col_name, cur_len or old_len, new_len, nullable, offline=False, dialect_name=dialect_name
            )


def downgrade() -> None:
    """Revert widened model/provider columns back to v0008 widths idempotently."""
    table_widths, offline, dialect_name = _inspect_columns()
    for table_name, col_name, old_len, new_len, nullable in reversed(_COLUMN_SPECS):
        if offline:
            _alter_column_width(
                table_name, col_name, new_len, old_len, nullable, offline=True, dialect_name=dialect_name
            )
            continue
        cols = table_widths.get(table_name)
        if cols is None or col_name not in cols:
            continue
        cur_len = cols[col_name]
        if cur_len is None or cur_len > old_len:
            _alter_column_width(
                table_name, col_name, cur_len or new_len, old_len, nullable, offline=False, dialect_name=dialect_name
            )
