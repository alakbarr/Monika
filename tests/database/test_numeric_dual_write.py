"""
Tests for Wave 3 Bidirectional Numeric Dual-Write Engine (42 columns / 8 tables).
"""

from datetime import datetime, timezone
from decimal import Decimal
import math

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.infrastructure.database.domain_models.numeric_sync import (
    NUMERIC_MIRROR_REGISTRY,
    to_safe_decimal,
)
from monika.infrastructure.database.models import (
    AssetAnalysis,
    Base,
    EquityDrawdownSnapshot,
    Order,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    RiskState,
    Trade,
)
from monika.infrastructure.database.repositories.position_repository import PositionRepository
from monika.infrastructure.database.safe_ops import safe_bulk_upsert, safe_upsert


@pytest.fixture
async def numeric_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


def test_registry_covers_all_42_columns_across_8_tables():
    assert len(NUMERIC_MIRROR_REGISTRY) == 8
    total_pairs = sum(len(specs) for specs in NUMERIC_MIRROR_REGISTRY.values())
    assert total_pairs == 42


@pytest.mark.asyncio
async def test_all_42_dual_write_pairs_insert_and_dirty_sync(numeric_session: AsyncSession):
    now = datetime.now(timezone.utc)

    # 1. trades (5 pairs) - insert via float
    trade = Trade(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.0854321,
        take_profit=1.095,
        stop_loss=1.08,
        volume=0.25,
        status="OPEN",
        pnl=125.5,
        created_at=now,
    )
    # 2. price_ohlcv (5 pairs) - insert via widened volume + float OHLC
    bar = PriceOHLCV(
        symbol="XAUUSD",
        timeframe="H1",
        timestamp=now,
        open=2600.125,
        high=2610.5,
        low=2595.25,
        close=2608.75,
        volume=5_000_000_000_000.5,
    )
    # 3. asset_analysis (5 pairs)
    analysis = AssetAnalysis(
        symbol="XAUUSD",
        generated_at=now,
        decision="buy",
        confidence=0.875,
        stop_loss=2590.0,
        take_profit=2640.0,
        invalidation_price=2585.5,
        risk_multiplier=1.25,
    )
    # 4. orders (5 pairs)
    order = Order(
        symbol="XAUUSD",
        order_type="MARKET",
        direction="BUY",
        requested_price=2608.0,
        executed_price=2608.25,
        slippage_pips=12345.6789,
        requested_volume=0.5,
        filled_volume=0.25,
        status="PARTIALLY_FILLED",
        is_paper=True,
    )
    # 5. positions (7 pairs)
    pos = Position(
        symbol="GBPUSD",
        direction="buy",
        volume=0.4,
        initial_volume=0.5,
        entry_price=1.275,
        sl=1.27,
        tp=1.29,
        pnl=42.125,
        slippage_pips=-12.3456,
        is_paper=True,
        status="open",
    )
    # 6. paper_trade_records (7 pairs) - includes widened pnl_pct
    paper = PaperTradeRecord(
        symbol="USDJPY",
        direction="SELL",
        entry_price=150.125,
        stop_loss=151.0,
        take_profit=148.5,
        exit_price=149.0,
        risk_pct=1.5,
        pnl_pct=12345.6789,
        requested_lot=0.35,
    )
    # 7. equity_drawdown_snapshots (6 pairs)
    snap = EquityDrawdownSnapshot(
        balance=100_000.25,
        equity=100_125.75,
        floating_pnl=125.5,
        drawdown_usd=0.0,
        drawdown_pct=0.0,
        peak_equity=100_500.5,
        timestamp=now,
    )
    # 8. risk_state (2 pairs) - widened current_drawdown allows -$100,000+
    risk = RiskState(
        id=1,
        date=now,
        daily_pnl=-2500.5,
        current_drawdown=-100_000.25,
        starting_equity=200_000.0,
    )

    numeric_session.add_all([trade, bar, analysis, order, pos, paper, snap, risk])
    await numeric_session.commit()

    # Check all *_num populated accurately
    assert trade.entry_price_num == Decimal("1.08543210")
    assert trade.pnl_num == Decimal("125.5000")
    assert bar.volume_num == Decimal("5000000000000.5000")
    assert analysis.confidence_num == Decimal("0.8750")
    assert analysis.risk_multiplier_num == Decimal("1.2500")
    assert order.slippage_pips_num == Decimal("12345.6789")
    assert order.filled_volume_num == Decimal("0.2500")
    assert pos.initial_volume_num == Decimal("0.5000")
    assert pos.slippage_pips_num == Decimal("-12.3456")
    assert paper.pnl_pct_num == Decimal("12345.6789")
    assert snap.peak_equity_num == Decimal("100500.5000")
    assert risk.current_drawdown_num == Decimal("-100000.2500")
    assert risk.daily_drawdown_pct == pytest.approx(50.000125)

    # Dirty sync: *_num -> float AND clearing nullable column to None
    pos.pnl_num = Decimal("99.95")
    order.executed_price = None
    await numeric_session.commit()
    assert pos.pnl == pytest.approx(99.95)
    assert order.executed_price_num is None

    # Dirty sync: clearing *_num -> clears nullable float column
    pos.slippage_pips_num = None
    await numeric_session.commit()
    assert pos.slippage_pips is None

    # Insert via *_num alone -> populates float mirror
    risk2 = RiskState(
        id=2,
        date=now,
        daily_pnl_num=Decimal("44.25"),
        current_drawdown_num=Decimal("-50.75"),
    )
    numeric_session.add(risk2)
    await numeric_session.commit()
    assert risk2.daily_pnl == pytest.approx(44.25)
    assert risk2.current_drawdown == pytest.approx(-50.75)


