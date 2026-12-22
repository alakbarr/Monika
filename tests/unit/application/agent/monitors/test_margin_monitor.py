"""
Unit tests for MarginGuardian (MarginMonitor).
"""

import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from monika.application.agent.monitors.margin_monitor import run_margin_monitor


@pytest.mark.asyncio
async def test_margin_monitor_emits_warning_under_threshold():
    shutdown_event = asyncio.Event()
    mock_agent = MagicMock()
    mock_agent.shutdown_event = shutdown_event
    mock_agent._recovery_complete = None

    mock_exec_service = MagicMock()
    polled = asyncio.Event()

    async def _get_info():
        polled.set()
        return {
            "balance": 1000.0,
            "equity": 800.0,
            "margin": 500.0,
            "margin_free": 300.0,
            "margin_level": 160.0,  # Under 200% threshold
        }

    mock_adapter = AsyncMock()
    mock_adapter.get_account_info.side_effect = _get_info
    mock_exec_service.broker_adapter = mock_adapter
    mock_exec_service.mt5 = None
    mock_agent.execution_service = mock_exec_service

    with (
        patch("monika.application.agent.monitors.margin_monitor.AgentNotifier") as MockNotifier,
        patch.object(asyncio.get_running_loop(), "time", return_value=10.0),
    ):
        mock_notifier_instance = AsyncMock()
        mock_notifier_instance.send_warning.side_effect = lambda _msg: shutdown_event.set()
        MockNotifier.return_value = mock_notifier_instance

        await asyncio.wait_for(
            run_margin_monitor(mock_agent, alert_threshold_pct=200.0, poll_interval=0.001),
            timeout=2.0,
        )

        assert mock_notifier_instance.send_warning.called
        call_msg = mock_notifier_instance.send_warning.call_args[0][0]
        assert "MARGIN LEVEL ALERT" in call_msg
        assert "160.0%" in call_msg


@pytest.mark.asyncio
async def test_margin_monitor_healthy_no_alert():
    shutdown_event = asyncio.Event()
    mock_agent = MagicMock()
    mock_agent.shutdown_event = shutdown_event
    mock_agent._recovery_complete = None

    mock_exec_service = MagicMock()
    polled = asyncio.Event()

    async def _get_info():
        polled.set()
        return {
            "balance": 1000.0,
            "equity": 1050.0,
            "margin": 100.0,
            "margin_free": 950.0,
            "margin_level": 1050.0,  # Well above 200% threshold
        }

    mock_adapter = AsyncMock()
    mock_adapter.get_account_info.side_effect = _get_info
    mock_exec_service.broker_adapter = mock_adapter
    mock_exec_service.mt5 = None
    mock_agent.execution_service = mock_exec_service

    with patch("monika.application.agent.monitors.margin_monitor.AgentNotifier") as MockNotifier:
        mock_notifier_instance = AsyncMock()
        MockNotifier.return_value = mock_notifier_instance

        async def _stop_after_poll():
            await asyncio.wait_for(polled.wait(), timeout=1.0)
            await asyncio.sleep(0)
            shutdown_event.set()

        stopper = asyncio.create_task(_stop_after_poll())
        await run_margin_monitor(mock_agent, alert_threshold_pct=200.0, poll_interval=0.001)
        await stopper

        assert not mock_notifier_instance.send_warning.called


@pytest.mark.asyncio
async def test_margin_monitor_degraded_and_zero_or_invalid_branches():
    shutdown_event = asyncio.Event()
    mock_agent = MagicMock()
    mock_agent.shutdown_event = shutdown_event
    mock_agent._recovery_complete = None

    seq = iter(
        [
            {"terminal_connected": False, "balance": 1000.0, "equity": 1000.0, "margin": 100.0, "margin_level": 50.0},
            {"balance": 1000.0, "equity": "bad", "margin": "bad", "margin_level": 50.0},
            {"balance": 1000.0, "equity": 500.0, "margin": 100.0, "margin_level": "bad"},
            {"balance": 1000.0, "equity": 0.0, "margin": 100.0, "margin_level": 0.0},
        ]
    )

    async def _get_info():
        try:
            return next(seq)
        except StopIteration:
            shutdown_event.set()
            return None

    mock_adapter = AsyncMock()
    mock_adapter.get_account_info.side_effect = _get_info
    mock_agent.execution_service = MagicMock(broker_adapter=mock_adapter, mt5=None)

    with (
        patch("monika.application.agent.monitors.margin_monitor.AgentNotifier") as MockNotifier,
        patch(
            "monika.application.scheduler.position_state_cache.get_position_state_cache",
            return_value=MagicMock(is_fresh=lambda: False),
        ),
    ):
        mock_notifier_instance = AsyncMock()
        MockNotifier.return_value = mock_notifier_instance
        await run_margin_monitor(mock_agent, alert_threshold_pct=200.0, poll_interval=0.001)
        assert mock_notifier_instance.send_warning.await_count >= 1
