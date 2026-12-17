"""Phase P5 verification tests: LIFO plugin teardown, ACP UnifiedAgentLoop wiring, CanonicalUsage."""

from __future__ import annotations

import pytest

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.plugins.engine.engine import PluginEngine
from monika.core.analytics.pricing import CanonicalUsage, cost_from_canonical
from monika.application.services.acp_service import AcpServer


@pytest.mark.asyncio
async def test_plugin_engine_lifo_disposer_order() -> None:
    order: list[str] = []

    class _DummyPlugin:
        class metadata:
            id = "p_lifo"
            name = "LIFO"
            dependencies: list[str] = []

        status = "ACTIVE"
        state = None

        async def on_stop(self) -> None:
            order.append("plugin_stop")

    engine = PluginEngine(container=None, event_bus=None)
    p = _DummyPlugin()
    setattr(engine, "ordered_plugins", [p])
    engine._disposers["p_lifo"] = [
        lambda: order.append("d1"),
        lambda: order.append("d2"),
        lambda: order.append("d3"),
    ]
    await engine.stop()
    assert order == ["plugin_stop", "d3", "d2", "d1"]


def test_acp_server_unified_loop_prompt_worker() -> None:
    class _SimLLM:
        model_name = "claude-sonnet-4-6"

        async def run_tool_agent(self, messages, tools, system_prompt):
            class _R:
                content = "ACP patch verified."
                tool_calls = []
                stop_reason = "end_turn"
                usage = {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 80}

            return _R()

    notifications: list[tuple[str, dict]] = []
    loop = UnifiedAgentLoop(llm_client=_SimLLM(), domain_profile="coding")
    server = AcpServer(unified_loop=loop)
    setattr(server, "send_notification", lambda method, params=None: notifications.append((method, params or {})))

    server._run_prompt_worker("acp_s1", "Review diff")
    methods = [m for m, _ in notifications]
    assert "turn_start" in methods
    assert "text_delta" in methods
    assert "turn_complete" in methods
    deltas = [p["delta"] for m, p in notifications if m == "text_delta"]
    assert any("ACP patch verified." in d for d in deltas)


def test_canonical_usage_cache_billing_parity() -> None:
    usage = CanonicalUsage(input_tokens=1000, output_tokens=200, cache_read_tokens=5000, cache_creation_tokens=500)
    cost = cost_from_canonical("claude-sonnet-4-6", usage)
    assert cost > 0.0
