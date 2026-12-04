"""Add chart_drawings table and pending order protection fields to orders.

Revision ID: 0006_chart_drawings_and_pending_orders
Revises: 0005_news_full_content_and_twitter_meta
Create Date: 2026-12-04 06:40:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_chart_drawings_and_pending_orders"
down_revision: Union[str, None] = "0005_news_full_content_and_twitter_meta"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ORDER_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    ("stop_loss", sa.Float()),
    ("take_profit", sa.Float()),
    ("expiration_utc", sa.DateTime(timezone=True)),
)

_ACTIVE_STATUSES_PREDICATE = (
    "status IN ('pending_submit', 'intent_committed', 'submitted', 'accepted', 'partially_filled', "
    "'PENDING_SUBMIT', 'INTENT_COMMITTED', 'SUBMITTED', 'ACCEPTED', 'PARTIALLY_FILLED')"
)
_MANUAL_EXEMPT_PREDICATE = f"{_ACTIVE_STATUSES_PREDICATE} AND (decision_source IS NULL OR decision_source <> 'manual')"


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


def _inspect_state() -> tuple[Any, set[str], set[str], set[str], set[str], bool]:
    ctx = op.get_context()
    if ctx.as_sql:
        return None, set(), set(), set(), set(), True
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    order_cols = (
        {str(c.get("name")) for c in insp.get_columns("orders") if c.get("name")} if "orders" in tables else set()
    )
    order_indexes = _list_indexes_raw(bind, "orders") if "orders" in tables else set()
    drawing_indexes = _list_indexes_raw(bind, "chart_drawings") if "chart_drawings" in tables else set()
    return bind, tables, order_cols, order_indexes, drawing_indexes, False


def _index_sql(bind: Any, index_name: str) -> str:
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect_name == "sqlite":
        row = bind.execute(
            sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :name"),
            {"name": index_name},
        ).fetchone()
    else:
        row = bind.execute(
            sa.text("SELECT indexdef FROM pg_indexes WHERE indexname = :name"),
            {"name": index_name},
        ).fetchone()
    return str(row[0] or "") if row else ""


def _recreate_orders_unique_index(predicate_sql: str, *, include_strategy_cols: bool = True) -> None:
    cols: list[Any] = (
        ["symbol", sa.text("COALESCE(is_paper, true)"), sa.text("COALESCE(source_strategy_id, '')")]
        if include_strategy_cols
        else ["symbol"]
    )
    op.create_index(
        "uq_orders_symbol_active",
        "orders",
        cols,
        unique=True,
        postgresql_where=sa.text(predicate_sql),
        sqlite_where=sa.text(predicate_sql),
    )


def upgrade() -> None:
    bind, tables, order_cols, order_indexes, drawing_indexes, offline = _inspect_state()

    if offline or "chart_drawings" not in tables:
        op.create_table(
            "chart_drawings",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("symbol", sa.String(20), nullable=False),
            sa.Column("timeframe", sa.String(10), nullable=False),
            sa.Column("drawing_type", sa.String(30), nullable=False),
            sa.Column("points_json", sa.Text(), nullable=False),
            sa.Column("style_json", sa.Text(), nullable=True),
            sa.Column("label", sa.String(120), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    if offline or "ix_chart_drawings_symbol" not in drawing_indexes:
        op.create_index("ix_chart_drawings_symbol", "chart_drawings", ["symbol"], unique=False)
    if offline or "idx_chart_drawings_sym_tf" not in drawing_indexes:
        op.create_index("idx_chart_drawings_sym_tf", "chart_drawings", ["symbol", "timeframe"], unique=False)

    if offline or "orders" in tables:
        for col_name, col_type in _ORDER_COLUMNS:
            if offline or col_name not in order_cols:
                op.add_column("orders", sa.Column(col_name, col_type, nullable=True))

        if offline:
            op.drop_index("uq_orders_symbol_active", table_name="orders")
            _recreate_orders_unique_index(_MANUAL_EXEMPT_PREDICATE)
        else:
            needs_recreate = "uq_orders_symbol_active" not in order_indexes or "decision_source" not in _index_sql(
                bind, "uq_orders_symbol_active"
            )
            if needs_recreate:
                if "uq_orders_symbol_active" in order_indexes:
                    op.drop_index("uq_orders_symbol_active", table_name="orders")
                _recreate_orders_unique_index(_MANUAL_EXEMPT_PREDICATE)


def downgrade() -> None:
    bind, tables, order_cols, order_indexes, drawing_indexes, offline = _inspect_state()

    if offline or "orders" in tables:
        has_manual_pred = (
            not offline
            and "uq_orders_symbol_active" in order_indexes
            and "decision_source" in _index_sql(bind, "uq_orders_symbol_active")
        )
        if offline or has_manual_pred:
            op.drop_index("uq_orders_symbol_active", table_name="orders")

        for col_name, _col_type in reversed(_ORDER_COLUMNS):
            if offline or col_name in order_cols:
                op.drop_column("orders", col_name)

        if offline or has_manual_pred:
            _recreate_orders_unique_index(_ACTIVE_STATUSES_PREDICATE, include_strategy_cols=False)

    if offline or "idx_chart_drawings_sym_tf" in drawing_indexes:
        op.drop_index("idx_chart_drawings_sym_tf", table_name="chart_drawings")
    if offline or "ix_chart_drawings_symbol" in drawing_indexes:
        op.drop_index("ix_chart_drawings_symbol", table_name="chart_drawings")
    if offline or "chart_drawings" in tables:
        op.drop_table("chart_drawings")
