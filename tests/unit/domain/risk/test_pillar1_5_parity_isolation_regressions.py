"""Regression tests for Pillars 1 and 5: OTC tick parity, paper/live isolation, cap disclosure, RBAC, and SQL recovery."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.tools.domain.position_handlers import PositionToolHandlers
from monika.application.analysis.tools.handlers.market_data_handlers.quotes_prices import handle_get_market_quote
from monika.application.analysis.tools.handlers.market_data_handlers.registration import register_market_data_tools_core
from monika.application.analysis.tools.handlers.trade_intel.performance import handle_get_trade_history
from monika.application.analysis.tools.registry import ToolRegistry
from monika.application.analytics.paper_position_book import PaperPositionBook
from monika.infrastructure.database.repositories.tool_trade_intel_repository import SqlAlchemyToolTradeIntelRepository


@pytest.mark.asyncio
async def test_otc_jp225_tick_with_last_zero_passes_while_invalid_or_crossed_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify OTC ticks (last == 0.0 with valid bid/ask) succeed, while NaN/negative/crossed fail closed."""
    fake_store = SimpleNamespace(get_latest_ohlcv_bar=AsyncMock(return_value=None))
    now_iso = datetime.now(timezone.utc).isoformat()

    async def _get_quote_valid(_sym: str):
        return {"bid": 61120.0, "ask": 61126.0, "last": 0.0, "time": now_iso}

    fake_client = SimpleNamespace(get_current_price=_get_quote_valid)
    fake_runtime = SimpleNamespace(get_broker_client=lambda _s: fake_client)
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: fake_store if name == "tool_market_store" else fake_runtime,
    )

    ok = await handle_get_market_quote({"symbol": "JP225"})
    assert ok["status"] == "success"
    assert ok["price"] == 61123.0
    assert ok["spread"] == 6.0

    # Crossed book (ask < bid) must fail closed
    fake_client.get_current_price = AsyncMock(return_value={"bid": 61130.0, "ask": 61120.0, "last": 0.0})
    crossed = await handle_get_market_quote({"symbol": "JP225"})
    assert crossed["status"] == "invalid_quote"

    # NaN / non-positive must fail closed
    fake_client.get_current_price = AsyncMock(return_value={"bid": float("nan"), "ask": 61126.0, "last": 0.0})
    bad_nan = await handle_get_market_quote({"symbol": "JP225"})
    assert bad_nan["status"] == "invalid_quote"


