"""Roundtrip test for squashed 0001_initial_schema paper_trade_records & initial risk columns."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

pytestmark = pytest.mark.integration

MIGRATION_PATH = (
    next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    / "src"
    / "monika"
    / "infrastructure"
    / "database"
    / "migrations"
    / "versions"
    / "0001_initial_schema.py"
)


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_initial_paper_trade_roundtrip", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _populate_paper_trade(connection: sa.Connection) -> None:
    connection.execute(
        sa.text(
            "INSERT INTO asset_analysis "
            "(id, symbol, generated_at, decision, confidence, stop_loss) "
            "VALUES (1, 'EURUSD', '2026-10-16 10:00:00', 'buy', 0.8, 98.0)"
        )
    )
    connection.execute(
        sa.text(
            "INSERT INTO paper_trade_records "
            "(id, analysis_id, symbol, direction, entry_price, stop_loss, take_profit, "
            "opened_at, is_pending_fill, partially_filled, status, exit_price, exit_reason, "
            "risk_pct, initial_stop_loss, initial_risk_pct, accounting_status, pnl_pct) "
            "VALUES (1, 1, 'EURUSD', 'buy', 100.0, 101.0, 105.0, "
            "'2026-10-16 10:00:00', 0, 0, 'closed', 99.0, 'trailing_stop', "
            "1.0, 98.0, 1.0, 'ok', -0.55)"
        )
    )


def _row(connection: sa.Connection) -> sa.RowMapping:
    return (
        connection.execute(
            sa.text(
                "SELECT initial_stop_loss, initial_risk_pct, pnl_pct, accounting_status "
                "FROM paper_trade_records WHERE id = 1"
            )
        )
        .mappings()
        .one()
    )


def test_migration_initial_schema_paper_trade_roundtrip(tmp_path: Path) -> None:
    """Verify squashed 0001_initial_schema upgrade -> populated -> downgrade -> upgrade idempotency."""
    db_file = tmp_path / "m0001_paper_trade.db"
    engine = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    migration = _load_migration()
    try:
        with engine.begin() as connection:
            ctx = MigrationContext.configure(connection)
            with Operations.context(ctx):
                migration.upgrade()
                cols = {c["name"] for c in sa.inspect(connection).get_columns("paper_trade_records")}
                assert {"initial_stop_loss", "initial_risk_pct", "accounting_status", "pnl_pct"}.issubset(cols)

                _populate_paper_trade(connection)
                first = _row(connection)
                assert first["initial_stop_loss"] == 98.0
                assert first["initial_risk_pct"] == 1.0
                assert first["pnl_pct"] == pytest.approx(-0.55)
                assert first["accounting_status"] == "ok"

                # Idempotent second upgrade preserves existing populated data
                migration.upgrade()
                second = _row(connection)
                assert second["initial_stop_loss"] == 98.0
                assert second["accounting_status"] == "ok"

                migration.downgrade()
                tables_after_down = set(sa.inspect(connection).get_table_names())
                assert "paper_trade_records" not in tables_after_down
                assert "asset_analysis" not in tables_after_down

                # Idempotent downgrade and clean re-upgrade
                migration.downgrade()
                migration.upgrade()
                reup_cols = {c["name"] for c in sa.inspect(connection).get_columns("paper_trade_records")}
                assert {"initial_stop_loss", "initial_risk_pct", "accounting_status", "pnl_pct"}.issubset(reup_cols)
    finally:
        engine.dispose()
