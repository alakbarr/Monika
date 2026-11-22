"""add strategy attribution columns and scoped active indexes

Revision ID: 0022_add_strategy_attribution_and_slot_scope
Revises: 0021_add_harness_experience_records
Create Date: 2026-11-16 20:02:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0022_add_strategy_attribution_and_slot_scope"
down_revision: Union[str, Sequence[str], None] = "0021_add_harness_experience_records"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _col_names(insp: sa.Inspector, table_name: str) -> set[str]:
    return {col["name"] for col in insp.get_columns(table_name)}


def _idx_names(insp: sa.Inspector, table_name: str) -> set[str]:
    bind = op.get_bind()
    if getattr(getattr(bind, "dialect", None), "name", "") == "sqlite":
        rows = bind.execute(
            sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"),
            {"t": table_name},
        ).fetchall()
        return {row[0] for row in rows if isinstance(row[0], str)}
    return {name for idx in insp.get_indexes(table_name) if isinstance((name := idx.get("name")), str)}


def upgrade() -> None:
    """Add multi-strategy attribution columns and rebuild scoped active unique indexes."""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    # 1. orders
    if "orders" in existing_tables:
        cols = _col_names(insp, "orders")
        if "is_paper" not in cols:
            op.add_column("orders", sa.Column("is_paper", sa.Boolean(), nullable=True))
        if "source_strategy_id" not in cols:
            op.add_column("orders", sa.Column("source_strategy_id", sa.String(length=100), nullable=True))
        if "decision_source" not in cols:
            op.add_column("orders", sa.Column("decision_source", sa.String(length=50), nullable=True))

        idxs = _idx_names(insp, "orders")
        if "uq_orders_symbol_active" in idxs or getattr(bind.dialect, "name", "") == "sqlite":
            op.drop_index("uq_orders_symbol_active", table_name="orders", if_exists=True)
        op.create_index(
            "uq_orders_symbol_active",
            "orders",
            ["symbol", sa.text("COALESCE(is_paper, true)"), sa.text("COALESCE(source_strategy_id, '')")],
            unique=True,
            postgresql_where=sa.text(
                "status IN ('pending_submit', 'intent_committed', 'submitted', 'accepted', "
                "'PENDING_SUBMIT', 'INTENT_COMMITTED', 'SUBMITTED', 'ACCEPTED')"
            ),
            sqlite_where=sa.text(
                "status IN ('pending_submit', 'intent_committed', 'submitted', 'accepted', "
                "'PENDING_SUBMIT', 'INTENT_COMMITTED', 'SUBMITTED', 'ACCEPTED')"
            ),
        )

    # 2. positions (reuses existing trailing_override_json column)
    if "positions" in existing_tables:
        cols = _col_names(insp, "positions")
        if "source_strategy_id" not in cols:
            op.add_column("positions", sa.Column("source_strategy_id", sa.String(length=100), nullable=True))
        if "decision_source" not in cols:
            op.add_column("positions", sa.Column("decision_source", sa.String(length=50), nullable=True))

        idxs = _idx_names(insp, "positions")
        if "uq_position_symbol_open" in idxs or getattr(bind.dialect, "name", "") == "sqlite":
            op.drop_index("uq_position_symbol_open", table_name="positions", if_exists=True)
        op.create_index(
            "uq_position_symbol_open",
            "positions",
            ["symbol", "is_paper", sa.text("COALESCE(source_strategy_id, '')")],
            unique=True,
            postgresql_where=sa.text("status = 'open' AND pair_group_id IS NULL"),
            sqlite_where=sa.text("status = 'open' AND pair_group_id IS NULL"),
        )

    # 3. paper_trade_records (reuses existing decision_source column)
    if "paper_trade_records" in existing_tables:
        cols = _col_names(insp, "paper_trade_records")
        if "source_strategy_id" not in cols:
            op.add_column("paper_trade_records", sa.Column("source_strategy_id", sa.String(length=100), nullable=True))
        if "trailing_override_json" not in cols:
            op.add_column("paper_trade_records", sa.Column("trailing_override_json", sa.Text(), nullable=True))

    # 4. trade_outcomes (reuses existing decision_source column)
    if "trade_outcomes" in existing_tables:
        cols = _col_names(insp, "trade_outcomes")
        if "source_strategy_id" not in cols:
            op.add_column("trade_outcomes", sa.Column("source_strategy_id", sa.String(length=100), nullable=True))

    # 5. backtest_trade
    if "backtest_trade" in existing_tables:
        cols = _col_names(insp, "backtest_trade")
        if "source_strategy_id" not in cols:
            op.add_column("backtest_trade", sa.Column("source_strategy_id", sa.String(length=100), nullable=True))
        if "decision_source" not in cols:
            op.add_column("backtest_trade", sa.Column("decision_source", sa.String(length=50), nullable=True))


def downgrade() -> None:
    """Revert scoped unique indexes and drop strategy attribution columns."""
    bind = op.get_bind()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    # Drop expression-based partial indexes BEFORE any batch_alter_table to prevent SQLite FK reflection SAWarnings
    if "positions" in existing_tables:
        pos_idxs = _idx_names(insp, "positions")
        if "uq_position_symbol_open" in pos_idxs or dialect_name == "sqlite":
            op.drop_index("uq_position_symbol_open", table_name="positions", if_exists=True)
    if "orders" in existing_tables:
        order_idxs = _idx_names(insp, "orders")
        if "uq_orders_symbol_active" in order_idxs or dialect_name == "sqlite":
            op.drop_index("uq_orders_symbol_active", table_name="orders", if_exists=True)

    if "backtest_trade" in existing_tables:
        cols = _col_names(insp, "backtest_trade")
        with op.batch_alter_table("backtest_trade") as batch_op:
            if "decision_source" in cols:
                batch_op.drop_column("decision_source")
            if "source_strategy_id" in cols:
                batch_op.drop_column("source_strategy_id")

    if "trade_outcomes" in existing_tables:
        cols = _col_names(insp, "trade_outcomes")
        if "source_strategy_id" in cols:
            with op.batch_alter_table("trade_outcomes") as batch_op:
                batch_op.drop_column("source_strategy_id")

    if "paper_trade_records" in existing_tables:
        cols = _col_names(insp, "paper_trade_records")
        with op.batch_alter_table("paper_trade_records") as batch_op:
            if "trailing_override_json" in cols:
                batch_op.drop_column("trailing_override_json")
            if "source_strategy_id" in cols:
                batch_op.drop_column("source_strategy_id")

    if "positions" in existing_tables:
        cols = _col_names(insp, "positions")
        with op.batch_alter_table("positions") as batch_op:
            if "decision_source" in cols:
                batch_op.drop_column("decision_source")
            if "source_strategy_id" in cols:
                batch_op.drop_column("source_strategy_id")
        op.create_index(
            "uq_position_symbol_open",
            "positions",
            ["symbol", "is_paper"],
            unique=True,
            postgresql_where=sa.text("status = 'open' AND pair_group_id IS NULL"),
            sqlite_where=sa.text("status = 'open' AND pair_group_id IS NULL"),
        )

    if "orders" in existing_tables:
        cols = _col_names(insp, "orders")
        with op.batch_alter_table("orders") as batch_op:
            if "decision_source" in cols:
                batch_op.drop_column("decision_source")
            if "source_strategy_id" in cols:
                batch_op.drop_column("source_strategy_id")
            if "is_paper" in cols:
                batch_op.drop_column("is_paper")
        op.create_index(
            "uq_orders_symbol_active",
            "orders",
            ["symbol"],
            unique=True,
            postgresql_where=sa.text("status IN ('pending_submit', 'intent_committed', 'submitted', 'accepted')"),
            sqlite_where=sa.text("status IN ('pending_submit', 'intent_committed', 'submitted', 'accepted')"),
        )
