"""Unit and repository tests for Fase 4A Terminal Workspace, Pending Orders, RiskGate Heat, Brokers, and Trade History."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from hypothesis import given, settings as hyp_settings, strategies as st
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.agent.monitors import paper_trade_monitor
from monika.core.primitives import clock
from monika.application.execution.service.multi_account_adapter import MultiAccountBrokerAdapter
from monika.application.services import trading_service_pending as tsp_mod
from monika.application.services.terminal_workspace_service import TerminalWorkspaceService
from monika.application.services.trading_service import TradingService
from monika.application.services.trading_service_pending import (
    cancel_pending_order,
    modify_pending_order,
    neutralize_csv_cell,
    submit_manual_pending_order,
)
from monika.application.services.trading_service_preview import (
    normalize_manual_order_type,
    parse_expiration_utc,
    validate_pending_geometry,
)
from monika.application.services.workspace_chart.presets import normalize_chart_workspace_config
from monika.core.container import get_container
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.brokers import _ibkr_execution_helpers as ibkr_helpers
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter
from monika.infrastructure.brokers.ibkr_adapter import IBKRBrokerAdapter
from monika.infrastructure.brokers.mt5 import _pending_ops
from monika.infrastructure.brokers.mt5.execution import MT5ExecutionComponent
from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.database.models import (
    AssetAnalysis,
    ChartDrawing,
    DXYData,
    DecisionReflection,
    NewsItem,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    TechnicalIndicator,
    TradeOutcome,
    TreasuryYield,
    VIXData,
)
from monika.infrastructure.database.repositories.execution_sync_store_repository import (
    SqlAlchemyExecutionSyncStoreRepository,
)
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
from monika.infrastructure.database.repositories.terminal_store_repository import (
    SqlAlchemyTerminalStoreRepository,
    _drawing_to_dict,
)


def _make_tx_opener(db_session: AsyncSession):
    @asynccontextmanager
    async def _tx():
        yield db_session

    return _tx


def _build_test_risk_gate(settings: dict[str, Any] | None = None) -> RiskGate:
    cfg = settings or {
        "paper_trading": {"enabled": True, "initial_balance": 10000.0},
        "trading": {
            "symbol": "EURUSD",
            "permitted_assets": ["EURUSD", "XAUUSD", "GBPUSD"],
            "risk": {
                "risk_percent_per_trade": 1.0,
                "max_daily_drawdown_percent": 5.0,
                "max_weekly_drawdown_percent": 10.0,
                "max_concurrent_positions": 4,
                "max_portfolio_heat_pct": 4.0,
                "min_risk_reward_ratio": 1.0,
                "cooldown_after_consecutive_losses": 99,
            },
        },
        "risk": {
            "max_portfolio_heat_pct": 4.0,
            "max_concurrent_positions": 4,
        },
    }
    repo = SqlAlchemyRiskRepository(settings=cfg)
    return RiskGate(settings=cfg, data_provider=repo)


@pytest.fixture
def weekday_clock():
    """Keep RiskGate weekday/session guards deterministic even when CI runs on weekends."""
    with clock.simulated_clock(datetime(2026, 6, 3, 14, 0, tzinfo=timezone.utc)):
        yield


async def _seed_healthy_market_db(
    db_session: AsyncSession, symbol: str = "EURUSD", entry_price: float = 1.0900
) -> AssetAnalysis:
    """Seed fresh OHLCV, indicators, news, DXY/VIX, yields, and AssetAnalysis for real RiskGate checks."""
    now = clock.now()
    db_session.add(VIXData(date=now - timedelta(days=2), close=15.5))
    db_session.add(DXYData(date=now - timedelta(days=2), close=99.5))
    db_session.add(TreasuryYield(tenor="10Y_REAL", yield_percent=1.6, date=now - timedelta(days=2)))
    for tf in ("M15", "H1", "H4", "D1"):
        db_session.add(
            PriceOHLCV(
                symbol=symbol,
                timeframe=tf,
                timestamp=now - timedelta(minutes=5),
                canonical_timestamp=now - timedelta(minutes=5),
                open=entry_price,
                high=entry_price * 1.001,
                low=entry_price * 0.999,
                close=entry_price,
                volume=1000.0,
            )
        )
    for tf in ("H1", "H4", "D1"):
        db_session.add(
            TechnicalIndicator(
                symbol=symbol,
                timeframe=tf,
                timestamp=now - timedelta(minutes=5),
                indicator_name="RSI_14",
                value_json='{"rsi": 52.0}',
            )
        )
    db_session.add(
        NewsItem(
            source="rss_reuters",
            title="Steady macro tone",
            url="https://example.com/macro",
            fetched_at=now - timedelta(minutes=10),
            published_at=now - timedelta(minutes=10),
            currency_tags="EUR,USD",
            impact="LOW",
        )
    )
    ana = AssetAnalysis(
        symbol=symbol,
        decision="BUY",
        confidence=84.0,
        confluence_score=16,
        priced_in_score=20.0,
        decision_source="ai_confluence",
        generated_at=now - timedelta(minutes=5),
    )
    db_session.add(ana)
    await db_session.flush()
    return ana


# =============================================================================
# 1. Pure Helpers, Normalization, Geometry, HMAC Tokens & Hypothesis Invariants
# =============================================================================


def test_order_type_normalization_and_expiration_parsing() -> None:
    assert normalize_manual_order_type("market", "buy") == ("market", "BUY")
    assert normalize_manual_order_type("", "sell") == ("market", "SELL")
    assert normalize_manual_order_type("buy", None) == ("market", "BUY")
    assert normalize_manual_order_type("buy_limit", "sell") == ("buy_limit", "BUY")
    assert normalize_manual_order_type("sell_stop", "buy") == ("sell_stop", "SELL")
    assert normalize_manual_order_type("limit", "buy") == ("buy_limit", "BUY")
    assert normalize_manual_order_type("stop", "sell") == ("sell_stop", "SELL")

    for bad_type, bad_act in (("market", "HOLD"), ("limit", "WAIT"), ("trailing", "buy")):
        with pytest.raises(ValueError):
            normalize_manual_order_type(bad_type, bad_act)

    assert parse_expiration_utc(None) is None
    assert parse_expiration_utc("   ") is None
    future_z = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    dt_z = parse_expiration_utc(future_z)
    assert dt_z is not None and dt_z.tzinfo == timezone.utc
    naive_future = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(tzinfo=None).isoformat()
    assert parse_expiration_utc(naive_future) is not None

    with pytest.raises(ValueError):
        parse_expiration_utc("not-a-date")
    past_iso = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    with pytest.raises(ValueError):
        parse_expiration_utc(past_iso)


def test_validate_pending_geometry_and_token_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    future_iso = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
    exp_dt, err = validate_pending_geometry(
        order_type="buy_limit",
        direction="BUY",
        trigger_price=1.0800,
        stop_loss=1.0750,
        take_profit=1.0900,
        market_quote={"bid": 1.0848, "ask": 1.0850},
        expiration_utc=future_iso,
    )
    assert exp_dt is not None and err is None

    # Failing market-side & bracket checks
    assert (
        validate_pending_geometry(
            order_type="buy_limit",
            direction="BUY",
            trigger_price=1.0900,
            stop_loss=1.0850,
            market_quote={"bid": 1.0848, "ask": 1.0850},
        )[1]
        is not None
    )
    assert (
        validate_pending_geometry(
            order_type="sell_limit",
            direction="SELL",
            trigger_price=1.0800,
            stop_loss=1.0850,
            market_quote={"bid": 1.0848, "ask": 1.0850},
        )[1]
        is not None
    )
    assert (
        validate_pending_geometry(
            order_type="buy_stop",
            direction="BUY",
            trigger_price=1.0820,
            stop_loss=1.0780,
            market_quote={"bid": 1.0848, "ask": 1.0850},
        )[1]
        is not None
    )
    assert (
        validate_pending_geometry(
            order_type="sell_stop",
            direction="SELL",
            trigger_price=1.0880,
            stop_loss=1.0920,
            market_quote={"bid": 1.0848, "ask": 1.0850},
        )[1]
        is not None
    )
    assert validate_pending_geometry(order_type="buy_limit", direction="BUY", trigger_price=0.0, stop_loss=1.0)[1]
    assert validate_pending_geometry(order_type="buy_limit", direction="BUY", trigger_price=1.1, stop_loss=None)[1]
    assert validate_pending_geometry(order_type="buy_limit", direction="BUY", trigger_price=1.1, stop_loss=1.2)[1]
    assert validate_pending_geometry(
        order_type="buy_limit", direction="BUY", trigger_price=1.1, stop_loss=1.0, take_profit=1.05
    )[1]
    assert validate_pending_geometry(order_type="sell_limit", direction="SELL", trigger_price=1.1, stop_loss=1.0)[1]
    assert validate_pending_geometry(
        order_type="sell_limit", direction="SELL", trigger_price=1.1, stop_loss=1.2, take_profit=1.15
    )[1]
    assert validate_pending_geometry(
        order_type="buy_limit", direction="BUY", trigger_price=1.1, stop_loss=1.0, expiration_utc="bad"
    )[1]

    monkeypatch.setenv("MONIKA_ORDER_SIGNING_SECRET", "fase4-unit-secret")
    exp_epoch = datetime.now(timezone.utc).timestamp() + 60.0
    tok = TradingService.generate_preview_token(
        "EURUSD",
        "BUY",
        0.1,
        exp_epoch,
        price=1.08,
        stop_loss=1.075,
        take_profit=1.09,
        order_type="buy_limit",
        expiration_utc=future_iso,
    )
    assert TradingService.verify_preview_token(
        tok,
        "EURUSD",
        "BUY",
        0.1,
        exp_epoch,
        price=1.08,
        stop_loss=1.075,
        take_profit=1.09,
        order_type="buy_limit",
        expiration_utc=future_iso,
    )
    # Cross-order-type tampering fails closed
    assert not TradingService.verify_preview_token(
        tok,
        "EURUSD",
        "BUY",
        0.1,
        exp_epoch,
        price=1.08,
        stop_loss=1.075,
        take_profit=1.09,
        order_type="market",
        expiration_utc=None,
    )
    # Bad order_type fails closed
    assert not TradingService.verify_preview_token(
        tok,
        "EURUSD",
        "BUY",
        0.1,
        exp_epoch,
        order_type="invalid_type",
    )


@given(
    trigger=st.floats(allow_nan=True, allow_infinity=True, width=64),
    sl=st.one_of(st.none(), st.floats(allow_nan=True, allow_infinity=True, width=64)),
)
@hyp_settings(max_examples=60)
def test_validate_pending_geometry_property_fail_closed(trigger: float, sl: float | None) -> None:
    _dt, err = validate_pending_geometry(
        order_type="buy_limit",
        direction="BUY",
        trigger_price=trigger,
        stop_loss=sl,
    )
    if (
        not (trigger == trigger)
        or trigger <= 0.0
        or trigger == float("inf")
        or sl is None
        or not (sl == sl)
        or sl <= 0.0
        or sl == float("inf")
        or sl >= trigger
    ):
        assert err is not None


def test_presets_pane_count_and_csv_formula_neutralization() -> None:
    c1 = normalize_chart_workspace_config({"pane_count": 3, "pane_oscillators": ["rsi", "macd", "atr", "bogus"]})
    assert c1["pane_count"] == 3
    assert c1["pane_oscillators"] == ["rsi", "macd"]
    c2 = normalize_chart_workspace_config({"pane_count": "1"})
    assert c2["pane_count"] == 1
    c3 = normalize_chart_workspace_config({"pane_count": True, "pane_oscillators": ["bogus_only"]})
    assert "pane_count" not in c3

    for payload, expected in (
        (None, ""),
        ("=SUM(A1:A2)", "'=SUM(A1:A2)"),
        ("+1+2", "'+1+2"),
        ("-10.5", "'-10.5"),
        ("@evil", "'@evil"),
        ("\tcmd", "'\tcmd"),
        ("\rcmd", "'\rcmd"),
        ("EURUSD", "EURUSD"),
    ):
        assert neutralize_csv_cell(payload) == expected


# =============================================================================
# 2. Chart Drawings CRUD & Pending Orders Lifecycle with Real SQLite & RiskGate
# =============================================================================


@pytest.mark.asyncio
async def test_chart_drawings_and_workspace_service(db_session: AsyncSession) -> None:
    tx_opener = _make_tx_opener(db_session)
    # Invalid JSON fallback coverage
    bad_row = ChartDrawing(
        symbol="EURUSD",
        timeframe="H1",
        drawing_type="trendline",
        points_json="{bad",
        style_json="[bad",
    )
    d = _drawing_to_dict(bad_row)
    assert d["points"] == [] and d["style"] == {}

    for dtype in ("trendline", "horizontal", "ray", "rect", "fib", "text"):
        created = await TerminalWorkspaceService.create_drawing(
            symbol="EUR/USD",
            timeframe="h1",
            drawing_type=dtype,
            points=[{"time": 1700000000, "price": 1.085}, {"time": 1700003600, "price": 1.092}],
            style={"color": "#111111", "width": 2},
            label=f"L-{dtype}",
            session_factory=tx_opener,
        )
        assert created["symbol"] == "EURUSD"
        assert created["drawing_type"] == dtype

    listing = await TerminalWorkspaceService.list_drawings("EURUSD", timeframe="H1", session_factory=tx_opener)
    assert len(listing["items"]) == 6
    target_id = str(listing["items"][0]["id"])

    updated = await TerminalWorkspaceService.update_drawing(
        target_id,
        points=[{"time": 1700000000, "price": 1.086}],
        style={"color": "#222222"},
        label="Updated",
        timeframe="H4",
        session_factory=tx_opener,
    )
    assert updated is not None and updated["timeframe"] == "H4" and updated["label"] == "Updated"
    assert await TerminalWorkspaceService.update_drawing("missing-id", label="x", session_factory=tx_opener) is None

    assert await TerminalWorkspaceService.delete_drawing(target_id, session_factory=tx_opener) is True
    assert await TerminalWorkspaceService.delete_drawing(target_id, session_factory=tx_opener) is False

    for kwargs in (
        {"symbol": "EURUSD", "timeframe": "H9", "drawing_type": "ray", "points": [{"price": 1.0}]},
        {"symbol": "EURUSD", "timeframe": "H1", "drawing_type": "circle", "points": [{"price": 1.0}]},
        {"symbol": "EURUSD", "timeframe": "H1", "drawing_type": "ray", "points": []},
    ):
        with pytest.raises(ValueError):
            await TerminalWorkspaceService.create_drawing(session_factory=tx_opener, **kwargs)
    with pytest.raises(ValueError):
        await TerminalWorkspaceService.update_drawing(target_id, timeframe="BAD", session_factory=tx_opener)


@pytest.mark.asyncio
async def test_pending_orders_stacking_risk_heat_modify_cancel_and_fill(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    weekday_clock: None,
) -> None:
    monkeypatch.setenv("MONIKA_ORDER_SIGNING_SECRET", "fase4-unit-pending-secret")
    await _seed_healthy_market_db(db_session, "EURUSD", entry_price=1.0900)
    tx_opener = _make_tx_opener(db_session)
    rg = _build_test_risk_gate()
    future_z = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    mock_broker = SimpleNamespace(get_current_price=AsyncMock(return_value={"bid": 1.0898, "ask": 1.0900}))

    # 1. Preview first BUY_LIMIT below ask
    prev1 = await TradingService.preview_manual_order(
        session=db_session,
        symbol="EURUSD",
        action="BUY",
        volume=0.2,
        entry_price=1.0850,
        stop_loss=1.0800,
        take_profit=1.0960,
        is_paper=True,
        broker_adapter=mock_broker,
        risk_gate=rg,
        order_type="buy_limit",
        expiration_utc=future_z,
    )
    assert prev1.risk_gate_allowed is True
    assert prev1.order_type == "buy_limit"

    # Submit using original Z-suffix string while preview token holds canonical +00:00
    res1 = await TradingService.submit_order(
        session=db_session,
        symbol="EURUSD",
        action="BUY",
        volume=0.2,
        entry_price=1.0850,
        stop_loss=1.0800,
        take_profit=1.0960,
        is_paper=True,
        preview_token=prev1.preview_token,
        token_expires_at=prev1.expires_at,
        broker_adapter=mock_broker,
        risk_gate=rg,
        require_preview_token=True,
        order_type="buy_limit",
        expiration_utc=future_z,
    )
    assert res1.success is True and res1.ticket is not None and res1.order_id

    # Invariant: NO Position created when pending order is staged!
    assert (await db_session.execute(select(Position))).scalars().all() == []

    # 2. Second same-direction manual pending order allowed (stacked limit ladder)
    res2 = await TradingService.submit_order(
        session=db_session,
        symbol="EURUSD",
        action="BUY",
        volume=0.2,
        entry_price=1.0830,
        stop_loss=1.0780,
        take_profit=1.0940,
        is_paper=True,
        broker_adapter=mock_broker,
        risk_gate=rg,
        order_type="buy_limit",
    )
    assert res2.success is True

    # Invalid order_type fails closed
    bad_res = await TradingService.submit_order(
        session=db_session,
        symbol="EURUSD",
        action="BUY",
        volume=0.1,
        entry_price=1.0850,
        stop_loss=1.0800,
        order_type="invalid_order",
    )
    assert bad_res.success is False

    # 3. Widening SL so portfolio heat exceeds 4% must fail closed inside modify_pending_order!
    code_reject, body_reject = await TerminalWorkspaceService.modify_pending_order(
        res1.ticket,
        trigger_price=1.0840,
        sl=1.0200,  # ~640 pips * 0.2 lots -> ~$1280 = 12.8% > 4% heat
        mt5_client=mock_broker,
        risk_gate=rg,
        session_factory=tx_opener,
    )
    assert code_reject == 400 and "RiskGate" in body_reject["message"]

    # Tight acceptable modify with exclude_order_id + clear_expiration succeeds
    code_ok, body_ok = await TerminalWorkspaceService.modify_pending_order(
        res1.ticket,
        trigger_price=1.0840,
        sl=1.0810,
        tp=1.0970,
        clear_expiration=True,
        mt5_client=mock_broker,
        risk_gate=rg,
        session_factory=tx_opener,
    )
    assert code_ok == 200 and body_ok["order"]["trigger_price"] == 1.0840
    assert body_ok["order"]["expiration_utc"] is None

    # Bad geometry on modify returns 422, missing ID returns 404
    assert (
        await TerminalWorkspaceService.modify_pending_order(
            res1.ticket, sl=1.0900, mt5_client=mock_broker, risk_gate=rg, session_factory=tx_opener
        )
    )[0] == 422
    assert (await TerminalWorkspaceService.modify_pending_order(99999999, session_factory=tx_opener))[0] == 404

    # 4. Cancel second order
    code_cancel, body_cancel = await TerminalWorkspaceService.cancel_pending_order(
        res2.ticket, reason="Operator cleanup", session_factory=tx_opener
    )
    assert code_cancel == 200 and body_cancel["order"]["status"] == "cancelled"
    assert (await TerminalWorkspaceService.cancel_pending_order(res2.ticket, session_factory=tx_opener))[0] == 404

    # 5. Stage a GTD order about to expire + evaluate via TerminalStorePort -> expiry + trigger fill -> Position created!
    store = SqlAlchemyTerminalStoreRepository()
    past_dt = datetime.now(timezone.utc) - timedelta(seconds=1)
    await store.create_manual_pending_order(
        symbol="GBPUSD",
        order_type="SELL_LIMIT",
        direction="SELL",
        trigger_price=1.2800,
        volume=0.1,
        stop_loss=1.2850,
        expiration_utc=past_dt,
        ticket=777001,
        is_paper=True,
        tx=db_session,
    )
    eval_res = await TerminalWorkspaceService.evaluate_paper_pending_orders(
        {"EURUSD": {"open": 1.0855, "high": 1.0860, "low": 1.0835, "close": 1.0845}},
        session_factory=tx_opener,
    )
    assert eval_res["filled_count"] == 1 and eval_res["expired_count"] == 1
    positions = (await db_session.execute(select(Position))).scalars().all()
    assert len(positions) == 1 and positions[0].symbol == "EURUSD" and positions[0].is_paper is True


# =============================================================================
# 3. Live Pending Dispatch, Broker Adapters & Kill-Switch DB Cancel
# =============================================================================


@pytest.mark.asyncio
async def test_live_pending_and_broker_adapters(db_session: AsyncSession) -> None:
    ana = await _seed_healthy_market_db(db_session, "EURUSD", entry_price=1.0850)
    rg = _build_test_risk_gate(
        {
            "paper_trading": {"enabled": False},
            "trading": {
                "symbol": "EURUSD",
                "permitted_assets": ["EURUSD", "XAUUSD"],
                "risk": {"max_concurrent_positions": 5, "max_portfolio_heat_pct": 10.0, "min_risk_reward_ratio": 1.0},
            },
            "risk": {"max_portfolio_heat_pct": 10.0},
        }
    )

    # Missing broker adapter fails closed (equity unavailable when is_paper=False)
    res_no_broker = await submit_manual_pending_order(
        session=db_session,
        sym="EURUSD",
        act="BUY",
        norm_otype="buy_limit",
        volume=0.1,
        trigger_price=1.0800,
        stop_loss=1.0750,
        take_profit=1.0900,
        expiration_utc=None,
        is_paper=False,
        actor="admin",
        broker_adapter=None,
        risk_gate=rg,
        latest_analysis=ana,
        next_ticket_fn=lambda: 1,
    )
    assert res_no_broker.success is False and "fail-closed" in (res_no_broker.error_message or "").lower()

    approved_gate = SimpleNamespace(
        settings={"trading": {"risk": {"max_concurrent_positions": 5}}},
        evaluate_proposal=AsyncMock(return_value=SimpleNamespace(approved=True, rejection_reasons=[])),
    )
    res_no_broker_post_gate = await submit_manual_pending_order(
        session=db_session,
        sym="EURUSD",
        act="BUY",
        norm_otype="buy_limit",
        volume=0.1,
        trigger_price=1.0800,
        stop_loss=1.0750,
        take_profit=1.0900,
        expiration_utc=None,
        is_paper=False,
        actor="admin",
        broker_adapter=None,
        risk_gate=approved_gate,
        latest_analysis=ana,
        next_ticket_fn=lambda: 1,
    )
    assert res_no_broker_post_gate.success is False and "unavailable" in (res_no_broker_post_gate.error_message or "")

    # Broker place_order happy + error + submit_order fallback + modify/cancel live paths
    live_broker = SimpleNamespace(
        get_current_price=AsyncMock(return_value={"bid": 1.0848, "ask": 1.0850}),
        get_account_info=AsyncMock(return_value={"equity": 20000.0}),
        place_order=AsyncMock(return_value={"success": True, "retcode": 10008, "ticket": 554433}),
        modify_pending_order=AsyncMock(return_value={"success": True, "retcode": 10009}),
        cancel_order=AsyncMock(return_value=True),
    )
    ok_live = await submit_manual_pending_order(
        session=db_session,
        sym="EURUSD",
        act="BUY",
        norm_otype="buy_limit",
        volume=0.1,
        trigger_price=1.0800,
        stop_loss=1.0750,
        take_profit=1.0900,
        expiration_utc=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
        is_paper=False,
        actor="admin",
        broker_adapter=live_broker,
        risk_gate=approved_gate,
        latest_analysis=ana,
        next_ticket_fn=lambda: 1,
    )
    assert ok_live.success is True and ok_live.ticket == 554433 and ok_live.is_paper is False

    assert (
        await modify_pending_order(
            session=db_session,
            ticket_or_id=554433,
            trigger_price=1.0790,
            broker_adapter=None,
            risk_gate=approved_gate,
            latest_analysis=ana,
        )
    )[0] == 503
    assert (
        await modify_pending_order(
            session=db_session,
            ticket_or_id=554433,
            trigger_price=1.0790,
            broker_adapter=live_broker,
            risk_gate=approved_gate,
            latest_analysis=ana,
        )
    )[0] == 200
    assert (await cancel_pending_order(session=db_session, ticket_or_id=554433, broker_adapter=None))[0] == 503
    assert (await cancel_pending_order(session=db_session, ticket_or_id=554433, broker_adapter=live_broker))[0] == 200

    # BrokerAdapter fail-closed base default
    class _DummyBroker(BrokerAdapter):
        async def connect(self) -> bool:
            return True

        async def disconnect(self) -> None:
            return None

        async def is_connected(self) -> bool:
            return True

        async def get_account_info(self) -> dict:
            return {}

        async def get_positions(self, symbol: str | None = None) -> list:
            return []

        async def get_symbol_info(self, symbol: str) -> dict | None:
            return None

        async def get_current_price(self, symbol: str) -> dict | None:
            return None

        async def get_tick(self, symbol: str) -> dict | None:
            return None

        async def get_ohlcv(self, symbol: str, timeframe: str, count: int = 100):
            return []

        async def submit_order(self, order, sl=None, tp=None, expiration_utc=None, comment="Monika"):
            return SimpleNamespace(success=False)

        async def cancel_order(self, client_order_id: str) -> bool:
            return False

        async def close_position(self, position_id: Any, volume: float | None = None, comment: str = "") -> dict:
            return {}

        async def modify_position(self, position_id: Any, sl: float | None = None, tp: float | None = None) -> dict:
            return {}

        async def close_all_positions(self, comment: str = "EmergencyKill") -> dict:
            return {}

        async def get_orders(self, symbol: str | None = None) -> list:
            return []

    base_res = await _DummyBroker().modify_pending_order("1", price=1.0)
    assert base_res["success"] is False

    # SimulatedBrokerAdapter pending order GTD expiry + modify
    sim = SimulatedBrokerAdapter()
    sim.set_tick("EURUSD", bid=1.0850, ask=1.0852)
    ord_past = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        order_type="buy_limit",
        requested_volume=0.1,
        requested_price=1.0800,
        client_order_id="sim-exp",
        expiration_utc=datetime.now(timezone.utc) - timedelta(seconds=5),
    )
    await sim.submit_order(ord_past, sl=1.0750, tp=1.0900)
    assert sim.check_pending_orders("EURUSD") == []
    assert "sim-exp" not in sim.pending_orders

    ord_live = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        order_type="buy_limit",
        requested_volume=0.1,
        requested_price=1.0800,
        client_order_id="sim-keep",
    )
    ack = await sim.submit_order(
        ord_live, sl=1.0750, tp=1.0900, expiration_utc=datetime.now(timezone.utc) + timedelta(hours=1)
    )
    mod_ok = await sim.modify_pending_order(ack["ticket"], price=1.0810, sl=1.0760, tp=1.0920)
    assert mod_ok["success"] is True and mod_ok["price"] == 1.0810
    assert (await sim.modify_pending_order("missing-sim", price=1.0))["success"] is False

    # MultiAccountBrokerAdapter replication
    master = MagicMock()
    master.modify_pending_order = AsyncMock(return_value={"success": True, "ticket": 11})
    slave = MagicMock()
    slave.modify_pending_order = AsyncMock(return_value={"success": True})
    multi = MultiAccountBrokerAdapter(master_adapter=master, slaves={"slave1": slave})
    rep = await multi.modify_pending_order(11, price=1.08, sl=1.07, tp=1.09)
    assert rep["success"] is True and slave.modify_pending_order.await_count == 1

    # MT5 _pending_ops + MT5ExecutionComponent + MT5LiveAdapter dry_run
    fake_mt5 = MagicMock()
    fake_mt5.TRADE_ACTION_MODIFY = 7
    fake_mt5.ORDER_TIME_SPECIFIED = 2
    fake_mt5.TRADE_RETCODE_DONE = 10009
    fake_mt5.TRADE_RETCODE_PLACED = 10008
    fake_mt5.TRADE_RETCODE_NO_CHANGES = 10025
    fake_mt5.orders_get.return_value = [SimpleNamespace(symbol="EURUSD", price_open=1.08, sl=1.075, tp=1.09, magic=1)]
    fake_mt5.symbol_info.return_value = SimpleNamespace(trade_tick_size=0.00001, digits=5)
    fake_mt5.order_send.return_value = SimpleNamespace(retcode=10025, comment="No changes")
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(__import__("sys").modules, "MetaTrader5", fake_mt5)
        assert _pending_ops._modify_pending_order("bad")["success"] is False
        ok_no_chg = _pending_ops._modify_pending_order(
            "123", price=1.081, expiration_utc=datetime.now(timezone.utc) + timedelta(hours=1)
        )
        assert ok_no_chg["success"] is True and ok_no_chg["retcode"] == 10025
        fake_mt5.orders_get.return_value = []
        assert _pending_ops._modify_pending_order("123")["success"] is False

    live_dry = MT5LiveAdapter(dry_run=True, mt5_client=MagicMock())
    assert (await live_dry.modify_pending_order(1, price=1.08))["success"] is True
    exec_comp = MT5ExecutionComponent.__new__(MT5ExecutionComponent)
    exec_comp.ensure_connected = AsyncMock(return_value=False)  # type: ignore[method-assign]
    assert (await exec_comp.modify_pending_order(1, price=1.08))["success"] is False

    # Kill-switch cancel_pending_orders_on_kill
    sync_repo = SqlAlchemyExecutionSyncStoreRepository()
    assert await sync_repo.cancel_pending_orders_on_kill(reason="x", tx=None) == 0
    await SqlAlchemyTerminalStoreRepository().create_manual_pending_order(
        symbol="XAUUSD",
        order_type="BUY_LIMIT",
        direction="BUY",
        trigger_price=2500.0,
        volume=0.05,
        stop_loss=2480.0,
        ticket=888111,
        is_paper=True,
        tx=db_session,
    )
    cancelled_cnt = await sync_repo.cancel_pending_orders_on_kill(reason="Kill test", is_paper=True, tx=db_session)
    assert cancelled_cnt >= 1


@pytest.mark.asyncio
async def test_ibkr_pending_modify_and_monitor_hook(db_session: AsyncSession) -> None:
    adapter = IBKRBrokerAdapter()
    adapter.is_connected = AsyncMock(return_value=False)  # type: ignore[method-assign]
    assert (await adapter.modify_pending_order(1, price=1.08))["success"] is False

    trade = SimpleNamespace(
        order=SimpleNamespace(
            orderId=42, permId=42, parentId=0, lmtPrice=1.08, auxPrice=0.0, tif="GTC", goodTillDate=""
        ),
        contract=SimpleNamespace(symbol="EURUSD"),
    )
    child_sl = SimpleNamespace(
        order=SimpleNamespace(orderId=43, parentId=42, orderType="STP", lmtPrice=0.0, auxPrice=1.075),
        contract=SimpleNamespace(symbol="EURUSD"),
    )
    child_tp = SimpleNamespace(
        order=SimpleNamespace(orderId=44, parentId=42, orderType="LMT", lmtPrice=1.09, auxPrice=0.0),
        contract=SimpleNamespace(symbol="EURUSD"),
    )
    fake_ib = MagicMock()
    fake_ib.openTrades.return_value = [trade, child_sl, child_tp]
    adapter._ib = fake_ib
    adapter.is_connected = AsyncMock(return_value=True)  # type: ignore[method-assign]
    res_ib = await ibkr_helpers.modify_pending_order(
        adapter,
        42,
        price=1.082,
        sl=1.077,
        tp=1.095,
        expiration_utc=datetime.now(timezone.utc) + timedelta(hours=3),
    )
    assert res_ib["success"] is True and trade.order.tif == "GTD"
    assert child_sl.order.auxPrice == 1.077 and child_tp.order.lmtPrice == 1.095

    # monitor helper on dummy vs real DB session
    assert (await paper_trade_monitor.evaluate_manual_paper_pending_orders(object()))["evaluated"] == 0
    container = get_container()
    orig_term = container.get_port("terminal_store")
    orig_pt = container.get_port("paper_tracker_store")
    container.set_port("terminal_store", None)
    assert (await paper_trade_monitor.evaluate_manual_paper_pending_orders(db_session))["evaluated"] == 0
    container.set_port("terminal_store", orig_term)
    container.set_port("paper_tracker_store", orig_pt)


# =============================================================================
# 4. Closed Trade History Non-Duplicated UNION & Filters
# =============================================================================


@pytest.mark.asyncio
async def test_closed_trade_history_union_dedup_and_honest_none(db_session: AsyncSession) -> None:
    tx_opener = _make_tx_opener(db_session)
    now = datetime.now(timezone.utc)

    ana_ai = AssetAnalysis(
        symbol="EURUSD", decision="BUY", confidence=82.0, confluence_score=5, decision_source="ai_confluence"
    )
    ana_q = AssetAnalysis(
        symbol="XAUUSD",
        decision="SELL",
        confidence=78.0,
        confluence_score=4,
        decision_source="quant_ema",
        source_strategy_id="ema_cross_v1",
    )
    ana_unfilled = AssetAnalysis(symbol="USDJPY", decision="BUY", confidence=70.0, confluence_score=3)
    db_session.add_all([ana_ai, ana_q, ana_unfilled])
    await db_session.flush()

    # Paired Position + PaperTradeRecord on same analysis -> MUST appear only ONCE (from Position)
    pos_paper = Position(
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.0800,
        exit_price=1.0850,
        sl=1.0750,
        tp=1.0850,
        pnl=50.0,
        status="closed",
        is_paper=True,
        analysis_id=ana_ai.id,
        decision_source="ai_confluence",
        opened_at=now - timedelta(hours=3),
        closed_at=now - timedelta(hours=1),
    )
    # Live manual closed position with unknown PnL -> MUST remain None (never fabricated 0.0!)
    pos_live_unknown = Position(
        symbol="GBPUSD",
        direction="sell",
        volume=0.2,
        entry_price=1.2700,
        exit_price=None,
        sl=1.2750,
        pnl=None,
        status="closed",
        is_paper=False,
        decision_source="manual",
        opened_at=now - timedelta(hours=5),
        closed_at=now - timedelta(minutes=30),
    )
    db_session.add_all([pos_paper, pos_live_unknown])
    await db_session.flush()

    ptr_dup = PaperTradeRecord(
        analysis_id=ana_ai.id,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.0800,
        exit_price=1.0850,
        stop_loss=1.0750,
        take_profit=1.0850,
        pnl_pct=1.25,
        status="closed",
        accounting_status="ok",
        decision_source="ai_confluence",
        opened_at=now - timedelta(hours=3),
        closed_at=now - timedelta(hours=1),
    )
    ptr_quant = PaperTradeRecord(
        analysis_id=ana_q.id,
        symbol="=EVIL_XAU",
        direction="sell",
        entry_price=2600.0,
        exit_price=2590.0,
        stop_loss=2615.0,
        take_profit=2590.0,
        pnl_pct=0.67,
        status="closed",
        accounting_status="ok",
        decision_source="quant_ema",
        source_strategy_id="ema_cross_v1",
        opened_at=now - timedelta(hours=2),
        closed_at=now - timedelta(minutes=10),
    )
    ptr_unfilled = PaperTradeRecord(
        analysis_id=ana_unfilled.id,
        symbol="USDJPY",
        direction="buy",
        entry_price=150.0,
        stop_loss=149.0,
        take_profit=152.0,
        status="closed",
        accounting_status="not_filled",
        opened_at=now - timedelta(hours=4),
        closed_at=now - timedelta(hours=2),
    )
    db_session.add_all([ptr_dup, ptr_quant, ptr_unfilled])
    await db_session.flush()

    refl = DecisionReflection(
        analysis_id=ana_ai.id,
        symbol="EURUSD",
        decision="buy",
        confidence=82.0,
        rationale_summary="Clean London sweep",
    )
    out_q = TradeOutcome(
        analysis_id=ana_q.id,
        symbol="XAUUSD",
        direction="sell",
        pnl_usd=112.5,
        exit_reason="take_profit",
        holding_hours=1.83,
    )
    db_session.add_all([refl, out_q])
    await db_session.flush()

    all_hist = await TerminalWorkspaceService.get_trade_history(session_factory=tx_opener)
    # Must contain 3 unique trades (not ptr_dup, not ptr_unfilled)
    assert all_hist["total"] == 3
    by_sym = {row["symbol"]: row for row in all_hist["items"]}
    assert by_sym["GBPUSD"]["pnl_usd"] is None
    assert by_sym["GBPUSD"]["source_category"] == "manual"
    assert by_sym["EURUSD"]["reflection_id"] == refl.id
    assert by_sym["=EVIL_XAU"]["source_category"] == "quant"

    live_only = await TerminalWorkspaceService.get_trade_history(mode="live", session_factory=tx_opener)
    assert live_only["total"] == 1 and live_only["items"][0]["symbol"] == "GBPUSD"

    quant_only = await TerminalWorkspaceService.get_trade_history(
        source="quant", strategy_id="ema_cross", session_factory=tx_opener
    )
    assert quant_only["total"] == 1

    csv_text = await TerminalWorkspaceService.export_trade_history_csv(session_factory=tx_opener)
    assert "'=EVIL_XAU" in csv_text


@pytest.mark.asyncio
async def test_fase4a_edge_branches_full_coverage(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover remaining edge branches across pending orders, repo, monitor hook, preview & trade history."""
    monkeypatch.setenv("MONIKA_ORDER_SIGNING_SECRET", "fase4-edge-secret")
    ana = await _seed_healthy_market_db(db_session, "EURUSD", entry_price=1.0850)
    tx_opener = _make_tx_opener(db_session)
    now = datetime.now(timezone.utc)

    # 1. Monitor hook: 0 pending -> empty bars -> real bar fill
    assert (await paper_trade_monitor.evaluate_manual_paper_pending_orders(db_session))["evaluated"] == 0
    store = SqlAlchemyTerminalStoreRepository()
    created_mon = await store.create_manual_pending_order(
        symbol="EURUSD",
        order_type="LIMIT",
        direction="buy",
        trigger_price=1.0845,
        volume=0.1,
        stop_loss=1.0790,
        ticket=910001,
        is_paper=True,
        tx=db_session,
    )
    assert await store.get_pending_order(created_mon["id"], tx_opener=tx_opener) is not None
    assert await store.get_pending_order(created_mon["client_order_id"], tx_opener=tx_opener) is not None
    assert await store.get_pending_order("does-not-exist", tx=db_session) is None

    # Zero look-ahead: seeded bar at now-5m must NOT fill an order created at now; add a post-creation bar.
    fill_ts = datetime.now(timezone.utc)
    db_session.add(
        PriceOHLCV(
            symbol="EURUSD",
            timeframe="M15",
            timestamp=fill_ts,
            canonical_timestamp=fill_ts,
            open=1.0850,
            high=1.0861,
            low=1.0839,
            close=1.0850,
            volume=1000.0,
        )
    )
    await db_session.flush()
    mon_res = await paper_trade_monitor.evaluate_manual_paper_pending_orders(db_session)
    assert mon_res["filled_count"] == 1
    await store.create_manual_pending_order(
        symbol="GBPUSD",
        order_type="STOP",
        direction="sell",
        trigger_price=1.2500,
        volume=0.1,
        stop_loss=1.2560,
        ticket=910002,
        is_paper=True,
        tx=db_session,
    )
    mon_no_bars = await paper_trade_monitor.evaluate_manual_paper_pending_orders(db_session)
    assert mon_no_bars["evaluated"] == 1 and mon_no_bars["filled_count"] == 0

    # 2. TerminalStoreRepository non-matching bar, missing bar, spread, expired cancel, partial updates
    eval_miss = await store.evaluate_paper_pending_orders(
        {"GBPUSD": {"open": 1.2600, "high": 1.2620, "low": 1.2580, "close": 1.2590, "spread": 0.0002}},
        tx_opener=tx_opener,
    )
    assert eval_miss["evaluated"] == 1 and eval_miss["filled_count"] == 0
    assert (await store.evaluate_paper_pending_orders({}, tx=db_session))["evaluated"] == 1

    all_pend = await store.list_active_pending_orders(tx=db_session)
    assert len(all_pend) == 1
    upd_min = await store.update_pending_order(
        910002,
        expiration_utc=now + timedelta(hours=4),
        tx_opener=tx_opener,
    )
    assert upd_min is not None and upd_min["expiration_utc"] is not None
    assert await store.update_pending_order("missing-id", tx=db_session) is None

    exp_cancel = await store.cancel_pending_order(910002, expired=True, tx_opener=tx_opener)
    assert exp_cancel is not None and exp_cancel["status"] == "expired"
    assert await store.cancel_pending_order(910002, tx=db_session) is None

    # Chart drawing no-TF filter & empty optional update args
    cd = await store.create_chart_drawing(
        symbol="EURUSD",
        timeframe="M15",
        drawing_type="ray",
        points=[{"time": 1700000000, "price": 1.09}],
        tx_opener=tx_opener,
    )
    assert len(await store.list_chart_drawings("EURUSD", tx=db_session)) >= 1
    assert await store.update_chart_drawing(str(cd["id"]), tx=db_session) is not None

    # Closed trade history Position-linked TradeOutcome & DecisionReflection + naive/Z date filters
    pos_with_outcome = Position(
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.0800,
        exit_price=1.0840,
        sl=1.0750,
        tp=1.0850,
        pnl=None,
        status="closed",
        is_paper=False,
        decision_source="manual",
        opened_at=now - timedelta(hours=4),
        closed_at=now - timedelta(hours=1),
    )
    db_session.add(pos_with_outcome)
    await db_session.flush()
    db_session.add_all(
        [
            TradeOutcome(
                position_id=pos_with_outcome.id,
                symbol="EURUSD",
                direction="buy",
                pnl_usd=40.0,
                exit_reason="manual_close",
                holding_hours=3.0,
            ),
            DecisionReflection(
                position_id=pos_with_outcome.id,
                symbol="EURUSD",
                decision="buy",
                confidence=80.0,
            ),
        ]
    )
    await db_session.flush()
    hist_dates = await TerminalWorkspaceService.get_trade_history(
        date_from=(now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        date_to=(now + timedelta(hours=1)).replace(tzinfo=None).isoformat(),
        session_factory=tx_opener,
    )
    assert hist_dates["total"] >= 1
    hist_future = await TerminalWorkspaceService.get_trade_history(
        date_from=(now + timedelta(days=2)).isoformat(),
        session_factory=tx_opener,
    )
    assert hist_future["total"] == 0
    hist_past = await TerminalWorkspaceService.get_trade_history(
        date_to=(now - timedelta(days=5)).isoformat(),
        session_factory=tx_opener,
    )
    assert hist_past["total"] == 0

    # 3. Preview + TradingService edge paths (quote errors, market expiration, exclude_order_id, fallback resolve)
    err_broker = SimpleNamespace(
        get_current_price=AsyncMock(side_effect=RuntimeError("quote down")),
        get_account_info=AsyncMock(side_effect=RuntimeError("equity down")),
    )
    non_map_broker = SimpleNamespace(get_current_price=lambda _sym: ["not-a-dict"])
    no_quote_broker = SimpleNamespace()
    future_iso = (now + timedelta(hours=4)).isoformat()

    assert await tsp_mod._fetch_quote_best_effort(err_broker, "EURUSD") is None
    assert await tsp_mod._fetch_quote_best_effort(non_map_broker, "EURUSD") is None
    assert (
        await tsp_mod._resolve_account_equity(
            True, SimpleNamespace(settings={"paper_trading": {"initial_balance": "bad"}}), None
        )
        is None
    )
    assert await tsp_mod._resolve_account_equity(False, SimpleNamespace(settings={}), err_broker) is None

    approved_gate = SimpleNamespace(
        settings={"paper_trading": {"initial_balance": 10000.0}},
        evaluate_proposal=AsyncMock(return_value=SimpleNamespace(approved=True, rejection_reasons=[])),
    )
    prev_market_exp = await TradingService.preview_manual_order(
        db_session,
        "EURUSD",
        "BUY",
        0.1,
        1.0850,
        stop_loss=1.0800,
        broker_adapter=no_quote_broker,
        risk_gate=approved_gate,
        order_type="market",
        expiration_utc=future_iso,
        exclude_order_id="ord-1",
    )
    assert prev_market_exp.expiration_utc is not None

    prev_bad_geom = await TradingService.preview_manual_order(
        db_session,
        "EURUSD",
        "BUY",
        0.1,
        1.0850,
        stop_loss=1.0950,
        broker_adapter=err_broker,
        risk_gate=approved_gate,
        order_type="buy_limit",
    )
    assert prev_bad_geom.risk_gate_allowed is False and "geometry" in prev_bad_geom.risk_gate_reason.lower()

    await TradingService.preview_manual_order(
        db_session,
        "EURUSD",
        "BUY",
        0.1,
        1.0850,
        stop_loss=1.0800,
        broker_adapter=non_map_broker,
        risk_gate=approved_gate,
        order_type="buy_limit",
    )

    # Token invalid + bad expiration_utc parse branch in TradingService.submit_order
    bad_tok_res = await TradingService.submit_order(
        db_session,
        "EURUSD",
        "BUY",
        0.1,
        1.0850,
        stop_loss=1.0800,
        preview_token="deadbeef",
        token_expires_at=now.timestamp() + 60,
        order_type="buy_limit",
        expiration_utc="not-a-timestamp",
        risk_gate=approved_gate,
    )
    assert bad_tok_res.success is False and "token" in (bad_tok_res.error_message or "").lower()

    # Market BUY/SELL open TP + risk_gate=None fallback + risk_gate error
    monkeypatch.setattr(
        "monika.core.container.resolve_shared_risk_gate",
        lambda **_kw: None,
    )
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {})
    gate_err_res = await TradingService.submit_order(
        db_session,
        "EURUSD",
        "SELL",
        0.1,
        1.0850,
        stop_loss=1.0900,
        take_profit=None,
        is_paper=True,
        risk_gate=None,
    )
    assert gate_err_res.success is False

    pend_none_gate = await tsp_mod._evaluate_pending_risk_gate(
        session=db_session,
        sym="EURUSD",
        act="BUY",
        trigger_price=1.0850,
        stop_loss=1.0800,
        take_profit=None,
        volume=0.1,
        is_paper=True,
        risk_gate=None,
        broker_adapter=None,
        latest_analysis=None,
    )
    assert pend_none_gate[0] is False

    # 4. Pending order live broker error / submit_order fallback / modify&cancel fail paths
    bad_geom_sub = await submit_manual_pending_order(
        session=db_session,
        sym="EURUSD",
        act="BUY",
        norm_otype="buy_limit",
        volume=0.1,
        trigger_price=1.0850,
        stop_loss=1.0950,
        take_profit=None,
        expiration_utc=None,
        is_paper=True,
        actor="op",
        broker_adapter=None,
        risk_gate=approved_gate,
        latest_analysis=ana,
        next_ticket_fn=lambda: 910099,
    )
    assert bad_geom_sub.success is False

    boom_gate = SimpleNamespace(
        settings={"paper_trading": {"initial_balance": 10000.0}},
        evaluate_proposal=AsyncMock(side_effect=RuntimeError("boom gate")),
    )
    assert (
        await submit_manual_pending_order(
            session=db_session,
            sym="EURUSD",
            act="BUY",
            norm_otype="buy_limit",
            volume=0.1,
            trigger_price=1.0800,
            stop_loss=1.0750,
            take_profit=None,
            expiration_utc=None,
            is_paper=True,
            actor="op",
            broker_adapter=None,
            risk_gate=boom_gate,
            latest_analysis=ana,
            next_ticket_fn=lambda: 910100,
        )
    ).success is False

    for bad_broker in (
        SimpleNamespace(place_order=AsyncMock(return_value=None)),
        SimpleNamespace(place_order=AsyncMock(return_value={"success": False, "message": "rej dict"})),
        SimpleNamespace(place_order=AsyncMock(return_value={"success": True})),  # missing ticket
        SimpleNamespace(place_order=AsyncMock(return_value=SimpleNamespace(success=False, comment="obj err"))),
        SimpleNamespace(place_order=AsyncMock(return_value=SimpleNamespace(success=True, retcode=10009))),  # no ticket
        SimpleNamespace(place_order=AsyncMock(side_effect=RuntimeError("socket boom"))),
        SimpleNamespace(submit_order=AsyncMock(return_value=SimpleNamespace(retcode=10009, order=910222))),
    ):
        r = await submit_manual_pending_order(
            session=db_session,
            sym="EURUSD",
            act="BUY",
            norm_otype="buy_limit",
            volume=0.1,
            trigger_price=1.0800,
            stop_loss=1.0750,
            take_profit=1.0900,
            expiration_utc=None,
            is_paper=False,
            actor="admin",
            broker_adapter=bad_broker,
            risk_gate=approved_gate,
            latest_analysis=ana,
            next_ticket_fn=lambda: 1,
        )
        expected_ok = hasattr(bad_broker, "submit_order")
        assert r.success is expected_ok

    # Live modify/cancel failure branches
    fail_broker = SimpleNamespace(
        modify_pending_order=AsyncMock(return_value={"success": False, "error": "bad mod"}),
        cancel_order=AsyncMock(return_value={"success": False, "error": "bad cxl"}),
    )
    assert (
        await modify_pending_order(
            session=db_session,
            ticket_or_id=910222,
            trigger_price=1.0795,
            broker_adapter=fail_broker,
            risk_gate=approved_gate,
            latest_analysis=ana,
        )
    )[0] == 400
    assert (await cancel_pending_order(session=db_session, ticket_or_id=910222, broker_adapter=fail_broker))[0] == 400
    fail_bool_broker = SimpleNamespace(cancel_order=AsyncMock(return_value=False))
    assert (await cancel_pending_order(session=db_session, ticket_or_id=910222, broker_adapter=fail_bool_broker))[
        0
    ] == 400

    # MT5 _pending_ops order_send None & rejected retcode
    fake_mt5 = MagicMock()
    fake_mt5.TRADE_ACTION_MODIFY = 7
    fake_mt5.TRADE_RETCODE_DONE = 10009
    fake_mt5.TRADE_RETCODE_PLACED = 10008
    fake_mt5.TRADE_RETCODE_NO_CHANGES = 10025
    fake_mt5.orders_get.return_value = [SimpleNamespace(symbol="EURUSD", price_open=1.08, sl=1.075, tp=1.09, magic=1)]
    fake_mt5.symbol_info.return_value = SimpleNamespace(trade_tick_size=0.00001, digits=5)
    fake_mt5.order_send.return_value = None
    fake_mt5.last_error.return_value = (-1, "timeout")
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(__import__("sys").modules, "MetaTrader5", fake_mt5)
        assert _pending_ops._modify_pending_order(123, price=1.08)["success"] is False
        fake_mt5.order_send.return_value = SimpleNamespace(retcode=10016, comment="Invalid stops")
        assert _pending_ops._modify_pending_order(123, price=1.08)["retcode"] == 10016

    # Final 100% branch closure for TradingService, preview, pending, repo, and MT5 _pending_ops
    assert (
        await TradingService.submit_order(
            db_session,
            "EURUSD",
            "BUY",
            0.1,
            1.0850,
            stop_loss=1.0800,
            preview_token="deadbeef",
            token_expires_at=now.timestamp() + 60,
            order_type="buy_limit",
            expiration_utc="   ",
            risk_gate=approved_gate,
        )
    ).success is False
    assert await tsp_mod._resolve_account_equity(True, SimpleNamespace(settings={"paper_trading": {}}), None) is None
    assert (
        await tsp_mod._resolve_account_equity(
            True, SimpleNamespace(settings={"paper_trading": {"initial_balance": -50.0}}), None
        )
    ) is None
    assert (
        await tsp_mod._resolve_account_equity(
            False,
            SimpleNamespace(settings={}),
            SimpleNamespace(get_account_info=AsyncMock(return_value={"equity": 0.0})),
        )
    ) is None
    await TradingService.preview_manual_order(
        db_session,
        "EURUSD",
        "BUY",
        0.1,
        1.0850,
        stop_loss=1.0800,
        broker_adapter=no_quote_broker,
        risk_gate=approved_gate,
        order_type="buy_limit",
    )
    ok_map_broker = SimpleNamespace(cancel_order=AsyncMock(return_value={"success": True}))
    assert (await cancel_pending_order(session=db_session, ticket_or_id=910222, broker_adapter=ok_map_broker))[0] == 200

    await store.create_manual_pending_order(
        symbol="GBPUSD",
        order_type="BUY_LIMIT",
        direction="BUY",
        trigger_price=1.2400,
        volume=0.1,
        stop_loss=1.2350,
        ticket=910333,
        is_paper=True,
        tx_opener=tx_opener,
    )
    await store.update_pending_order(910333, trigger_price=1.2410, tx=db_session)
    db_session.add(
        Position(
            symbol="AUDUSD",
            direction="buy",
            volume=0.1,
            entry_price=0.65,
            status="closed",
            is_paper=True,
            analysis_id=None,
            opened_at=now,
            closed_at=None,
        )
    )
    await db_session.flush()
    assert (await store.list_closed_trade_history(symbol="XRPUSD", tx=db_session))[1] == 0
    assert (await store.list_closed_trade_history(strategy_id="no_match", tx=db_session))[1] == 0

    from monika.domain.entities.order_status import OrderStatus
    from monika.infrastructure.database.models import Order
    from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository

    db_session.add_all(
        [
            Order(
                id="ord_partial_cov_1",
                client_order_id="cid_partial_cov_1",
                symbol="NZDUSD",
                order_type="MARKET",
                direction="BUY",
                requested_price=1.2500,
                slippage_pips=0.0,
                requested_volume=0.1,
                filled_volume=0.05,
                status=OrderStatus.PARTIALLY_FILLED,
                replay_policy="never",
                is_paper=True,
                created_at=now,
                updated_at=now,
            ),
            Order(
                id="ord_pending_sub_cov_1",
                client_order_id="cid_pending_sub_cov_1",
                symbol="USDCAD",
                order_type="BUY_LIMIT",
                direction="BUY",
                requested_price=1.2400,
                stop_loss=1.2350,
                slippage_pips=0.0,
                requested_volume=0.1,
                filled_volume=0.0,
                status=OrderStatus.PENDING_SUBMIT,
                replay_policy="never",
                is_paper=True,
                created_at=now,
                updated_at=now,
            ),
        ]
    )
    await db_session.flush()
    snap = await SqlAlchemyRiskRepository(db_session).get_active_exposure_snapshot(
        symbol="GBPUSD",
        is_paper=True,
        pair_group_id=None,
        session=db_session,
    )
    assert "ord_partial_cov_1" in snap["pending_order_ids"]
    assert any(h.get("symbol") == "USDCAD" for h in snap["pending_heat_orders"])
