"""
Wave 4 RiskRepository, SystemConfig, PositionRepository, PatternSimilarity, PaperTrade, and UoW hardening tests.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.domain.entities.order_status import OrderStatus
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.database.models import (
    AssetAnalysis,
    Base,
    MarketChronicle,
    Order,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
)
from monika.infrastructure.database.repositories.paper_trade_repository import SqlAlchemyPaperTradeRepository
from monika.infrastructure.database.repositories.pattern_similarity_repository import (
    SqlAlchemyPatternSimilarityRepository,
)
from monika.infrastructure.database.repositories.position_repository import PositionRepository
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository


@pytest.fixture
async def repo_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_paper_exposure_dedup_only_on_non_null_analysis_id(repo_session: AsyncSession):
    analysis = AssetAnalysis(symbol="XAUUSD", generated_at=datetime.now(timezone.utc), decision="buy", confidence=0.8)
    repo_session.add(analysis)
    await repo_session.flush()

    # Duplicate discretionary execution (same non-null analysis_id) -> should collapse to 1
    p_dup = PaperTradeRecord(
        symbol="XAUUSD",
        direction="buy",
        entry_price=2600.0,
        stop_loss=2580.0,
        take_profit=2640.0,
        analysis_id=analysis.id,
    )
    pos_dup = Position(
        symbol="XAUUSD",
        direction="buy",
        volume=0.1,
        entry_price=2600.0,
        is_paper=True,
        status="open",
        analysis_id=analysis.id,
    )
    # Null analysis_id quant trades -> must NEVER collapse with each other
    p_quant = PaperTradeRecord(
        symbol="EURUSD", direction="sell", entry_price=1.1, stop_loss=1.11, take_profit=1.08, analysis_id=None
    )
    pos_quant = Position(
        symbol="EURUSD", direction="sell", volume=0.2, entry_price=1.1, is_paper=True, status="open", analysis_id=None
    )
    repo_session.add_all([p_dup, pos_dup, p_quant, pos_quant])
    await repo_session.flush()

    repo = SqlAlchemyRiskRepository(repo_session)
    exposures = await repo.get_open_exposure_positions(is_paper=True, session=repo_session)
    symbols = [e["symbol"] for e in exposures]
    assert symbols.count("XAUUSD") == 1
    assert symbols.count("EURUSD") == 2


@pytest.mark.asyncio
async def test_unpause_preserves_kill_switch_unless_explicitly_requested(repo_session: AsyncSession):
    await SystemConfig.upsert(repo_session, key="kill_switch", value="true")
    await SystemConfig.upsert(repo_session, key="trading_paused", value="true")
    await SystemConfig.upsert(repo_session, key="manual_trading_paused", value="true:halt")
    await repo_session.flush()

    repo = SqlAlchemyRiskRepository(repo_session)
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)

    # Default unpause MUST NOT clear kill_switch
    await repo.set_trading_paused(paused=False, today_start=today, session=repo_session)
    ks = (await repo_session.execute(select(SystemConfig).where(SystemConfig.key == "kill_switch"))).scalar_one()
    tp = (await repo_session.execute(select(SystemConfig).where(SystemConfig.key == "trading_paused"))).scalar_one()
    assert ks.value == "true"
    assert tp.value == "false"

    # Explicit clear_keys with kill_switch IS allowed
    await repo.set_trading_paused(paused=False, today_start=today, clear_keys=("kill_switch",), session=repo_session)
    ks2 = (await repo_session.execute(select(SystemConfig).where(SystemConfig.key == "kill_switch"))).scalar_one()
    assert ks2.value == "false"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_equity", [None, 0.0, -500.0, float("nan")])
async def test_apply_risk_state_pnl_delta_fails_closed_on_bad_equity(repo_session: AsyncSession, bad_equity):
    repo = SqlAlchemyRiskRepository(repo_session)
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)

    res = await repo.apply_risk_state_pnl_delta(
        pnl_delta=-25.0,
        equity=bad_equity,
        max_daily_drawdown_pct=3.0,
        today_start=today,
        session=repo_session,
    )
    assert res["drawdown_pct"] is None
    assert res["newly_paused"] is True

    latest = await repo.get_latest_risk_state(session=repo_session)
    assert latest is not None
    assert latest["trading_paused"] is True
    assert "circuit_breaker_active" not in latest
    assert "active_positions_count" not in latest
    assert "loss_streak_count" not in latest

    # RiskGate.update_risk_state log formatting must handle drawdown_pct=None cleanly
    gate = RiskGate(settings={"trading": {"risk": {"max_daily_drawdown_pct": 3.0}}})
    await gate.update_risk_state(repo_session, pnl_delta=-10.0, equity=bad_equity)


@pytest.mark.asyncio
async def test_macro_regime_missing_dxy_fails_closed_vs_exempt(repo_session: AsyncSession):
    repo = SqlAlchemyRiskRepository(repo_session)
    now = datetime.now(timezone.utc)
    macro_inputs = await repo.get_macro_regime_inputs(eod_cutoff=now, session=repo_session)
    assert macro_inputs["dxy_val"] is None

    gate = RiskGate(settings={"trading": {"risk": {}}})
    allowed_non_exempt, reason = await gate._check_macro_regime(repo_session, "XAUUSD", "buy", as_of=now)
    assert allowed_non_exempt is False
    assert "DXY" in reason

    allowed_exempt, exempt_reason = await gate._check_macro_regime(
        repo_session,
        "XAUUSD",
        "buy",
        proposal={"source_strategy_id": "asia_brk_metals"},
        as_of=now,
    )
    assert allowed_exempt is True
    assert "exempt" in exempt_reason.lower()


@pytest.mark.asyncio
async def test_paper_drawdown_snapshot_batch_prices_and_anchor(repo_session: AsyncSession):
    now = datetime.now(timezone.utc)
    analysis = AssetAnalysis(
        symbol="XAUUSD", generated_at=now - timedelta(hours=2), decision="buy", confidence=0.85, stop_loss=2585.0
    )
    repo_session.add(analysis)
    await repo_session.flush()

    paper = PaperTradeRecord(
        symbol="XAUUSD",
        direction="buy",
        entry_price=2600.0,
        stop_loss=2590.0,
        take_profit=2630.0,
        initial_stop_loss=None,
        analysis_id=analysis.id,
        opened_at=now - timedelta(hours=1),
    )
    bar_h1 = PriceOHLCV(
        symbol="XAUUSD",
        timeframe="H1",
        timestamp=now - timedelta(minutes=30),
        open=2601,
        high=2605,
        low=2600,
        close=2604.0,
        volume=100,
    )
    bar_m15 = PriceOHLCV(
        symbol="XAUUSD",
        timeframe="M15",
        timestamp=now - timedelta(minutes=5),
        open=2604,
        high=2607,
        low=2603,
        close=2606.5,
        volume=50,
    )
    repo_session.add_all([paper, bar_h1, bar_m15])
    await repo_session.flush()

    repo = SqlAlchemyRiskRepository(repo_session)
    snap = await repo.get_paper_drawdown_snapshot(
        week_start=now - timedelta(days=7),
        today_start=now.replace(hour=0, minute=0, second=0, microsecond=0),
        now=now,
        session=repo_session,
    )
    assert len(snap["open_papers"]) == 1
    assert snap["open_papers"][0]["last_db_price"] == pytest.approx(2606.5)
    assert snap["open_papers"][0]["initial_stop_loss"] == pytest.approx(2585.0)


@pytest.mark.asyncio
async def test_other_repositories_hardening(repo_session: AsyncSession):
    now = datetime.now(timezone.utc)

    # 1. PositionRepository: PARTIALLY_FILLED in active orders + created_at.desc() ordering
    a1 = AssetAnalysis(symbol="EURUSD", generated_at=now - timedelta(hours=2), decision="buy", confidence=0.7)
    a2 = AssetAnalysis(symbol="GBPUSD", generated_at=now - timedelta(hours=1), decision="sell", confidence=0.7)
    repo_session.add_all([a1, a2])
    await repo_session.flush()

    o_old = Order(
        id="zzz_older_uuid",
        symbol="EURUSD",
        order_type="MARKET",
        direction="BUY",
        requested_price=1.08,
        requested_volume=0.1,
        status=OrderStatus.PARTIALLY_FILLED,
        is_paper=True,
        analysis_id=a1.id,
        created_at=now - timedelta(minutes=30),
    )
    o_new = Order(
        id="aaa_newer_uuid",
        symbol="GBPUSD",
        order_type="MARKET",
        direction="SELL",
        requested_price=1.27,
        requested_volume=0.1,
        status=OrderStatus.SUBMITTED,
        is_paper=True,
        analysis_id=a2.id,
        created_at=now - timedelta(minutes=5),
    )
    repo_session.add_all([o_old, o_new])
    await repo_session.flush()

    pos_repo = PositionRepository(repo_session)
    active = await pos_repo.get_active_orders()
    assert {o.id for o in active} == {"zzz_older_uuid", "aaa_newer_uuid"}
    recent_aids = await pos_repo.get_recent_order_executed_analysis_ids(limit=10)
    assert list(recent_aids)[:2] == [a2.id, a1.id]

    # 2. PatternSimilarityRepository: look-ahead until guard + severity semantic ordering
    t_past = now - timedelta(days=5)
    t_future = now + timedelta(days=5)
    repo_session.add_all(
        [
            PriceOHLCV(
                symbol="EURUSD", timeframe="D1", timestamp=t_past, open=1.0, high=1.1, low=0.9, close=1.05, volume=10
            ),
            PriceOHLCV(
                symbol="EURUSD", timeframe="D1", timestamp=t_future, open=1.2, high=1.3, low=1.1, close=1.25, volume=10
            ),
            MarketChronicle(
                event_date=now,
                category="macro",
                headline="med",
                narrative="...",
                currencies_affected="USD",
                severity="medium",
            ),
            MarketChronicle(
                event_date=now,
                category="macro",
                headline="crit",
                narrative="...",
                currencies_affected="USD",
                severity="critical",
            ),
            MarketChronicle(
                event_date=now,
                category="macro",
                headline="high",
                narrative="...",
                currencies_affected="USD",
                severity="high",
            ),
        ]
    )
    await repo_session.flush()

    pat_repo = SqlAlchemyPatternSimilarityRepository(repo_session)
    bars = await pat_repo.get_ohlcv_bars("EURUSD", "D1", until=now, lookback_years=1.0, session=repo_session)
    assert len(bars) == 1
    assert bars[0]["close"] == pytest.approx(1.05)

    chrons = await pat_repo.get_market_chronicles(
        now - timedelta(days=1), now + timedelta(days=1), limit=3, session=repo_session
    )
    assert [c["severity"] for c in chrons] == ["critical", "high", "medium"]

    # 3. PaperTradeRepository persists initial_stop_loss & initial_risk_pct
    pt_repo = SqlAlchemyPaperTradeRepository(repo_session)
    rec = await pt_repo.create_record(
        symbol="USDJPY", direction="BUY", entry_price=150.0, stop_loss=149.0, take_profit=152.0, risk_pct=1.25
    )
    assert rec.initial_stop_loss == pytest.approx(149.0)
    assert rec.initial_risk_pct == pytest.approx(1.25)

    # 4. SystemConfig.upsert handles unknown dialect without pg_insert
    mock_sess = MagicMock()
    mock_sess.bind = None
    mock_sess.get_bind = MagicMock(return_value=None)
    mock_res = MagicMock()
    mock_res.scalar_one_or_none.return_value = None
    mock_sess.execute = AsyncMock(return_value=mock_res)
    cfg = await SystemConfig.upsert(mock_sess, key="k_unknown", value="v1")
    assert cfg.key == "k_unknown"
    assert cfg.value == "v1"
    mock_sess.add.assert_called_once()
