from tests.conftest import create_mock_async_session

"""
Unit tests for PaperTradeRecord detection_method and exit_reason truncation fix.
Validates model column lengths, Alembic migration chain, and PaperTracker error isolation.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone
import sqlalchemy as sa

from monika.infrastructure.database.models import PaperTradeRecord, AssetAnalysis, Position, PriceOHLCV
from monika.application.analytics.paper_tracker import PaperTracker


def test_papertraderecord_model_column_lengths():
    """Verify PaperTradeRecord detection_method and exit_reason are defined as String(100)."""
    detection_col = PaperTradeRecord.__table__.columns["detection_method"]
    exit_col = PaperTradeRecord.__table__.columns["exit_reason"]

    assert isinstance(detection_col.type, sa.String)
    assert detection_col.type.length >= 100, f"Expected detection_method length >= 100, got {detection_col.type.length}"

    assert isinstance(exit_col.type, sa.String)
    assert exit_col.type.length >= 100, f"Expected exit_reason length >= 100, got {exit_col.type.length}"


def test_detection_method_string_generation_fits():
    """Verify that all standard combined detection_method strings fit safely within String(100)."""
    tp_methods = ["close_price", "high_low", "custom_conservative_method"]
    sl_conflicts = ["sl_wins", "tp_wins", "split_decision_wins"]

    for tp in tp_methods:
        for sl in sl_conflicts:
            combined = f"{tp}_tp_{sl}_sl"
            assert len(combined) <= 100
            # Test default case specifically
            if tp == "close_price" and sl == "sl_wins":
                assert combined == "close_price_tp_sl_wins_sl"
                assert len(combined) == 25


def test_alembic_migration_chain(tmp_path):
    """Verify squashed 0001_initial_schema revision contract and upgrade -> populated -> downgrade -> upgrade."""
    import ast
    import importlib
    import os
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from monika.core.paths import get_repo_root

    migration_path = str(
        get_repo_root()
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0001_initial_schema.py"
    )
    assert os.path.exists(migration_path), f"Migration file missing at {migration_path}"

    with open(migration_path, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=migration_path)

    globals_assigned = {}
    functions = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and isinstance(node.value, ast.Constant):
                    globals_assigned[target.id] = node.value.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and isinstance(node.value, ast.Constant):
                globals_assigned[node.target.id] = node.value.value
        elif isinstance(node, ast.FunctionDef):
            functions.add(node.name)

    assert globals_assigned.get("revision") == "0001_initial_schema"
    assert globals_assigned.get("down_revision") is None
    assert "upgrade" in functions
    assert "downgrade" in functions

    mig_mod = importlib.import_module("monika.infrastructure.database.migrations.versions.0001_initial_schema")
    db_file = tmp_path / "m0001_chain.db"
    engine = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig_mod.upgrade()
                cols = {c["name"] for c in sa.inspect(conn).get_columns("paper_trade_records")}
                assert {"detection_method", "exit_reason"}.issubset(cols)

                conn.execute(
                    sa.text(
                        "INSERT INTO paper_trade_records "
                        "(id, symbol, direction, entry_price, stop_loss, take_profit, opened_at, "
                        "is_pending_fill, partially_filled, status, detection_method, exit_reason) "
                        "VALUES (1, 'EURUSD', 'buy', 1.35, 1.345, 1.36, '2026-08-27 10:00:00', "
                        "0, 0, 'closed', 'close_price_tp_sl_wins_sl', 'sl_hit')"
                    )
                )
                saved = conn.execute(
                    sa.text("SELECT detection_method FROM paper_trade_records WHERE id = 1")
                ).scalar_one()
                assert saved == "close_price_tp_sl_wins_sl"

                mig_mod.upgrade()
                assert conn.execute(sa.text("SELECT COUNT(*) FROM paper_trade_records WHERE id = 1")).scalar_one() == 1

                mig_mod.downgrade()
                assert "paper_trade_records" not in sa.inspect(conn).get_table_names()

                mig_mod.upgrade()
                assert "paper_trade_records" in sa.inspect(conn).get_table_names()
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_paper_tracker_check_sl_tp_sets_full_detection_method():
    """Verify PaperTracker._check_sl_tp correctly populates detection_method without truncation."""
    tracker = PaperTracker()
    session = create_mock_async_session()

    trade = PaperTradeRecord(
        id=3,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.3500,
        stop_loss=1.3450,
        take_profit=1.3600,
        opened_at=datetime(2026, 8, 27, 10, 0, tzinfo=timezone.utc),
        status="open",
        risk_pct=0.75,
    )

    # Bar hitting SL
    bar = MagicMock()
    bar.timestamp = datetime(2026, 8, 27, 12, 0, tzinfo=timezone.utc)
    bar.low = 1.3440  # Below SL of 1.3450
    bar.high = 1.3520
    bar.close = 1.3460

    class _NoNewsStore:
        async def has_high_impact_calendar_event(self, *args, **kwargs) -> bool:
            return False

        async def get_analysis_stop_loss(self, *args, **kwargs):
            return None

    tracker = PaperTracker(store=_NoNewsStore())
    result = await tracker.fill_evaluator.check_sl_tp(session, trade, [bar], "M15")

    assert result is not None
    assert trade.status == "closed"
    assert trade.exit_reason == "sl_hit"
    assert trade.detection_method == "close_price_tp_sl_wins_sl"
    assert len(trade.detection_method) == 25


@pytest.mark.asyncio
async def test_paper_tracker_error_isolation_on_flush_failure():
    """Verify that if an individual trade encounters an exception during processing,
    the failure is isolated, session rolled back, and the failed trade is not included in closed list."""
    session = create_mock_async_session()

    trade_bad = PaperTradeRecord(
        id=99,
        analysis_id=42,
        symbol="GBPUSD",
        direction="buy",
        entry_price=1.2500,
        stop_loss=1.2400,
        take_profit=1.2700,
        opened_at=datetime(2026, 8, 27, 10, 0, tzinfo=timezone.utc),
        risk_pct=0.75,
        status="open",
    )

    sl_bar = MagicMock()
    sl_bar.timestamp = datetime(2026, 8, 27, 12, 0, tzinfo=timezone.utc)
    sl_bar.low = 1.2390
    sl_bar.high = 1.2510
    sl_bar.close = 1.2395

    class _FailingStore:
        async def list_open_paper_trades(self, *, tx=None):
            return [trade_bad]

        async def list_bars_since(self, *args, **kwargs):
            return [sl_bar]

        async def has_high_impact_calendar_event(self, *args, **kwargs) -> bool:
            return False

        async def get_analysis_stop_loss(self, *args, **kwargs):
            return 1.2400

        async def close_linked_position_and_plans(self, *args, **kwargs):
            raise Exception("Simulated Flush Failure")

        async def rollback_tx(self, *, tx=None):
            await session.rollback()

        async def commit_tx(self, *, tx=None):
            await session.commit()

    tracker = PaperTracker(store=_FailingStore())
    closed = await tracker.check_and_close_trades(session)

    # Failed trade should NOT be in closed list
    assert len(closed) == 0
    # Session rollback should be called
    assert session.rollback.called
