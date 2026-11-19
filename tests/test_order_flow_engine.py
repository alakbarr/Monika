from tests.conftest import create_mock_async_session

# ==============================================================================
# File: tests/test_order_flow_engine.py
# ==============================================================================

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from monika.application.services.order_flow_service import OrderFlowService, fetch_latest_order_flow
from monika.domain.indicators.order_flow import OrderFlowEngine, OrderFlowSnapshot
from monika.infrastructure.database.models import PriceOHLCV, TechnicalIndicator


@pytest.mark.asyncio
async def test_order_flow_real_dom_l2_calculation():
    """Verify OrderFlowService uses Real DOM L2 via Mt5OrderFlowAdapter when mt5.market_book_add succeeds."""
    mock_mt5 = AsyncMock()
    mock_mt5.market_book_add.return_value = True

    class MockBook:
        def __init__(self, book_type, price, volume):
            self.type = book_type
            self.price = price
            self.volume = volume

    books = (
        MockBook(book_type=2, price=2000.0, volume=150.0),
        MockBook(book_type=2, price=1999.5, volume=100.0),
        MockBook(book_type=1, price=2000.5, volume=50.0),
        MockBook(book_type=1, price=2001.0, volume=50.0),
    )
    mock_mt5.market_book_get.return_value = books

    mock_session = create_mock_async_session()
    snapshot = await OrderFlowService.analyze_order_flow(session=mock_session, symbol="XAUUSD", mt5_client=mock_mt5)

    assert snapshot.mode == "REAL_DOM_L2"
    assert 0.42 < snapshot.order_book_imbalance < 0.44
    assert snapshot.top_of_book_depth["bid_depth"] == 250.0
    assert snapshot.top_of_book_depth["ask_depth"] == 100.0
    assert snapshot.top_of_book_depth["spread"] == 0.5


@pytest.mark.asyncio
async def test_order_flow_lee_ready_fallback_and_absorption():
    """Verify OrderFlowService falls back to Lee-Ready Tick Rule CVD when DOM is unsupported."""
    mock_mt5 = AsyncMock()
    mock_mt5.market_book_add.return_value = False

    now = datetime.now(timezone.utc)
    bars = []
    for i in range(10):
        bars.append(
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="M15",
                timestamp=now - timedelta(minutes=15 * (20 - i)),
                open=100.0 + i * 0.2,
                high=100.0 + i * 0.2 + 0.3,
                low=100.0 + i * 0.2 - 0.1,
                close=100.0 + (i + 1) * 0.2,
                volume=500.0,
            )
        )
    for i in range(10):
        bars.append(
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="M15",
                timestamp=now - timedelta(minutes=15 * (10 - i)),
                open=103.0 + i * 0.3,
                high=103.0 + i * 0.3 + 0.1,
                low=103.0 + i * 0.3 - 0.2,
                close=103.0 + i * 0.3 - 0.05,
                volume=800.0,
            )
        )

    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = list(reversed(bars))
    mock_session.execute.return_value = mock_result

    snapshot = await OrderFlowService.analyze_order_flow(session=mock_session, symbol="EURUSD", mt5_client=mock_mt5)

    assert snapshot.mode == "SYNTHETIC_TICK_RULE"
    assert -1.0 <= snapshot.order_book_imbalance <= 1.0
    assert snapshot.cvd_divergence in ("BEARISH_ABSORPTION", "NONE", "BULLISH_ABSORPTION")


@pytest.mark.asyncio
async def test_fetch_latest_order_flow_retrieval():
    """Verify fetch_latest_order_flow retrieves stored snapshot from TechnicalIndicator table."""
    mock_session = create_mock_async_session()
    mock_row = TechnicalIndicator(
        symbol="BTCUSD",
        timeframe="H1",
        indicator_name="ORDER_FLOW_SNAPSHOT",
        value_json='{"mode": "REAL_DOM_L2", "order_book_imbalance": 0.25, "cvd_session_delta": 45.0, "cvd_divergence": "BULLISH_ABSORPTION", "top_of_book_depth": {"bid_depth": 100, "ask_depth": 60}}',
        timestamp=datetime.now(timezone.utc),
    )
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = mock_row
    mock_session.execute.return_value = mock_result

    snapshot = await fetch_latest_order_flow(mock_session, "BTCUSD")

    assert snapshot.symbol == "BTCUSD"
    assert snapshot.mode == "REAL_DOM_L2"
    assert snapshot.order_book_imbalance == 0.25
    assert snapshot.cvd_divergence == "BULLISH_ABSORPTION"


def test_order_flow_real_dom_dict_structure_and_zero_volume_fail_closed():
    """Verify pure domain OrderFlowEngine parses dict DOM books and fails closed on zero volume."""
    books = [
        {"type": 2, "price": 2000.0, "volume": 150.0},
        {"type": 1, "price": 2000.5, "volume": 50.0},
    ]
    snapshot = OrderFlowEngine.compute_dom_l2_snapshot("XAUUSD", books)
    assert snapshot.mode == "REAL_DOM_L2"
    assert snapshot.order_book_imbalance == 0.5
    assert snapshot.top_of_book_depth["bid_depth"] == 150.0
    assert snapshot.top_of_book_depth["ask_depth"] == 50.0
    assert snapshot.top_of_book_depth["spread"] == 0.5

    zero_vol_df = pd.DataFrame({"close": [2000.0 + i for i in range(30)], "volume": [0.0] * 30})
    snap_zero = OrderFlowEngine.compute_tick_rule_cvd("XAUUSD", df=zero_vol_df)
    assert snap_zero.vpin is None
    assert snap_zero.cvd_session_delta == 0.0
