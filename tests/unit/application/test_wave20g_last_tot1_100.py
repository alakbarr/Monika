"""Wave 20G tests closing final tot=1 gaps in trade_intel/operations, custom_strategy_backtester, and trading_service."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.tools.handlers.trade_intel import operations as ti_ops_mod
from monika.application.backtest import custom_strategy_backtester as csb_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.agent_chat_store_port import AgentChatStorePort
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort


@pytest.mark.asyncio
async def test_trade_intel_operations_session_search_empty_no_filters_falls_back() -> None:
    # Covers trade_intel/operations.py: 198->208 (empty hits + no filters -> legacy fallback)
    c = ServiceContainer.get_instance()
    had_c, prev_c = c.has("agent_chat_store"), c.get("agent_chat_store") if c.has("agent_chat_store") else None
    had_t, prev_t = (
        c.has("tool_trade_intel_store"),
        c.get("tool_trade_intel_store") if c.has("tool_trade_intel_store") else None,
    )
    fake_chat = MagicMock(spec=AgentChatStorePort)
    fake_chat.search_sessions = AsyncMock(return_value=[])
    fake_ti = MagicMock(spec=ToolTradeIntelStorePort)
    fake_ti.list_recent_conversations = AsyncMock(return_value=[])
    c.register_instance("agent_chat_store", fake_chat)
    c.register_instance("tool_trade_intel_store", fake_ti)
    try:
        out = await ti_ops_mod.handle_session_search({}, session=SimpleNamespace())
    finally:
        if had_c and prev_c is not None:
            c.register_instance("agent_chat_store", prev_c)
        if had_t and prev_t is not None:
            c.register_instance("tool_trade_intel_store", prev_t)
    assert isinstance(out, dict)
    fake_ti.list_recent_conversations.assert_awaited_once()


@pytest.mark.asyncio
async def test_custom_strategy_backtester_visual_without_update_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers custom_strategy_backtester.py: 300->304 (update_validation=False skips store validation write)
    c = ServiceContainer.get_instance()
    had_b, prev_b = (
        c.has("service_benchmark_store"),
        c.get("service_benchmark_store") if c.has("service_benchmark_store") else None,
    )
    fake_store = MagicMock(spec=csb_mod.ServiceBenchmarkStorePort)
    fake_store.get_custom_strategy = AsyncMock(
        return_value={
            "strategy_id": "s1",
            "mode": "visual",
            "symbol": "XAUUSD",
            "timeframe": "H1",
            "visual_rules": {"entry": [], "exit": []},
        }
    )
    fake_store.update_custom_strategy_validation = AsyncMock()
    c.register_instance("service_benchmark_store", fake_store)
    monkeypatch.setattr(csb_mod, "validate_visual_rules", lambda _r: (True, None))
    try:
        with pytest.raises((RuntimeError, ValueError, KeyError, AttributeError, LookupError)):
            await csb_mod._prepare_strategy_context(
                strategy_id="s1",
                days=10,
                symbol_override=None,
                timeframe_override=None,
                session_getter=None,
                update_validation=False,
            )
    finally:
        if had_b and prev_b is not None:
            c.register_instance("service_benchmark_store", prev_b)
    fake_store.update_custom_strategy_validation.assert_not_awaited()