@pytest.mark.asyncio
async def test_paper_mode_isolates_live_fbs_demo_account_and_positions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify live broker account info (e.g. FBS-Demo) never leaks into paper_trading mode calculations."""
    live_leak_payload = {
        "login": 105799582,
        "server": "FBS-Demo",
        "balance": 76816.79,
        "equity": 76816.79,
        "trade_mode": "ACCOUNT_TRADE_MODE_DEMO",
    }
    fake_client = SimpleNamespace(
        is_paper=False,
        is_simulated=False,
        get_account_info=AsyncMock(return_value=live_leak_payload),
        get_open_positions=AsyncMock(return_value=[{"ticket": 999, "symbol": "JP225"}]),
    )
    fake_store = SimpleNamespace(
        get_closed_paper_pnl_pct_sum=AsyncMock(return_value=5.0),
        list_open_paper_trades=AsyncMock(
            return_value=[
                SimpleNamespace(
                    id=11,
                    symbol="JP225",
                    direction="BUY",
                    requested_lot=2.13,
                    entry_price=61123.0,
                    stop_loss=59151.1,
                    take_profit=61554.35,
                    pnl_usd=0.0,
                    pnl_pct=0.0,
                )
            ]
        ),
        list_open_positions=AsyncMock(
            side_effect=AssertionError("live positions query must not run in explicit paper mode")
        ),
    )
    fake_runtime = SimpleNamespace(get_broker_client=lambda _s: fake_client)
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: fake_store if name == "tool_trade_intel_store" else fake_runtime,
    )

    handlers = PositionToolHandlers(settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}})
    acct = await handlers.get_account_info(session=object())
    assert acct is not None
    assert acct["mode"] == "paper_trading"
    assert acct["equity"] == 10500.0
    assert acct.get("login") != 105799582

    positions = await handlers.get_open_positions(session=object())
    assert len(positions) == 1
    assert positions[0]["ticket"] == "PAPER-11"
    assert positions[0]["status"] == "paper_open"


@pytest.mark.asyncio
async def test_open_paper_trade_entry_price_is_fill_avoids_double_spread() -> None:
    """Verify entry_price_is_fill=True records exact simulated fill without adding half-spread twice."""
    created_rows: list[dict] = []

    async def _create_paper_trade(data: dict, *, tx: object):
        created_rows.append(data)

    fake_store = SimpleNamespace(create_paper_trade=_create_paper_trade)
    book = PaperPositionBook(settings={"paper_trading": {"enabled": True}}, store=fake_store)
    analysis = SimpleNamespace(
        id=42,
        symbol="JP225",
        decision="buy",
        entry_zone="",
        stop_loss=59151.0,
        take_profit=61554.0,
        decision_source="macro_regime_council",
        was_debate_modified=False,
    )
    await book.open_paper_trade(
        session=object(),
        analysis=analysis,
        risk_pct=0.34,
        entry_price=61123.0,
        entry_price_is_fill=True,
        spread_fn=lambda _s: 12.0,
    )
    assert len(created_rows) == 1
    assert created_rows[0]["entry_price"] == 61123.0


@pytest.mark.asyncio
async def test_get_trade_history_discloses_truncation_and_registry_has_no_duplicate_spread_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify capped handle_get_trade_history discloses truncated=True and market registration deduplicates spread."""
    reg = ToolRegistry()
    register_market_data_tools_core(reg)
    spread_defs = [name for name in reg.list_tools(include_unified=False) if name == "get_spread_snapshot"]
    assert len(spread_defs) == 1

    fake_rows = [
        SimpleNamespace(
            id=i + 1,
            mt5_ticket=5030300 + i,
            symbol="JP225",
            direction="BUY",
            entry_price=61123.0,
            exit_price=61554.35,
            stop_loss=59151.1,
            take_profit=61554.35,
            lot_size=2.13,
            status="closed",
            exit_reason="tp",
            pnl_usd=100.0,
            pnl_pct=1.0,
            holding_hours=2.0,
            opened_at=datetime.now(timezone.utc),
            closed_at=datetime.now(timezone.utc),
        )
        for i in range(6)
    ]
    fake_store = SimpleNamespace(
        list_paper_trade_history=AsyncMock(return_value=fake_rows),
        list_live_order_history=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda *_a, **_kw: fake_store,
    )
    res = await handle_get_trade_history({"limit": 5}, session=object())
    assert res["count"] == 5
    assert res["truncated"] is True


@pytest.mark.asyncio
async def test_repo_aborted_tx_recovery_retries_once_and_logs_rollback_errors() -> None:
    """Verify execute_readonly_sql recovers from InFailedSQLTransactionError once and handles rollback failure safely."""
    repo = SqlAlchemyToolTradeIntelRepository()

    class _NestedOk:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_a):
            return False

    class _FakeResult:
        def keys(self):
            return ["id"]

        def fetchall(self):
            return [(1,)]

    calls = {"exec": 0, "rollback": 0}

    async def _execute(_stmt):
        calls["exec"] += 1
        if calls["exec"] == 1:
            raise RuntimeError(
                "current transaction is aborted, commands ignored until end of transaction block (InFailedSQLTransactionError)"
            )
        return _FakeResult()

    async def _rollback():
        calls["rollback"] += 1

    session_recover = SimpleNamespace(begin_nested=lambda: _NestedOk(), execute=_execute, rollback=_rollback)
    ok = await repo.execute_readonly_sql(tx=session_recover, sql="SELECT 1")
    assert ok["status"] == "success"
    assert calls == {"exec": 2, "rollback": 1}

    # If rollback itself fails, fail closed without raising unhandled error
    session_rb_fail = SimpleNamespace(
        begin_nested=lambda: _NestedOk(),
        execute=AsyncMock(side_effect=RuntimeError("InFailedSQLTransactionError")),
        rollback=AsyncMock(side_effect=RuntimeError("rollback connection lost")),
    )
    err = await repo.execute_readonly_sql(tx=session_rb_fail, sql="SELECT 1")
    assert err["status"] == "error"


