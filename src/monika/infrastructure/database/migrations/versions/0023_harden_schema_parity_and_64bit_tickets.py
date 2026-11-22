"""harden_schema_parity_and_64bit_tickets

Revision ID: 0023_harden_schema_parity_and_64bit_tickets
Revises: 0022_add_strategy_attribution_and_slot_scope
Create Date: 2026-11-19 21:10:00.000000

Hardens schema parity across ORM and PostgreSQL/SQLite:
1. Widens 5 MT5 ticket columns to BigInteger (64-bit broker tickets) while
   safely rebuilding partial unique indexes (uq_orders_symbol_active,
   uq_position_symbol_open, uq_position_analysis_open) and adding PARTIALLY_FILLED.
2. Widens 4 overflow-prone *_num NUMERIC columns (risk_state.current_drawdown_num,
   paper_trade_records.pnl_pct_num, orders/positions.slippage_pips_num, price_ohlcv.volume_num).
3. Adds idempotency_in_flight.nonce (indexed) and risk_state.starting_equity.
4. Reconciles 5 nullable=True drifts on llm_benchmark_result.
5. Idempotently backfills *_num mirror columns for historical rows safely.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0023_harden_schema_parity_and_64bit_tickets"
down_revision: Union[str, Sequence[str], None] = "0022_add_strategy_attribution_and_slot_scope"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ORDER_ACTIVE_WHERE_UP = (
    "status IN ('pending_submit', 'intent_committed', 'submitted', 'accepted', 'partially_filled', "
    "'PENDING_SUBMIT', 'INTENT_COMMITTED', 'SUBMITTED', 'ACCEPTED', 'PARTIALLY_FILLED')"
)
_ORDER_ACTIVE_WHERE_DOWN = (
    "status IN ('pending_submit', 'intent_committed', 'submitted', 'accepted', "
    "'PENDING_SUBMIT', 'INTENT_COMMITTED', 'SUBMITTED', 'ACCEPTED')"
)


def _col_names(insp: sa.Inspector, table_name: str) -> set[str]:
    return {col["name"] for col in insp.get_columns(table_name)}


def _idx_names(insp: sa.Inspector, table_name: str) -> set[str]:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        rows = bind.execute(
            sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"),
            {"t": table_name},
        ).fetchall()
        return {row[0] for row in rows if isinstance(row[0], str)}
    return {name for idx in insp.get_indexes(table_name) if isinstance((name := idx.get("name")), str)}


def _create_orders_partial_index(where_sql: str) -> None:
    op.create_index(
        "uq_orders_symbol_active",
        "orders",
        ["symbol", sa.text("COALESCE(is_paper, true)"), sa.text("COALESCE(source_strategy_id, '')")],
        unique=True,
        postgresql_where=sa.text(where_sql),
        sqlite_where=sa.text(where_sql),
    )


def _create_positions_partial_indexes() -> None:
    op.create_index(
        "uq_position_analysis_open",
        "positions",
        ["analysis_id", "mt5_ticket"],
        unique=True,
        postgresql_where=sa.text("status = 'open' AND analysis_id IS NOT NULL"),
        sqlite_where=sa.text("status = 'open' AND analysis_id IS NOT NULL"),
    )
    op.create_index(
        "uq_position_symbol_open",
        "positions",
        ["symbol", "is_paper", sa.text("COALESCE(source_strategy_id, '')")],
        unique=True,
        postgresql_where=sa.text("status = 'open' AND pair_group_id IS NULL"),
        sqlite_where=sa.text("status = 'open' AND pair_group_id IS NULL"),
    )


def _safe_backfill_numeric_pair(
    bind: sa.Connection,
    table: str,
    float_col: str,
    num_col: str,
    precision: int,
    scale: int,
    dialect_name: str,
) -> None:
    max_abs = 10 ** (precision - scale)
    try:
        if dialect_name == "postgresql":
            stmt = sa.text(
                f"UPDATE {table} "
                f"SET {num_col} = ROUND(CAST({float_col} AS NUMERIC), {scale}) "
                f"WHERE {num_col} IS NULL AND {float_col} IS NOT NULL "
                f"AND {float_col} NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8) "
                f"AND ABS({float_col}) < :limit"
            )
        else:
            stmt = sa.text(
                f"UPDATE {table} "
                f"SET {num_col} = ROUND({float_col}, {scale}) "
                f"WHERE {num_col} IS NULL AND {float_col} IS NOT NULL "
                f"AND ABS({float_col}) < :limit"
            )
        bind.execute(stmt, {"limit": float(max_abs)})
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")


def upgrade() -> None:
    """Apply 64-bit ticket widening, NUMERIC anti-overflow expansion, safety cols, and drift fixes."""
    bind = op.get_bind()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    # 1. Pre-check duplicate active/partially_filled orders before rebuilding unique partial index
    if "orders" in existing_tables:
        dup_rows = bind.execute(
            sa.text(
                "SELECT symbol, COALESCE(is_paper, true) AS p_flag, COALESCE(source_strategy_id, '') AS strat, COUNT(*) AS cnt "
                "FROM orders "
                "WHERE LOWER(status) IN ('pending_submit', 'intent_committed', 'submitted', 'accepted', 'partially_filled') "
                "GROUP BY symbol, COALESCE(is_paper, true), COALESCE(source_strategy_id, '') "
                "HAVING COUNT(*) > 1"
            )
        ).fetchall()
        if dup_rows:
            sample = [(r[0], r[1], r[2], r[3]) for r in dup_rows[:5]]
            raise RuntimeError(
                f"Cannot rebuild uq_orders_symbol_active with PARTIALLY_FILLED: duplicate active slots found: {sample}"
            )

    # 2. Drop expression-based partial indexes BEFORE any batch_alter_table to avoid SQLite FK reflection SAWarnings
    recreate_orders_indexes = False
    recreate_positions_indexes = False
    if "orders" in existing_tables:
        order_idxs = _idx_names(insp, "orders")
        if "uq_orders_symbol_active" in order_idxs or dialect_name == "sqlite":
            op.drop_index("uq_orders_symbol_active", table_name="orders", if_exists=True)
        if "ix_orders_mt5_ticket" in order_idxs:
            op.drop_index("ix_orders_mt5_ticket", table_name="orders", if_exists=True)
        recreate_orders_indexes = True

    if "positions" in existing_tables:
        pos_idxs = _idx_names(insp, "positions")
        if "uq_position_symbol_open" in pos_idxs or dialect_name == "sqlite":
            op.drop_index("uq_position_symbol_open", table_name="positions", if_exists=True)
        if "uq_position_analysis_open" in pos_idxs or dialect_name == "sqlite":
            op.drop_index("uq_position_analysis_open", table_name="positions", if_exists=True)
        recreate_positions_indexes = True

    # 2b. orders: alter mt5_ticket (BigInteger) & slippage_pips_num (12,4)
    if "orders" in existing_tables:
        with op.batch_alter_table("orders") as batch_op:
            batch_op.alter_column(
                "mt5_ticket",
                existing_type=sa.Integer(),
                type_=sa.BigInteger(),
                existing_nullable=True,
            )
            batch_op.alter_column(
                "slippage_pips_num",
                existing_type=sa.Numeric(10, 4),
                type_=sa.Numeric(12, 4),
                existing_nullable=True,
            )

    # 3. positions: alter mt5_ticket (BigInteger) & slippage_pips_num (12,4)
    if "positions" in existing_tables:
        with op.batch_alter_table("positions") as batch_op:
            batch_op.alter_column(
                "mt5_ticket",
                existing_type=sa.Integer(),
                type_=sa.BigInteger(),
                existing_nullable=True,
            )
            batch_op.alter_column(
                "slippage_pips_num",
                existing_type=sa.Numeric(10, 4),
                type_=sa.Numeric(12, 4),
                existing_nullable=True,
            )

    # 4. Remaining 3 MT5 ticket columns -> BigInteger
    if "mt5_signals" in existing_tables:
        with op.batch_alter_table("mt5_signals") as batch_op:
            batch_op.alter_column(
                "mt5_ticket",
                existing_type=sa.Integer(),
                type_=sa.BigInteger(),
                existing_nullable=True,
            )

    if "trade_plan_legs" in existing_tables:
        with op.batch_alter_table("trade_plan_legs") as batch_op:
            batch_op.alter_column(
                "ticket_id",
                existing_type=sa.Integer(),
                type_=sa.BigInteger(),
                existing_nullable=True,
            )

    if "user_journal_entries" in existing_tables:
        with op.batch_alter_table("user_journal_entries") as batch_op:
            batch_op.alter_column(
                "ticket_ref",
                existing_type=sa.Integer(),
                type_=sa.BigInteger(),
                existing_nullable=True,
            )

    # 5. Widen remaining *_num columns & add safety columns
    if "risk_state" in existing_tables:
        rs_cols = _col_names(insp, "risk_state")
        with op.batch_alter_table("risk_state") as batch_op:
            batch_op.alter_column(
                "current_drawdown_num",
                existing_type=sa.Numeric(8, 4),
                type_=sa.Numeric(18, 4),
                existing_nullable=True,
            )
            if "starting_equity" not in rs_cols:
                batch_op.add_column(sa.Column("starting_equity", sa.Float(), nullable=True))

    if "paper_trade_records" in existing_tables:
        with op.batch_alter_table("paper_trade_records") as batch_op:
            batch_op.alter_column(
                "pnl_pct_num",
                existing_type=sa.Numeric(8, 4),
                type_=sa.Numeric(12, 4),
                existing_nullable=True,
            )

    if "price_ohlcv" in existing_tables:
        with op.batch_alter_table("price_ohlcv") as batch_op:
            batch_op.alter_column(
                "volume_num",
                existing_type=sa.Numeric(18, 4),
                type_=sa.Numeric(22, 4),
                existing_nullable=True,
            )

    if "idempotency_in_flight" in existing_tables:
        idem_cols = _col_names(insp, "idempotency_in_flight")
        if "nonce" not in idem_cols:
            op.add_column("idempotency_in_flight", sa.Column("nonce", sa.String(length=32), nullable=True))
        idem_idxs = _idx_names(insp, "idempotency_in_flight")
        if "ix_idempotency_in_flight_nonce" not in idem_idxs:
            op.create_index("ix_idempotency_in_flight_nonce", "idempotency_in_flight", ["nonce"], unique=False)

    # 6. Reconcile exact 5 nullability drifts on llm_benchmark_result
    if "llm_benchmark_result" in existing_tables:
        with op.batch_alter_table("llm_benchmark_result") as batch_op:
            batch_op.alter_column("input_tokens", existing_type=sa.Integer(), nullable=True)
            batch_op.alter_column("output_tokens", existing_type=sa.Integer(), nullable=True)
            batch_op.alter_column("cost_usd", existing_type=sa.Float(), nullable=True)
            batch_op.alter_column("latency_s", existing_type=sa.Float(), nullable=True)
            batch_op.alter_column("schema_valid", existing_type=sa.Boolean(), nullable=True)

    # 6b. Recreate expression-based partial indexes AFTER all batch_alter_table operations
    if recreate_orders_indexes:
        op.create_index("ix_orders_mt5_ticket", "orders", ["mt5_ticket"], unique=False)
        _create_orders_partial_index(_ORDER_ACTIVE_WHERE_UP)
    if recreate_positions_indexes:
        _create_positions_partial_indexes()

    # 7. Idempotent backfill for *_num mirrors on historical rows
    backfill_specs = [
        ("trades", "entry_price", "entry_price_num", 18, 8),
        ("trades", "take_profit", "take_profit_num", 18, 8),
        ("trades", "stop_loss", "stop_loss_num", 18, 8),
        ("trades", "volume", "volume_num", 12, 4),
        ("trades", "pnl", "pnl_num", 18, 4),
        ("price_ohlcv", "open", "open_num", 18, 8),
        ("price_ohlcv", "high", "high_num", 18, 8),
        ("price_ohlcv", "low", "low_num", 18, 8),
        ("price_ohlcv", "close", "close_num", 18, 8),
        ("price_ohlcv", "volume", "volume_num", 22, 4),
        ("asset_analysis", "confidence", "confidence_num", 8, 4),
        ("asset_analysis", "stop_loss", "stop_loss_num", 18, 8),
        ("asset_analysis", "take_profit", "take_profit_num", 18, 8),
        ("asset_analysis", "invalidation_price", "invalidation_price_num", 18, 8),
        ("asset_analysis", "risk_multiplier", "risk_multiplier_num", 8, 4),
        ("orders", "requested_price", "requested_price_num", 18, 8),
        ("orders", "executed_price", "executed_price_num", 18, 8),
        ("orders", "slippage_pips", "slippage_pips_num", 12, 4),
        ("orders", "requested_volume", "requested_volume_num", 12, 4),
        ("orders", "filled_volume", "filled_volume_num", 12, 4),
        ("positions", "volume", "volume_num", 12, 4),
        ("positions", "initial_volume", "initial_volume_num", 12, 4),
        ("positions", "entry_price", "entry_price_num", 18, 8),
        ("positions", "sl", "sl_num", 18, 8),
        ("positions", "tp", "tp_num", 18, 8),
        ("positions", "pnl", "pnl_num", 18, 4),
        ("positions", "slippage_pips", "slippage_pips_num", 12, 4),
        ("paper_trade_records", "entry_price", "entry_price_num", 18, 8),
        ("paper_trade_records", "stop_loss", "stop_loss_num", 18, 8),
        ("paper_trade_records", "take_profit", "take_profit_num", 18, 8),
        ("paper_trade_records", "exit_price", "exit_price_num", 18, 8),
        ("paper_trade_records", "risk_pct", "risk_pct_num", 8, 4),
        ("paper_trade_records", "pnl_pct", "pnl_pct_num", 12, 4),
        ("paper_trade_records", "requested_lot", "requested_lot_num", 12, 4),
        ("equity_drawdown_snapshots", "balance", "balance_num", 18, 4),
        ("equity_drawdown_snapshots", "equity", "equity_num", 18, 4),
        ("equity_drawdown_snapshots", "floating_pnl", "floating_pnl_num", 18, 4),
        ("equity_drawdown_snapshots", "drawdown_usd", "drawdown_usd_num", 18, 4),
        ("equity_drawdown_snapshots", "drawdown_pct", "drawdown_pct_num", 8, 4),
        ("equity_drawdown_snapshots", "peak_equity", "peak_equity_num", 18, 4),
        ("risk_state", "daily_pnl", "daily_pnl_num", 18, 4),
        ("risk_state", "current_drawdown", "current_drawdown_num", 18, 4),
    ]
    for tbl, f_col, n_col, prec, scale in backfill_specs:
        if tbl in existing_tables:
            _safe_backfill_numeric_pair(bind, tbl, f_col, n_col, prec, scale, dialect_name)


def downgrade() -> None:
    """Revert 0023 schema hardening safely (with 32-bit ticket overflow guard)."""
    bind = op.get_bind()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    # Pre-check 32-bit ticket range before narrowing BigInteger -> Integer
    ticket_checks = [
        ("orders", "mt5_ticket"),
        ("positions", "mt5_ticket"),
        ("mt5_signals", "mt5_ticket"),
        ("trade_plan_legs", "ticket_id"),
        ("user_journal_entries", "ticket_ref"),
    ]
    for tbl, col in ticket_checks:
        if tbl in existing_tables:
            max_val = bind.execute(sa.text(f"SELECT MAX(ABS({col})) FROM {tbl} WHERE {col} IS NOT NULL")).scalar()
            if max_val is not None and int(max_val) > 2147483647:
                raise RuntimeError(
                    f"Cannot downgrade {tbl}.{col} from BigInteger to Integer: value {max_val} exceeds 32-bit limit"
                )

    # Drop expression-based partial indexes BEFORE any batch_alter_table to avoid SQLite FK reflection SAWarnings
    recreate_positions_indexes = False
    recreate_orders_indexes = False
    if "positions" in existing_tables:
        pos_idxs = _idx_names(insp, "positions")
        if "uq_position_symbol_open" in pos_idxs or dialect_name == "sqlite":
            op.drop_index("uq_position_symbol_open", table_name="positions", if_exists=True)
        if "uq_position_analysis_open" in pos_idxs or dialect_name == "sqlite":
            op.drop_index("uq_position_analysis_open", table_name="positions", if_exists=True)
        recreate_positions_indexes = True
    if "orders" in existing_tables:
        order_idxs = _idx_names(insp, "orders")
        if "uq_orders_symbol_active" in order_idxs or dialect_name == "sqlite":
            op.drop_index("uq_orders_symbol_active", table_name="orders", if_exists=True)
        if "ix_orders_mt5_ticket" in order_idxs:
            op.drop_index("ix_orders_mt5_ticket", table_name="orders", if_exists=True)
        recreate_orders_indexes = True

    if "llm_benchmark_result" in existing_tables:
        op.execute(
            sa.text(
                "UPDATE llm_benchmark_result "
                "SET input_tokens = COALESCE(input_tokens, 0), "
                "output_tokens = COALESCE(output_tokens, 0), "
                "cost_usd = COALESCE(cost_usd, 0.0), "
                "latency_s = COALESCE(latency_s, 0.0), "
                "schema_valid = COALESCE(schema_valid, false)"
            )
        )
        with op.batch_alter_table("llm_benchmark_result") as batch_op:
            batch_op.alter_column("input_tokens", existing_type=sa.Integer(), nullable=False)
            batch_op.alter_column("output_tokens", existing_type=sa.Integer(), nullable=False)
            batch_op.alter_column("cost_usd", existing_type=sa.Float(), nullable=False)
            batch_op.alter_column("latency_s", existing_type=sa.Float(), nullable=False)
            batch_op.alter_column("schema_valid", existing_type=sa.Boolean(), nullable=False)

    if "idempotency_in_flight" in existing_tables:
        idem_idxs = _idx_names(insp, "idempotency_in_flight")
        if "ix_idempotency_in_flight_nonce" in idem_idxs:
            op.drop_index("ix_idempotency_in_flight_nonce", table_name="idempotency_in_flight", if_exists=True)
        idem_cols = _col_names(insp, "idempotency_in_flight")
        if "nonce" in idem_cols:
            with op.batch_alter_table("idempotency_in_flight") as batch_op:
                batch_op.drop_column("nonce")

    if "price_ohlcv" in existing_tables:
        op.execute(
            sa.text("UPDATE price_ohlcv SET volume_num = NULL WHERE volume_num IS NOT NULL AND ABS(volume_num) >= 1e14")
        )
        with op.batch_alter_table("price_ohlcv") as batch_op:
            batch_op.alter_column(
                "volume_num",
                existing_type=sa.Numeric(22, 4),
                type_=sa.Numeric(18, 4),
                existing_nullable=True,
            )

    if "paper_trade_records" in existing_tables:
        op.execute(
            sa.text(
                "UPDATE paper_trade_records SET pnl_pct_num = NULL "
                "WHERE pnl_pct_num IS NOT NULL AND ABS(pnl_pct_num) >= 10000"
            )
        )
        with op.batch_alter_table("paper_trade_records") as batch_op:
            batch_op.alter_column(
                "pnl_pct_num",
                existing_type=sa.Numeric(12, 4),
                type_=sa.Numeric(8, 4),
                existing_nullable=True,
            )

    if "risk_state" in existing_tables:
        rs_cols = _col_names(insp, "risk_state")
        op.execute(
            sa.text(
                "UPDATE risk_state SET current_drawdown_num = NULL "
                "WHERE current_drawdown_num IS NOT NULL AND ABS(current_drawdown_num) >= 10000"
            )
        )
        with op.batch_alter_table("risk_state") as batch_op:
            if "starting_equity" in rs_cols:
                batch_op.drop_column("starting_equity")
            batch_op.alter_column(
                "current_drawdown_num",
                existing_type=sa.Numeric(18, 4),
                type_=sa.Numeric(8, 4),
                existing_nullable=True,
            )

    if "user_journal_entries" in existing_tables:
        with op.batch_alter_table("user_journal_entries") as batch_op:
            batch_op.alter_column(
                "ticket_ref",
                existing_type=sa.BigInteger(),
                type_=sa.Integer(),
                existing_nullable=True,
            )

    if "trade_plan_legs" in existing_tables:
        with op.batch_alter_table("trade_plan_legs") as batch_op:
            batch_op.alter_column(
                "ticket_id",
                existing_type=sa.BigInteger(),
                type_=sa.Integer(),
                existing_nullable=True,
            )

    if "mt5_signals" in existing_tables:
        with op.batch_alter_table("mt5_signals") as batch_op:
            batch_op.alter_column(
                "mt5_ticket",
                existing_type=sa.BigInteger(),
                type_=sa.Integer(),
                existing_nullable=True,
            )

    if "positions" in existing_tables:
        op.execute(
            sa.text(
                "UPDATE positions SET slippage_pips_num = NULL "
                "WHERE slippage_pips_num IS NOT NULL AND ABS(slippage_pips_num) >= 1000000"
            )
        )
        with op.batch_alter_table("positions") as batch_op:
            batch_op.alter_column(
                "slippage_pips_num",
                existing_type=sa.Numeric(12, 4),
                type_=sa.Numeric(10, 4),
                existing_nullable=True,
            )
            batch_op.alter_column(
                "mt5_ticket",
                existing_type=sa.BigInteger(),
                type_=sa.Integer(),
                existing_nullable=True,
            )

    if "orders" in existing_tables:
        op.execute(
            sa.text(
                "UPDATE orders SET slippage_pips_num = NULL "
                "WHERE slippage_pips_num IS NOT NULL AND ABS(slippage_pips_num) >= 1000000"
            )
        )
        with op.batch_alter_table("orders") as batch_op:
            batch_op.alter_column(
                "slippage_pips_num",
                existing_type=sa.Numeric(12, 4),
                type_=sa.Numeric(10, 4),
                existing_nullable=True,
            )
            batch_op.alter_column(
                "mt5_ticket",
                existing_type=sa.BigInteger(),
                type_=sa.Integer(),
                existing_nullable=True,
            )

    if recreate_positions_indexes:
        _create_positions_partial_indexes()
    if recreate_orders_indexes:
        op.create_index("ix_orders_mt5_ticket", "orders", ["mt5_ticket"], unique=False)
        _create_orders_partial_index(_ORDER_ACTIVE_WHERE_DOWN)
