# ==============================================================================
# File: tests/harness/test_trading_agent_harness_integration.py
# ==============================================================================

import asyncio
import pytest
from unittest.mock import MagicMock, AsyncMock, patch

from monika.application.main import TradingAgent
from monika.core.config.settings import load_settings


@pytest.mark.asyncio
async def test_trading_agent_plugin_engine_wiring(caplog):
    from monika.application.plugins.engine.contract import PluginOrigin

    settings = load_settings()
    # Mock MT5Client, TelegramBot, DB to avoid connecting to live services during unit test
    with (
        patch("monika.infrastructure.brokers.mt5.client.MT5Client") as mock_mt5,
        patch("monika.interfaces.telegram.bot.TelegramBot") as mock_tg,
        patch("monika.application.execution.execution_service.ExecutionService") as mock_exec,
    ):
        mock_mt5.return_value = MagicMock()
        mock_tg.return_value = MagicMock()
        mock_exec.return_value = MagicMock()

        agent = TradingAgent(settings=settings, dry_run=True)
        assert agent.plugin_engine is None

        with caplog.at_level("WARNING", logger="TradingAgent.Harness.Engine"):
            agent._init_components()
        assert agent.plugin_engine is not None
        assert agent.container is not None

        # Verify all built-in plugins across categories were discovered cleanly without quarantine errors
        registry = agent.plugin_engine.registry
        expected_plugins = [
            "macro_to_asset",
            "technical_scalping",
            "mt5_local",
        ]
        for pid in expected_plugins:
            assert pid in registry, f"Plugin {pid} not discovered by PluginEngine"
            assert registry[pid].metadata.origin == PluginOrigin.BUILTIN

        assert registry["technical_scalping"].metadata.is_core is False
        assert registry["macro_to_asset"].metadata.is_core is True
        assert registry["mt5_local"].metadata.is_core is True
        assert not any(
            "quarantine blocked" in rec.message or "Error loading plugin" in rec.message for rec in caplog.records
        )

        if agent.risk_parameter_reloader:
            assert agent.plugin_engine in agent.risk_parameter_reloader.subscribers

        # Test plugin initialization
        plugins_cfg = settings.get("plugins", {})
        init_ok = await agent.plugin_engine.initialize(plugins_cfg)
        assert init_ok is True

        # Stop plugins cleanly
        await agent.plugin_engine.stop()