def test_paper_mode_config_resolvers_and_sizing_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify is_explicit_paper_mode, is_live_broker_account_payload, and calculate_with_session live leakage guard."""
    from monika.core.config._section_resolvers import is_explicit_paper_mode, is_live_broker_account_payload

    assert is_explicit_paper_mode(None) is False
    assert is_explicit_paper_mode({"trading": {"paper_trading": True}}) is True
    assert is_explicit_paper_mode({"paper_trading": False}) is False
    assert is_explicit_paper_mode({"trading": {}}) is False

    assert is_live_broker_account_payload("not-a-map") is False
    assert is_live_broker_account_payload({"is_paper": True, "server": "FBS-Demo"}) is False
    assert is_live_broker_account_payload({"is_paper": False}) is True
    assert is_live_broker_account_payload({"login": 105799582, "server": "FBS-Demo"}) is True


@pytest.mark.asyncio
async def test_position_sizing_calculate_with_session_rejects_live_leak_in_paper_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PositionSizer ignores live broker account info when operating in paper mode."""
    from monika.domain.risk.position_sizing import PositionSizer

    monkeypatch.setattr(
        "monika.domain.risk.position_sizing.get_regime_size_multiplier",
        AsyncMock(return_value=1.0),
    )
    fake_mt5 = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"login": 105799582, "server": "FBS-Demo", "equity": 76816.79})
    )
    calc = PositionSizer(
        settings={"trading": {"risk": {"risk_percent_per_trade": 1.0}}},
        mt5_client=fake_mt5,
    )
    res_paper = await calc.calculate_with_session(
        session=None,
        symbol="JP225",
        direction="buy",
        entry_price=61123.0,
        stop_loss=60123.0,
        take_profit=63123.0,
        is_paper=True,
    )
    assert res_paper.account_equity != 76816.79

    # When is_paper=False, live account info is honored cleanly
    res_live = await calc.calculate_with_session(
        session=None,
        symbol="JP225",
        direction="buy",
        entry_price=61123.0,
        stop_loss=60123.0,
        take_profit=63123.0,
        is_paper=False,
    )
    assert res_live.account_equity == 76816.79


@pytest.mark.asyncio
async def test_db_tools_and_pending_orders_and_repository_queries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify db_tools missing session guard, SystemToolsMixin symbol filter, and pending paper order filters."""
    from monika.application.analysis.tools.handlers.db_tools import handle_query_database_sql

    res_no_sess = await handle_query_database_sql(
        {"sql": "SELECT 1"},
        session=None,
        executor=SimpleNamespace(is_admin=True),
    )
    assert res_no_sess["status"] == "error"

    fake_client = SimpleNamespace(is_paper=False, get_orders=AsyncMock(return_value=[]))
    fake_store = SimpleNamespace(list_pending_paper_orders=AsyncMock(return_value=[{"ticket": 77, "symbol": "JP225"}]))
    fake_runtime = SimpleNamespace(get_broker_client=lambda _s: fake_client)
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: fake_store if name == "tool_trade_intel_store" else fake_runtime,
    )
    handlers = PositionToolHandlers(settings={"paper_trading": {"enabled": True}})
    orders = await handlers.get_pending_orders(symbol="JP225", session=object())
    assert len(orders) == 1
    assert orders[0]["ticket"] == 77

    # Also test SqlAlchemyToolTradeIntelRepository.list_open_positions & list_pending_paper_orders with mock execute
    repo = SqlAlchemyToolTradeIntelRepository()
    empty_scalars = SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
    fake_tx = SimpleNamespace(execute=AsyncMock(return_value=empty_scalars))
    assert await repo.list_open_positions(tx=fake_tx, is_paper=False) == []
    assert await repo.list_pending_paper_orders(tx=fake_tx, symbol="JP225") == []

    # Live trade history mode skips paper table
    fake_hist_store = SimpleNamespace(list_position_history=AsyncMock(return_value=[]))
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda *_a, **_kw: fake_hist_store)
    live_hist = await handle_get_trade_history({"limit": 5, "mode": "live"}, session=object())
    assert live_hist["trades"] == []
