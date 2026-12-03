"""Add exit_price, exit_reason, and accounting_status columns to positions.

Revision ID: 0003_position_exit_columns
Revises: 0002_scraper_perf_indexes
Create Date: 2026-12-03 09:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_position_exit_columns"
down_revision: Union[str, None] = "0002_scraper_perf_indexes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_POSITION_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    ("exit_price", sa.Float()),
    ("exit_reason", sa.String(length=50)),
    ("accounting_status", sa.String(length=30)),
)


def _inspect_position_columns() -> tuple[bool, set[str], bool]:
    ctx = op.get_context()
    if ctx.as_sql:
        return True, set(), True
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    if "positions" not in tables:
        return False, set(), False
    cols = {str(c.get("name")) for c in insp.get_columns("positions") if c.get("name")}
    return True, cols, False


def upgrade() -> None:
    has_table, existing_cols, offline = _inspect_position_columns()
    if not has_table and not offline:
        return
    for col_name, col_type in _POSITION_COLUMNS:
        if offline or col_name not in existing_cols:
            op.add_column("positions", sa.Column(col_name, col_type, nullable=True))


def downgrade() -> None:
    has_table, existing_cols, offline = _inspect_position_columns()
    if not has_table and not offline:
        return
    for col_name, _col_type in reversed(_POSITION_COLUMNS):
        if offline or col_name in existing_cols:
            with op.batch_alter_table("positions") as batch_op:
                batch_op.drop_column(col_name)
