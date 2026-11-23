"""Cycle 1B tests: domain-neutral chat intent, complexity classification, tool router baselines, and Gateway cleanup."""

from __future__ import annotations

from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from monika.application.agent.chat.prompt_builder import PromptBuilderMixin
from monika.application.agent.chat_tool_router import ChatToolRouter


class _DummyPromptHost(PromptBuilderMixin):
    def __init__(self, *, interface: str = "cli") -> None:
        self.interface = interface
        self.settings: Dict[str, Any] = {}
        self._client_lite = MagicMock()
        self._client_intent = None
        self._client_medium = MagicMock()
        self._client_deep = MagicMock()
        self._client_research = MagicMock()


def _make_dummy_tools(names: List[str]) -> List[Dict[str, Any]]:
    return [
        {
            "name": name,
            "description": f"Tool {name} description",
            "input_schema": {"type": "object", "properties": {}},
        }
        for name in names
    ]


def test_resolve_domain_intent_neutral_general_and_devops() -> None:
    """Ambiguous general prompts must route to 'general', DevOps to 'devops', while trading preserves 'trading'."""
    cli_host = _DummyPromptHost(interface="cli")
    tg_host = _DummyPromptHost(interface="telegram")

    dom_gen_cli, role_gen_cli = cli_host._resolve_domain_intent("Jelaskan perbedaan async await dan threading")
    assert (dom_gen_cli, role_gen_cli) == ("general", "chat_interactive_balanced")

    dom_gen_tg, role_gen_tg = tg_host._resolve_domain_intent("Buatkan ringkasan buku Atomic Habits")
    assert (dom_gen_tg, role_gen_tg) == ("general", "chat_telegram")

    dom_devops, role_devops = cli_host._resolve_domain_intent(
        "Cek docker container logs dan konfigurasi nginx reverse proxy"
    )
    assert (dom_devops, role_devops) == ("devops", "coding_agent")

    dom_trade, _ = cli_host._resolve_domain_intent("Bagaimana setup XAUUSD dan status posisi terbuka?")
    assert dom_trade == "trading"


@pytest.mark.asyncio
async def test_classify_query_complexity_does_not_shortcircuit_long_or_multistep_status() -> None:
    """Long (>300 chars) or multi-step status queries must not misclassify as 'simple'."""
    host = _DummyPromptHost(interface="cli")

    long_status = "status deployment service worker node-01: " + (
        "periksa container log, validasi endpoint health, bandingkan error rate, dan susun langkah mitigasi. " * 4
    )
    assert len(long_status) > 300
    assert await host._classify_query_complexity(long_status) == "complex"

    multistep_status = "status server prod error lalu debug root cause dan perbaiki config nginx"
    assert await host._classify_query_complexity(multistep_status) != "simple"

    # Existing simple status commands remain simple
    assert await host._classify_query_complexity("status health sistem") == "simple"
    assert await host._classify_query_complexity("tampilkan posisi terbuka") == "simple"


def test_chat_tool_router_general_and_devops_do_not_inject_trading_fallback() -> None:
    """General and DevOps baseline/fallback routing must not inject trading-only primitives."""
    all_names = [
        "web_search",
        "read_url",
        "read_file",
        "apply_file_patch",
        "write_file",
        "search_files",
        "terminal",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "get_system_health",
        "read_system_logs",
        "process_manage",
        "get_account_info",
        "get_open_positions",
        "get_asset_analysis",
        "get_market_session",
        "propose_action",
    ]
    router = ChatToolRouter(_make_dummy_tools(all_names))

    assert "general" in router.DOMAIN_BASELINES
    assert "devops" in router.DOMAIN_BASELINES

    selected_general = router.route_tools_for_query(
        "Tolong rangkum konsep CAP theorem pada sistem terdistribusi",
        domain="general",
    )
    general_names = {str(t.get("name") or (t.get("function") or {}).get("name")) for t in selected_general}
    assert "get_account_info" not in general_names
    assert "get_open_positions" not in general_names
    assert "propose_action" not in general_names
    assert general_names & {"web_search", "read_url", "search_tools", "get_system_health"}

    selected_unmatched = router.route_tools_for_query("Jelaskan cara kerja DNS lookup step by step")
    unmatched_names = {str(t.get("name") or (t.get("function") or {}).get("name")) for t in selected_unmatched}
    assert "get_account_info" not in unmatched_names
    assert "propose_action" not in unmatched_names


def test_coordinator_resolves_devops_and_general_roles() -> None:
    """Coordinator domain role resolution and client lookup support devops, coding, cua, research, general."""
    from monika.application.agent.chat.coordinator import ChatAgent

    assert ChatAgent.resolve_domain_task_role("devops") == "coding_agent"
    assert ChatAgent.resolve_domain_task_role("general") == "chat_interactive_balanced"
    assert ChatAgent.resolve_domain_task_role("coding") == "coding_agent"


@pytest.mark.asyncio
async def test_gateway_preserves_user_message_and_forwards_requested_tier_without_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gateway /v1/chat/completions must not prepend '/fast ' etc. onto user text and passes explicit_domain/tier."""
    from fastapi.testclient import TestClient
    from monika.interfaces.gateway import api_server

    captured_calls: List[Dict[str, Any]] = []

    async def _fake_exec(session_id: str, user_message: str, metadata: Dict[str, Any]) -> str:
        captured_calls.append({"session_id": session_id, "user_message": user_message, "metadata": dict(metadata)})
        return "Gateway clean response"

    monkeypatch.setattr(api_server, "resolve_role", lambda key, is_localhost=False: api_server.Role.ADMIN)
    api_server.set_agent_runner(_fake_exec)
    try:
        client = TestClient(api_server.app)
        res = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer test-admin-key"},
            json={
                "model": "gemini-3.5-flash",
                "messages": [{"role": "user", "content": "Jelaskan HTTP/3 QUIC secara singkat"}],
                "metadata": {"explicit_domain": "general"},
            },
        )
        assert res.status_code == 200
        assert len(captured_calls) == 1
        assert captured_calls[0]["user_message"] == "Jelaskan HTTP/3 QUIC secara singkat"
        assert captured_calls[0]["metadata"]["requested_tier"] == "tier_lite"
        assert captured_calls[0]["metadata"]["explicit_domain"] == "general"
    finally:
        api_server.GatewayAgentRuntime.reset()


def test_gateway_router_does_not_duplicate_ws_terminal_route() -> None:
    """gateway_router must not register /ws/terminal on top of dashboard/routes/websocket.py."""
    from monika.interfaces.gateway.api_server import app as api_app
    from monika.interfaces.gateway.api_server import gateway_router

    router_ws_paths = {getattr(r, "path", "") for r in gateway_router.routes}
    assert "/ws/terminal" not in router_ws_paths

    standalone_ws_paths = {getattr(r, "path", "") for r in api_app.routes}
    assert "/ws/terminal" not in standalone_ws_paths
