# ==============================================================================
# File: tests/execution/test_broker_plugins.py
# ==============================================================================

import pytest
from unittest.mock import AsyncMock, MagicMock
from monika.domain.execution.broker_plugin import (
    BrokerPlugin,
    TickData,
    BrokerInstrumentSpec,
    PositionData,
    AccountInfo,
)
from monika.application.plugins.brokers.mt5_local.mt5_plugin import MT5LocalBrokerPlugin
from monika.application.plugins.engine.contract import PluginCategory


@pytest.mark.asyncio
async def test_mt5_local_broker_plugin_mocked():
    broker = MT5LocalBrokerPlugin()
    assert broker.metadata.id == "mt5_local"
    assert broker.metadata.category == PluginCategory.BROKER

    # Mock internal MT5Client
    mock_client = AsyncMock()
    mock_client.connect.return_value = True
    mock_client.is_connected.return_value = True
    mock_client.get_current_price.return_value = {"bid": 2650.0, "ask": 2650.5, "last": 2650.25}
    mock_client.get_account_info.return_value = {
        "balance": 50000.0,
        "equity": 50500.0,
        "margin": 1000.0,
        "margin_free": 49500.0,
        "leverage": 100.0,
    }
    mock_client.get_open_positions.return_value = [
        {
            "ticket": 12345,
            "symbol": "XAUUSD",
            "type": 0,
            "volume": 0.2,
            "price_open": 2640.0,
            "sl": 2630.0,
            "tp": 2660.0,
            "profit": 200.0,
        }
    ]

    broker.mt5_client = mock_client

    assert await broker.connect() is True
    assert await broker.is_connected() is True

    tick = await broker.get_tick("XAUUSD")
    assert tick is not None
    assert tick.bid == 2650.0

    acc = await broker.get_account_info()
    assert acc.balance == 50000.0
    assert acc.equity == 50500.0

    positions = await broker.get_open_positions()
    assert len(positions) == 1
    assert positions[0].ticket == 12345
    assert positions[0].symbol == "XAUUSD"
    assert positions[0].pnl == 200.0
