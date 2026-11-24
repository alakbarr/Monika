"""
Tests for PR-17: Partial Fill & Slippage Tracker.
Verifies slippage calculation, partial fill detection, and Position persistence on real SQLite DB.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.risk.position_sizing import SizingResult
from monika.infrastructure.brokers.audit_logger import TradeAuditLogger
from monika.infrastructure.database.models import AssetAnalysis, PaperTradeRecord, Position


def test_position_model_partial_fill_and_slippage_columns():
    pos = Position(
        symbol="EURUSD",
        direction="buy",
        volume=0.08,
        initial_volume=0.08,
        requested_volume=0.10,
        entry_price=1.0852,
        slippage_pips=0.2,
        partially_filled=True,
    )
    assert pos.symbol == "EURUSD"
    assert pos.volume == 0.08
    assert pos.requested_volume == 0.10
    assert pos.slippage_pips == 0.2
    assert pos.partially_filled is True


def test_paper_trade_record_partial_fill_columns():
    paper = PaperTradeRecord(
        symbol="USDJPY",
        direction="sell",
        entry_price=155.00,
        stop_loss=155.60,
        take_profit=153.80,
        partially_filled=True,
        requested_lot=0.5,
    )
    assert paper.partially_filled is True
    assert paper.requested_lot == 0.5


@pytest.mark.asyncio
async def test_save_position_records_slippage_and_partial_fill(db_session: AsyncSession):
    analysis = AssetAnalysis(
        symbol="EURUSD",
        decision="buy",
        confidence=0.8,
        stop_loss=1.0800,
        take_profit=1.0900,
    )
    db_session.add(analysis)
    await db_session.flush()

    sizing = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.08500,
        stop_loss=1.0800,
        take_profit=1.0900,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.20,
        recommended_lots=0.20,
        rr_ratio=1.0,
        is_valid=True,
    )

    # Broker executed only 0.15 lots at 1.08508 (0.8 pips slippage)
    mt5_result = {
        "ticket": 778899,
        "price": 1.08508,
        "volume": 0.15,
    }

    pos_id = await TradeAuditLogger.save_position(
        session=db_session,
        analysis=analysis,
        sizing=sizing,
        mt5_result=mt5_result,
        dry_run=False,
    )
    await db_session.commit()

    pos_obj = (await db_session.execute(select(Position).where(Position.mt5_ticket == 778899))).scalar_one()
    if pos_id is not None:
        assert pos_obj.id == pos_id
    assert pos_obj.analysis_id == analysis.id
    assert pos_obj.volume == 0.15
    assert pos_obj.requested_volume == 0.20
    assert pos_obj.partially_filled is True
    assert pos_obj.entry_price == 1.08508
    assert pos_obj.slippage_pips == 0.8


@pytest.mark.asyncio
async def test_save_position_full_fill_zero_slippage(db_session: AsyncSession):
    analysis = AssetAnalysis(
        symbol="EURUSD",
        decision="buy",
        confidence=0.8,
        stop_loss=1.0800,
        take_profit=1.0900,
    )
    db_session.add(analysis)
    await db_session.flush()

    sizing = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.08500,
        stop_loss=1.0800,
        take_profit=1.0900,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.10,
        recommended_lots=0.10,
        rr_ratio=1.0,
        is_valid=True,
    )

    mt5_result = {
        "ticket": 778900,
        "price": 1.08500,
        "volume": 0.10,
    }

    await TradeAuditLogger.save_position(
        session=db_session,
        analysis=analysis,
        sizing=sizing,
        mt5_result=mt5_result,
    )
    await db_session.commit()

    pos_obj = (await db_session.execute(select(Position).where(Position.mt5_ticket == 778900))).scalar_one()
    assert pos_obj.analysis_id == analysis.id
    assert pos_obj.volume == 0.10
    assert pos_obj.requested_volume == 0.10
    assert pos_obj.partially_filled is False
    assert pos_obj.slippage_pips == 0.0
