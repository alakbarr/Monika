"""Add durable trade_close_outbox table for 7-path closed-loop post-trade learning.

Revision ID: 0013_trade_close_outbox
Revises: 0012_autonomous_orchestration_control_plane
Create Date: 2026-12-23 05:05:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0013_trade_close_outbox"
down_revision: Union[str, None] = "0012_autonomous_orchestration_control_plane"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE_NAME = "trade_close_outbox"

_TABLE_INDEXES: tuple[tuple[str, list[str], bool], ...] = (
    ("idx_trade_close_outbox_status_lease", ["status", "lease_until", "created_at"], False),
    ("idx_trade_close_outbox_prune", ["status", "updated_at"], False),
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
    """Create trade_close_outbox table and indexes idempotently."""
    tables, indexes, offline = _inspect_state()

    if offline or _TABLE_NAME not in tables:
        op.create_table(
            _TABLE_NAME,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("idempotency_key", sa.String(128), nullable=False),
            sa.Column("event_type", sa.String(32), nullable=False),
            sa.Column("is_paper", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("symbol", sa.String(32), nullable=False),
            sa.Column("position_id", sa.Integer(), nullable=True),
            sa.Column("paper_trade_id", sa.Integer(), nullable=True),
            sa.Column("broker_ticket", sa.Integer(), nullable=True),
            sa.Column("payload_json", sa.Text(), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("idempotency_key", name="uq_trade_close_outbox_idempotency_key"),
        )

    for idx_name, cols, is_unique in _TABLE_INDEXES:
        if offline or idx_name not in indexes:
            op.create_index(idx_name, _TABLE_NAME, cols, unique=is_unique)


def downgrade() -> None:
    """Drop trade_close_outbox indexes and table idempotently."""
    tables, indexes, offline = _inspect_state()

    for idx_name, _cols, _is_unique in reversed(_TABLE_INDEXES):
        if offline or idx_name in indexes:
            op.drop_index(idx_name, table_name=_TABLE_NAME)
    if offline or _TABLE_NAME in tables:
        op.drop_table(_TABLE_NAME)
