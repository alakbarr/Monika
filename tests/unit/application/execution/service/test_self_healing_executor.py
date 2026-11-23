import pytest
import sys
from unittest.mock import AsyncMock, MagicMock, patch
from monika.application.execution.service.self_healing_executor import MT5SelfHealingExecutor


@pytest.mark.asyncio
async def test_self_healing_stops_invalid_10016():
    mock_adapter = MagicMock()
    mock_adapter.get_positions = AsyncMock(return_value=[])
    mock_adapter.submit_order = AsyncMock(return_value={"success": True, "ticket": 12345, "retcode": 10009})

    mock_order = MagicMock()
    mock_order.symbol = "EURUSD"
    mock_order.requested_volume = 0.1
    mock_order.order_type = "buy"

    healer = MT5SelfHealingExecutor(broker_adapter=mock_adapter)

    initial_res = {"success": False, "retcode": 10016, "error": "ERR_TRADE_STOPS_INVALID"}
    final_res = await healer.heal_and_reexecute(
        order=mock_order, mt5_result=initial_res, sl=1.08480, tp=1.08600, comment="test_order", decision="buy"
    )

    assert final_res.get("success") is False
    assert final_res.get("retcode") == 10016
    mock_adapter.get_positions.assert_awaited_once()
    mock_adapter.submit_order.assert_not_called()


@pytest.mark.asyncio
async def test_self_healing_volume_invalid_10014():
    mock_adapter = MagicMock()
    mock_adapter.get_positions = AsyncMock(return_value=[])
    mock_adapter.submit_order = AsyncMock(return_value={"success": True, "ticket": 67890, "retcode": 10009})

    mock_order = MagicMock()
    mock_order.symbol = "BTCUSD"
    mock_order.requested_volume = 0.155
    mock_order.order_type = "buy"

    healer = MT5SelfHealingExecutor(broker_adapter=mock_adapter)

    initial_res = {"success": False, "retcode": 10014, "error": "ERR_TRADE_VOLUME_INVALID"}
    final_res = await healer.heal_and_reexecute(
        order=mock_order, mt5_result=initial_res, sl=60000.0, tp=65000.0, comment="test_vol", decision="buy"
    )

    assert final_res.get("success") is False
    assert final_res.get("retcode") == 10014
    mock_adapter.get_positions.assert_awaited_once()
    mock_adapter.submit_order.assert_not_called()
