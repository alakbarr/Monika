"""Add discovery_trials_ledger and strategy_catalog tables for persistent Quant+AI catalog.

Revision ID: 0014_strategy_catalog_and_trials_ledger
Revises: 0013_trade_close_outbox
Create Date: 2026-12-24 00:55:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0014_strategy_catalog_and_trials_ledger"
down_revision: Union[str, None] = "0013_trade_close_outbox"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LEDGER_TABLE = "discovery_trials_ledger"
_CATALOG_TABLE = "strategy_catalog"

_CATALOG_INDEXES: tuple[tuple[str, list[str], bool], ...] = (
    ("idx_strategy_catalog_state_family", ["state", "family"], False),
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
    indexes = _list_indexes_raw(bind, _CATALOG_TABLE) if _CATALOG_TABLE in tables else set()
    return tables, indexes, False


def upgrade() -> None:
    """Create discovery_trials_ledger and strategy_catalog tables idempotently."""
    tables, indexes, offline = _inspect_state()

    if offline or _LEDGER_TABLE not in tables:
        op.create_table(
            _LEDGER_TABLE,
            sa.Column("family", sa.String(64), primary_key=True),
            sa.Column("cumulative_trials", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("sr_mean", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("sr_m2", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    if offline or _CATALOG_TABLE not in tables:
        op.create_table(
            _CATALOG_TABLE,
            sa.Column("strategy_id", sa.String(64), primary_key=True),
            sa.Column("family", sa.String(64), nullable=False),
            sa.Column("state", sa.String(32), nullable=False, server_default="DRAFT"),
            sa.Column("dsr", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("pf_2x", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("crisis_hedge", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("payoff_profile", sa.String(32), nullable=False, server_default="HIGH_SKEW_TREND"),
            sa.Column("blueprint_json", sa.Text(), nullable=True),
            sa.Column("return_vector_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("regime_cells_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("global_weight", sa.Float(), nullable=False, server_default="1.0"),
            sa.Column("sprt_cusum", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("sprt_trades", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    for idx_name, cols, is_unique in _CATALOG_INDEXES:
        if offline or idx_name not in indexes:
            op.create_index(idx_name, _CATALOG_TABLE, cols, unique=is_unique)


def downgrade() -> None:
    """Drop strategy_catalog indexes/table and discovery_trials_ledger idempotently."""
    tables, indexes, offline = _inspect_state()

    for idx_name, _cols, _is_unique in reversed(_CATALOG_INDEXES):
        if offline or idx_name in indexes:
            op.drop_index(idx_name, table_name=_CATALOG_TABLE)
    if offline or _CATALOG_TABLE in tables:
        op.drop_table(_CATALOG_TABLE)
    if offline or _LEDGER_TABLE in tables:
        op.drop_table(_LEDGER_TABLE)
