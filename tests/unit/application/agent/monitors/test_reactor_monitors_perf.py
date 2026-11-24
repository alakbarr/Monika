"""
Tests for reactor performance optimizations:
1. DrawdownMonitor delta-check write elimination.
2. MarginMonitor flat position fast-exit.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.monitors.drawdown_monitor import run_floating_drawdown_monitor
from monika.application.agent.monitors.margin_monitor import run_margin_monitor
from monika.application.scheduler.position_state_cache import get_position_state_cache


@pytest.mark.asyncio
async def test_drawdown_monitor_skips_redundant_db_writes() -> None:
    from unittest.mock import patch

    agent = MagicMock()
    agent._recovery_complete = None
    agent.shutdown_event = asyncio.Event()
    agent.execution_service = MagicMock()
    agent.execution_service.broker_adapter = MagicMock()
    agent.execution_service.kill_switch = AsyncMock()

    polled = asyncio.Event()

    async def _get_account_info():
        polled.set()
        return {"balance": 10000.0, "equity": 10000.0}

    agent.execution_service.broker_adapter.get_account_info = AsyncMock(side_effect=_get_account_info)
    agent.settings = {"trading": {"risk": {"max_daily_drawdown_percent": 4.0}}}

    mock_session = MagicMock()
    mock_session.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=MagicMock(value="10000.0")))
    )
    mock_ctx = AsyncMock()
    mock_ctx.__aenter__.return_value = mock_session

    with (
        patch("monika.infrastructure.database.db.get_session", return_value=mock_ctx),
        patch("monika.infrastructure.database.safe_ops.atomic_upsert_system_config", AsyncMock()) as mock_upsert,
        patch("monika.infrastructure.database.safe_ops.safe_commit", AsyncMock()),
    ):
        task = asyncio.create_task(run_floating_drawdown_monitor(agent))

        # Let it run >= 1 loop iteration deterministically
        await asyncio.wait_for(polled.wait(), timeout=1.0)
        await asyncio.sleep(0)
        agent.shutdown_event.set()
        await task

    assert task.done() is True
    assert agent.execution_service.broker_adapter.get_account_info.await_count >= 1
    # Unchanging balance/equity (0% drawdown) writes state at most once and never triggers kill switch
    assert mock_upsert.await_count <= 1
    assert agent.execution_service.kill_switch.await_count == 0


@pytest.mark.asyncio
async def test_margin_monitor_skips_when_flat() -> None:
    cache = get_position_state_cache()
    # Ensure fresh with no open positions (flat)
    cache.update_snapshot(open_symbols=set())

    class _RecordingBrokerAdapter:
        def __init__(self) -> None:
            self.account_info_calls = 0

        async def get_account_info(self) -> dict[str, float]:
            self.account_info_calls += 1
            return {"balance": 10000.0, "equity": 10000.0}

    adapter = _RecordingBrokerAdapter()
    agent = MagicMock()
    agent._recovery_complete = None
    agent.shutdown_event = asyncio.Event()
    agent.execution_service = MagicMock()
    agent.execution_service.broker_adapter = adapter

    task = asyncio.create_task(run_margin_monitor(agent, poll_interval=0.001))

    await asyncio.sleep(0)
    await asyncio.sleep(0)
    agent.shutdown_event.set()
    await task

    # Because cache is fresh and flat, broker_adapter.get_account_info should NEVER have been called!
    assert task.done() is True
    assert adapter.account_info_calls == 0
