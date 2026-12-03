"""Tests for 0003_position_exit_columns Alembic migration, Position hybrids, and ToolTradeIntelRepository."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.infrastructure.database.domain_models.trading import (
    Base,
    PaperTradeRecord,
    Position,
    TradeOutcome,
)
from monika.infrastructure.database.repositories.tool_trade_intel_repository import (
    SqlAlchemyToolTradeIntelRepository,
)


def test_alembic_0003_position_exit_columns_roundtrip_and_idempotency(tmp_path: Path) -> None:
    """Verify 0003 upgrade -> idempotent repeat -> downgrade -> upgrade preserves DB integrity."""
    from alembic import command
    from alembic.config import Config

    db_file = tmp_path / "pos_exit_cols.db"
    cfg = Config("alembic.ini")
    cfg.attributes["configure_logger"] = False
    cfg.attributes["sqlalchemy_url"] = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    command.upgrade(cfg, "0002_scraper_perf_indexes")
    eng1 = create_engine(f"sqlite:///{db_file.as_posix()}")
    cols_before = {c["name"] for c in inspect(eng1).get_columns("positions")}
    eng1.dispose()
    assert "exit_price" not in cols_before
    assert "exit_reason" not in cols_before
    assert "accounting_status" not in cols_before

    command.upgrade(cfg, "head")
    eng2 = create_engine(f"sqlite:///{db_file.as_posix()}")
    cols_after = {c["name"] for c in inspect(eng2).get_columns("positions")}
    eng2.dispose()
    assert {"exit_price", "exit_reason", "accounting_status"} <= cols_after

    # Repeat upgrade at head (no-op safety)
    command.upgrade(cfg, "head")

    command.downgrade(cfg, "0002_scraper_perf_indexes")
    eng3 = create_engine(f"sqlite:///{db_file.as_posix()}")
    cols_down = {c["name"] for c in inspect(eng3).get_columns("positions")}
    eng3.dispose()
    assert "exit_price" not in cols_down
    assert "exit_reason" not in cols_down
    assert "accounting_status" not in cols_down

    command.upgrade(cfg, "head")


@pytest.mark.asyncio
async def test_position_hybrids_and_tool_trade_intel_repository_queries(tmp_path: Path) -> None:
    """Verify Position hybrid_property SQL filtering and ToolTradeIntelRepository closure/query helpers."""
    db_file = tmp_path / "repo_exit_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    repo = SqlAlchemyToolTradeIntelRepository()
    now = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)

    async with session_factory() as session:
        # Hybrid fallback compatibility + int setter preserves _mt5_close_reason
        p_live = Position(
            mt5_ticket=88001,
            symbol="XAUUSD",
            direction="buy",
            volume=0.5,
            entry_price=2600.0,
            sl=2580.0,
            tp=2640.0,
            is_paper=False,
            status="closed",
            pnl=125.0,
            opened_at=now - timedelta(hours=3),
            closed_at=now - timedelta(hours=1),
            exit_price=2625.0,
            exit_reason=5,
            accounting_status="ok",
        )
        assert p_live._mt5_close_reason == 5
        assert p_live.exit_reason == "5"
        p_live.exit_reason = "tp_hit"
        assert p_live._mt5_close_reason == 5
        p_live.pnl_pct = 1.5
        assert p_live.pnl_pct == pytest.approx(1.5)

        p_unrec = Position(
            mt5_ticket=88002,
            symbol="BTCUSD",
            direction="buy",
            volume=1.0,
            entry_price=80000.0,
            is_paper=False,
            status="closed",
            pnl=None,
            opened_at=now - timedelta(hours=4),
            closed_at=now - timedelta(hours=2),
            accounting_status="unreconciled_missing_deal",
        )
        p_paper_open = Position(
            mt5_ticket=50001,
            analysis_id=701,
            symbol="EURUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.1000,
            is_paper=True,
            status="open",
            pnl=25.0,
            opened_at=now - timedelta(hours=2),
        )
        pt_open = PaperTradeRecord(
            analysis_id=701,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1100,
            lot_size=0.1,
            status="open",
            opened_at=now - timedelta(hours=2),
        )
        session.add_all([p_live, p_unrec, p_paper_open, pt_open])
        await session.flush()

        session.add(
            TradeOutcome(
                position_id=p_live.id,
                symbol="XAUUSD",
                direction="buy",
                entry_price=2600.0,
                exit_price=2625.0,
                pnl_usd=125.0,
                exit_reason="tp_hit",
                holding_hours=2.0,
            )
        )
        await session.commit()

        # SQL expression filtering via hybrid_property
        found = (
            (
                await session.execute(
                    select(Position).where(Position.exit_reason == "tp_hit", Position.exit_price == 2625.0)
                )
            )
            .scalars()
            .all()
        )
        assert len(found) == 1 and found[0].id == p_live.id

        # Query helpers
        agg_pnl, agg_total, agg_wins = await repo.aggregate_closed_position_pnl(
            tx=session, is_paper=False, closed_since=now - timedelta(days=1)
        )
        unrec_count = await repo.count_unreconciled_closed_positions(
            tx=session, is_paper=False, closed_since=now - timedelta(days=1)
        )
        assert agg_pnl == pytest.approx(125.0)
        assert agg_total == 2
        assert agg_wins == 1
        assert unrec_count == 1

        outcomes = await repo.list_trade_outcomes_by_position_ids(tx=session, position_ids=[p_live.id])
        assert len(outcomes) == 1 and outcomes[0].exit_reason == "tp_hit"
        assert await repo.list_trade_outcomes_by_position_ids(tx=session, position_ids=[]) == []

        paper_positions = await repo.list_paper_positions_by_analysis_ids(tx=session, analysis_ids=[701])
        assert len(paper_positions) == 1 and paper_positions[0].analysis_id == 701
        assert await repo.list_paper_positions_by_analysis_ids(tx=session, analysis_ids=[]) == []

        # close_open_positions_batch closes linked open PaperTradeRecord in lockstep
        closed_n = await repo.close_open_positions_batch(
            tx=session,
            filter_type="profit",
            closed_at=now,
            is_paper=True,
            exit_reason="manual_profit_take",
        )
        assert closed_n == 1
        await session.refresh(p_paper_open)
        await session.refresh(pt_open)
        assert p_paper_open.status == "closed"
        assert p_paper_open.exit_reason == "manual_profit_take"
        assert p_paper_open.accounting_status == "ok"
        assert pt_open.status == "closed"
        assert pt_open.accounting_status == "unreconciled_batch_close"

    await engine.dispose()


def test_0003_migration_offline_and_missing_table_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover offline SQL mode, missing table guard, and duplicate-column guards in 0003 migration."""
    import importlib.util

    mig_path = (
        Path(__file__).resolve().parents[4]
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0003_position_exit_columns.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0003_cov", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    added_cols: list[str] = []
    dropped_cols: list[str] = []

    class _FakeBatch:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def drop_column(self, name: str) -> None:
            dropped_cols.append(name)

    fake_op = SimpleNamespace(
        get_context=lambda: SimpleNamespace(as_sql=True),
        add_column=lambda tbl, col: added_cols.append(f"{tbl}.{col.name}"),
        batch_alter_table=lambda _tbl: _FakeBatch(),
    )
    monkeypatch.setattr(mod, "op", fake_op)
    mod.upgrade()
    mod.downgrade()
    assert len(added_cols) == 3 and len(dropped_cols) == 3

    # Missing table -> no-op
    monkeypatch.setattr(
        mod,
        "op",
        SimpleNamespace(
            get_context=lambda: SimpleNamespace(as_sql=False),
            get_bind=lambda: object(),
            add_column=lambda *_a: (_ for _ in ()).throw(AssertionError("should not add")),
            batch_alter_table=lambda *_a: (_ for _ in ()).throw(AssertionError("should not drop")),
        ),
    )
    monkeypatch.setattr(
        mod.sa,
        "inspect",
        lambda _b: SimpleNamespace(get_table_names=lambda: ["orders"]),
    )
    mod.upgrade()
    mod.downgrade()

    # Table present, all columns already present on upgrade, none present on downgrade -> skipped cleanly
    cols_toggle = iter([[{"name": "exit_price"}, {"name": "exit_reason"}, {"name": "accounting_status"}], []])
    monkeypatch.setattr(
        mod.sa,
        "inspect",
        lambda _b: SimpleNamespace(
            get_table_names=lambda: ["positions"],
            get_columns=lambda _t: next(cols_toggle),
        ),
    )
    mod.upgrade()
    mod.downgrade()


@pytest.mark.asyncio
async def test_mt5_history_helpers_and_broker_gateway_adapter_fallbacks() -> None:
    """Cover _history_helpers normalizers and InfrastructureBrokerGatewayAdapter deal/order history fallbacks."""
    from monika.infrastructure.adapters.broker_gateway_adapter import InfrastructureBrokerGatewayAdapter
    from monika.infrastructure.brokers.mt5._history_helpers import (
        _normalize_mt5_deal_dict,
        _normalize_mt5_order_dict,
        _to_mt5_server_dt,
    )

    dt_default = _to_mt5_server_dt(None, 3600)
    assert dt_default.tzinfo is None
    dt_naive = _to_mt5_server_dt(datetime(2026, 12, 3, 10, 0), 7200)
    assert dt_naive == datetime(2026, 12, 3, 12, 0)

    assert _normalize_mt5_deal_dict({"ticket": 1}, 0) == {"ticket": 1}
    weird_deal = SimpleNamespace(
        ticket=5, order=6, position_id=7, symbol="EURUSD", type=99, reason="x", entry="y", time=0
    )
    nd = _normalize_mt5_deal_dict(weird_deal, 0)
    assert nd["reason_label"] == "x" and nd["entry_label"] == "y" and nd["time"] is None

    assert _normalize_mt5_order_dict({"ticket": 2}, 0) == {"ticket": 2}
    no = _normalize_mt5_order_dict(SimpleNamespace(ticket=3, time_setup=0, time_done=1733184000 + 3600), 3600)
    assert no["time_done"] == "2024-12-03T00:00:00+00:00"

    gw = InfrastructureBrokerGatewayAdapter()

    class _ClientWithTypedMethod:
        async def get_deal_history(self, *, ticket=None, symbol=None, date_from=None, date_to=None, as_dicts=False):
            return [{"ticket": ticket, "symbol": symbol, "as_dicts": as_dicts}]

        async def get_order_history(self, *, ticket=None, symbol=None, date_from=None, date_to=None, as_dicts=False):
            return [{"ticket": ticket, "order": True}]

    d_ok = await gw.fetch_terminal_deal_history(
        _ClientWithTypedMethod(), broker_ticket=11, symbol="XAUUSD", as_dicts=True
    )
    o_ok = await gw.fetch_terminal_order_history(_ClientWithTypedMethod(), broker_ticket=12)
    assert d_ok == [{"ticket": 11, "symbol": "XAUUSD", "as_dicts": True}]
    assert o_ok == [{"ticket": 12, "order": True}]

    class _LegacyRunClient:
        def __init__(self) -> None:
            self.calls: list[tuple[object, tuple[object, ...]]] = []

        async def get_deal_history(self):
            raise TypeError("legacy positional only")

        async def get_order_history(self):
            raise TypeError("legacy positional only")

        async def _run(self, fn, *args):
            self.calls.append((fn.__name__, args))
            return [{"ok": True}]

    class _NoMethodRunClient:
        async def _run(self, _fn, *_args):
            return [{"via_run": True}]

    leg = _LegacyRunClient()
    no_meth = _NoMethodRunClient()
    assert await gw.fetch_terminal_deal_history(leg, broker_ticket=55) == [{"ok": True}]
    assert await gw.fetch_terminal_deal_history(leg, symbol="EURUSD", as_dicts=True) == [{"ok": True}]
    assert await gw.fetch_terminal_order_history(leg, broker_ticket=77, symbol="EURUSD") == [{"ok": True}]
    assert await gw.fetch_terminal_deal_history(no_meth, broker_ticket=10) == [{"via_run": True}]
    assert await gw.fetch_terminal_order_history(no_meth, broker_ticket=10) == [{"via_run": True}]
    assert len(leg.calls) == 3
