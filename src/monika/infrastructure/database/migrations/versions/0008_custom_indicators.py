"""Add custom_indicators table for Quantitative Fortress & Chart Studio persistence.

Revision ID: 0008_custom_indicators
Revises: 0007_custom_strategies
Create Date: 2026-12-06 09:40:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0008_custom_indicators"
down_revision: Union[str, None] = "0007_custom_strategies"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE_NAME = "custom_indicators"
_INDEXES: tuple[tuple[str, list[str], bool], ...] = (
    ("idx_custom_indicators_slug", ["slug"], True),
    ("idx_custom_indicators_active_mode", ["is_active", "render_mode"], False),
    ("idx_custom_indicators_updated", ["updated_at"], False),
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
    """Create custom_indicators table and indexes idempotently."""
    tables, indexes, offline = _inspect_state()

    if offline or _TABLE_NAME not in tables:
        op.create_table(
            _TABLE_NAME,
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("slug", sa.String(80), nullable=False),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("render_mode", sa.String(24), nullable=False),
            sa.Column("default_params_json", sa.Text(), nullable=True),
            sa.Column("python_code", sa.Text(), nullable=False),
            sa.Column("mql5_code", sa.Text(), nullable=True),
            sa.Column("validation_status", sa.String(24), nullable=False),
            sa.Column("validation_report_json", sa.Text(), nullable=True),
            sa.Column("wilson_lcb", sa.Float(), nullable=True),
            sa.Column("brier_score", sa.Float(), nullable=True),
            sa.Column("ece", sa.Float(), nullable=True),
            sa.Column("honest_feasibility_stop", sa.Boolean(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("created_by", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    for idx_name, cols, is_unique in _INDEXES:
        if offline or idx_name not in indexes:
            op.create_index(idx_name, _TABLE_NAME, cols, unique=is_unique)


def downgrade() -> None:
    """Drop custom_indicators indexes and table idempotently."""
    tables, indexes, offline = _inspect_state()

    for idx_name, _cols, _u in reversed(_INDEXES):
        if offline or idx_name in indexes:
            op.drop_index(idx_name, table_name=_TABLE_NAME)

    if offline or _TABLE_NAME in tables:
        op.drop_table(_TABLE_NAME)