@pytest.mark.asyncio
async def test_nan_inf_and_overflow_fail_safely_without_aborting_flush(numeric_session: AsyncSession):
    assert to_safe_decimal(float("nan"), 18, 4, "test") is None
    assert to_safe_decimal(float("inf"), 18, 4, "test") is None
    assert to_safe_decimal(1e16, 18, 4, "overflow") is None

    risk = RiskState(
        id=10,
        date=datetime.now(timezone.utc),
        daily_pnl=math.inf,
        current_drawdown=1e16,  # exceeds Numeric(18,4)
    )
    numeric_session.add(risk)
    await numeric_session.commit()
    assert risk.daily_pnl_num is None
    assert risk.current_drawdown_num is None


@pytest.mark.asyncio
async def test_safe_upsert_and_bulk_upsert_and_breakeven_dual_write(numeric_session: AsyncSession):
    ts = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)
    await safe_upsert(
        numeric_session,
        RiskState,
        values={"id": 1, "date": ts, "daily_pnl": -125.5, "current_drawdown": -125.5},
        index_elements=["id"],
        update_cols=["daily_pnl", "current_drawdown"],
    )
    await safe_bulk_upsert(
        numeric_session,
        PriceOHLCV,
        rows=[
            {
                "symbol": "EURUSD",
                "timeframe": "H1",
                "timestamp": ts,
                "open": 1.1,
                "high": 1.12,
                "low": 1.09,
                "close": 1.11,
                "volume": 2500.0,
            }
        ],
        index_elements=["symbol", "timeframe", "timestamp"],
        update_cols=["open", "high", "low", "close", "volume"],
    )
    pos = Position(
        symbol="XAUUSD",
        direction="buy",
        volume=0.2,
        entry_price=2610.5,
        sl=2590.0,
        tp=2650.0,
        status="open",
        is_paper=True,
    )
    numeric_session.add(pos)
    await numeric_session.flush()

    repo = PositionRepository(numeric_session)
    updated = await repo.apply_bulk_breakeven("XAUUSD")
    await numeric_session.commit()

    assert updated == 1
    assert pos.sl == pytest.approx(2610.5)
    assert pos.sl_num == Decimal("2610.50000000")

    fetched_risk = (await numeric_session.execute(select(RiskState).where(RiskState.id == 1))).scalar_one()
    assert fetched_risk.daily_pnl_num == Decimal("-125.5000")

    fetched_bar = (await numeric_session.execute(select(PriceOHLCV).where(PriceOHLCV.symbol == "EURUSD"))).scalar_one()
    assert fetched_bar.close_num == Decimal("1.11000000")


def test_compatibility_properties_and_drawdown_fallback():
    pos = Position(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1)
    assert pos.exit_price is None
    assert pos.pnl_pct is None
    pos._mt5_exit_price = 1.12
    pos.pnl_pct = 1.8
    assert pos.exit_price == pytest.approx(1.12)
    assert pos.pnl_pct == pytest.approx(1.8)

    paper = PaperTradeRecord(
        symbol="EURUSD", direction="BUY", entry_price=1.1, stop_loss=1.09, take_profit=1.12, pnl_pct=2.5
    )
    assert paper.pnl_usd is None

    rs = RiskState(daily_pnl=-200.0, current_drawdown=-500.0, starting_equity=10000.0)
    assert rs.daily_drawdown_pct == pytest.approx(5.0)
    assert RiskState(daily_pnl=50.0, current_drawdown=0.0, starting_equity=0.0).daily_drawdown_pct is None
