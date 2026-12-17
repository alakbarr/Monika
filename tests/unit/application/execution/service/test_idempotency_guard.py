"""
Tests for PR-15: IdempotencyGuard & Order-Position Deduplication Engine.
Verifies deterministic key generation, lock acquisition, concurrent duplicate blocking,
broker position reconciliation, and real ExecutionService + RiskGate + SQLite integration.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from monika.application.execution.execution_service import ExecutionService
from monika.core.primitives import clock
from monika.domain.risk.trade_proposal import TradeProposal
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.brokers.idempotency_guard import (
    IdempotencyGuard,
    IdempotencyState,
)
from monika.infrastructure.database import db as database_db
from monika.infrastructure.database.models import (
    AssetAnalysis,
    DXYData,
    IdempotencyInFlight,
    NewsItem,
    Order,
    Position,
    PriceOHLCV,
    TechnicalIndicator,
    TreasuryYield,
)


@pytest.fixture
def bound_db_session(db_session, monkeypatch: pytest.MonkeyPatch):
    """Bind database_db.get_session to yield the active test SQLite db_session without closing it."""

    @asynccontextmanager
    async def _session_ctx(*_args, **_kwargs):
        yield db_session

    monkeypatch.setattr(database_db, "get_session", _session_ctx)
    return db_session


@pytest.fixture(autouse=True)
def _freeze_weekday_market_clock():
    """Keep RiskGate weekday/session guards deterministic even when CI runs on weekends."""
    with clock.simulated_clock(datetime(2026, 6, 3, 14, 0, tzinfo=UTC)):
        yield


async def _seed_real_risk_context(session, symbol: str = "EURUSD") -> AssetAnalysis:
    now = clock.now()
    for tf in ("M15", "H1", "H4", "D1"):
        session.add(
            PriceOHLCV(
                symbol=symbol,
                timeframe=tf,
                timestamp=now,
                open=1.0840,
                high=1.0860,
                low=1.0830,
                close=1.0850,
                volume=1000.0,
            )
        )
    for tf in ("H1", "H4", "D1"):
        session.add(
            TechnicalIndicator(
                symbol=symbol,
                timeframe=tf,
                timestamp=now,
                indicator_name="RSI_14",
                value_json='{"value": 55.0}',
            )
        )
    session.add(
        NewsItem(
            source="test_feed",
            title="Market steady",
            url="https://example.invalid/news/1",
            currency_tags="USD,EUR",
            fetched_at=now,
            impact="LOW",
        )
    )
    eod_prev = now - timedelta(days=1)
    session.add(DXYData(date=eod_prev, close=104.0))
    session.add(TreasuryYield(tenor="10Y_REAL", yield_percent=1.8, date=eod_prev))
    analysis = AssetAnalysis(
        symbol=symbol,
        decision="buy",
        confidence=0.85,
        confluence_score=16,
        priced_in_score=2,
        decision_source="llm",
        stop_loss=1.0820,
        take_profit=1.0910,
        price_at_analysis=1.0850,
        generated_at=now,
    )
    session.add(analysis)
    await session.commit()
    return analysis


@pytest.mark.asyncio
async def test_idempotency_key_generation():
    k1 = IdempotencyGuard.generate_key("EURUSD", "BUY", 1.0850, proposal_id="prop-123")
    k2 = IdempotencyGuard.generate_key("EURUSD", "BUY", 1.0850, proposal_id="prop-123")
    k3 = IdempotencyGuard.generate_key("EURUSD", "SELL", 1.0850, proposal_id="prop-123")

    assert k1 == k2
    assert k1 != k3
    assert len(k1) == 24


@pytest.mark.asyncio
async def test_acquire_and_duplicate_block(bound_db_session):
    guard = IdempotencyGuard()
    key = "test_key_01"

    ok1, reason1 = await guard.acquire_lock(key, "EURUSD", "BUY", ttl_seconds=60.0)
    assert ok1 is True
    assert reason1 is None

    ok2, reason2 = await guard.acquire_lock(key, "EURUSD", "BUY", ttl_seconds=60.0)
    assert ok2 is False
    assert reason2 is not None
    assert "already IN_FLIGHT" in reason2

    row = (
        await bound_db_session.execute(select(IdempotencyInFlight).where(IdempotencyInFlight.idempotency_key == key))
    ).scalar_one()
    assert row.status == IdempotencyState.IN_FLIGHT.value


@pytest.mark.asyncio
async def test_completed_order_blocks_duplicate(bound_db_session):
    guard = IdempotencyGuard()
    key = "test_key_02"

    await guard.acquire_lock(key, "USDJPY", "SELL")
    await guard.mark_completed(key, ticket=987654)

    ok, reason = await guard.acquire_lock(key, "USDJPY", "SELL")
    assert ok is False
    assert reason is not None
    assert "already COMPLETED" in reason
    assert "987654" in reason


@pytest.mark.asyncio
async def test_release_lock_allows_reacquire(bound_db_session):
    guard = IdempotencyGuard()
    key = "test_key_03"

    await guard.acquire_lock(key, "XAUUSD", "BUY")
    await guard.release_lock(key)

    ok, reason = await guard.acquire_lock(key, "XAUUSD", "BUY")
    assert ok is True
    assert reason is None


@pytest.mark.asyncio
async def test_reconcile_with_broker_matches_ticket(bound_db_session):
    guard = IdempotencyGuard()
    key = "test_key_04"

    await guard.acquire_lock(key, "GBPUSD", "BUY", metadata={"ticket": 112233})

    open_positions = [{"ticket": 112233, "symbol": "GBPUSD"}]
    matched = await guard.reconcile_with_broker(open_positions)
    assert matched == 1

    rec = guard._records.get(key)
    assert rec is not None
    assert rec.state == IdempotencyState.COMPLETED
    assert rec.ticket == 112233


@pytest.mark.asyncio
async def test_execute_proposal_duplicate_blocked(bound_db_session):
    """Execute a real TradeProposal through ExecutionService, RiskGate, SimulatedBrokerAdapter, and SQLite."""
    analysis = await _seed_real_risk_context(bound_db_session, symbol="EURUSD")

    adapter = SimulatedBrokerAdapter(initial_balance=10000.0)
    adapter.set_tick("EURUSD", bid=1.0849, ask=1.0850)

    settings = {
        "paper_trading": {"enabled": True, "initial_balance": 10000.0},
        "trading": {
            "paper_trading": {"enabled": True},
            "risk": {
                "max_concurrent_positions": 5,
                "max_daily_drawdown_pct": 10.0,
                "max_daily_trades": 20,
                "min_rr_ratio": 1.5,
                "news_window_minutes": 0,
                "max_spread_pips": 5.0,
            },
        },
        "execution": {"max_spread_multiplier": {"EURUSD": 10.0}},
    }
    service = ExecutionService(
        settings=settings,
        mt5_client=adapter,
        broker_adapter=adapter,
        dry_run=True,
    )
    service.idempotency_guard = IdempotencyGuard()

    prop = TradeProposal(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.0850,
        stop_loss=1.0820,
        take_profit=1.0910,
        lot_size=0.1,
        proposal_id="same-uuid-1",
        account_equity=10000.0,
        confluence_score=8.0,
        confidence_override=0.85,
        metadata={"analysis_id": analysis.id},
        analysis=analysis,
    )

    res1 = await service.execute_proposal(bound_db_session, prop)
    assert res1.risk_approved is True, f"Rejected: {res1.risk_rejection_reasons}"
    assert res1.executed is True
    assert res1.mt5_ticket is not None and res1.mt5_ticket > 0

    orders = (await bound_db_session.execute(select(Order))).scalars().all()
    positions = (await bound_db_session.execute(select(Position))).scalars().all()
    assert len(orders) == 1
    assert len(positions) == 1
    assert positions[0].mt5_ticket == res1.mt5_ticket

    # Second execution with identical proposal is blocked by IdempotencyGuard
    res2 = await service.execute_proposal(bound_db_session, prop)
    assert res2.executed is False
    assert "idempotency_blocked" in res2.risk_checks_failed
    assert len(await adapter.get_positions()) == 1
