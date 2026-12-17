"""P5 tests: Channel/Router isolation, ChatAgent streaming, Gateway, ACP, Cron, Judges, and Invoker migration."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import httpx
import pytest
from httpx import ASGITransport

from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.debate.investment_judge import evaluate_debate
from monika.application.analysis.debate.macro_judge import run_macro_judge
from monika.application.analysis.tools.tools_definitions import ALL_TOOLS
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.application.benchmark.invoker import invoke_chat
from monika.application.scheduler.unified_cron_engine import (
    ALLOWED_CRON_CAPABILITY_SCOPES,
    UnifiedCronEngine,
)
from monika.core.security.tool_classification import (
    FILE_WRITE_TOOLS,
    is_broker_write_tool,
    is_mutating_mcp_tool,
)
from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.application.services.acp_service import AcpServer
from monika.interfaces.gateway.api_server import GatewayAgentRuntime
from monika.interfaces.gateway.api_server import app as api_server_app


class _ScriptedLoopClient:
    """Deterministic async tool-agent stub implementing UnifiedAgentLoop's contract."""

    def __init__(
        self,
        responses: List[Dict[str, Any]],
        *,
        provider: str = "openai",
        model: str = "gpt-5-mini",
    ) -> None:
        self._responses = list(responses)
        self.calls: List[Dict[str, Any]] = []
        self.saved_usage: List[Dict[str, Any]] = []
        self.provider = provider
        self.model = model
        self.provider_name = provider
        self.model_name = model
        self.settings: Dict[str, Any] = {}

    async def _save_token_usage(self, **kwargs: Any) -> None:
        self.saved_usage.append(kwargs)

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
    ) -> Dict[str, Any]:
        self.calls.append(
            {
                "messages": list(messages),
                "tools": [t.get("name") for t in tools if isinstance(t, dict)],
                "system_prompt": system_prompt,
                "tool_choice": tool_choice,
            }
        )
        if not self._responses:
            return {
                "content": "Completed turn.",
                "tool_calls": [],
                "usage": {"input_tokens": 15, "output_tokens": 9},
            }
        return self._responses.pop(0)


class _RecordingExecutor:
    """Async tool executor recording executed calls without mocking production loops."""

    def __init__(self, outputs: Optional[Dict[str, Any]] = None) -> None:
        self.outputs = dict(outputs or {})
        self.prefetch_satisfied_tools: set[str] = set()
        self.executed: List[tuple[str, Dict[str, Any]]] = []

    async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> Any:
        self.executed.append((tool_name, dict(arguments)))
        return self.outputs.get(tool_name, {"status": "ok", "tool": tool_name, "data": "verified"})


class _EmptyAsyncResult:
    def scalars(self) -> "_EmptyAsyncResult":
        return self

    def all(self) -> List[Any]:
        return []

    def scalar_one_or_none(self) -> None:
        return None


class _NoopNestedTx:
    async def __aenter__(self) -> "_NoopNestedTx":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class _FakeAsyncSession:
    async def execute(self, *args: Any, **kwargs: Any) -> _EmptyAsyncResult:
        return _EmptyAsyncResult()

    def add(self, obj: Any) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None

    async def flush(self) -> None:
        return None

    def begin_nested(self) -> _NoopNestedTx:
        return _NoopNestedTx()


class _FakeSessionCtx:
    async def __aenter__(self) -> _FakeAsyncSession:
        return _FakeAsyncSession()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def _merged_tool_catalog() -> List[Dict[str, Any]]:
    by_name: Dict[str, Dict[str, Any]] = {}
    for item in ALL_TOOLS:
        if isinstance(item, dict) and item.get("name"):
            by_name[item["name"]] = item
    for item in unified_tool_registry.list_tools(only_available=False):
        if isinstance(item, dict) and item.get("name"):
            by_name.setdefault(item["name"], item)
    return list(by_name.values())


# ---------------------------------------------------------------------------
# P5.1: ChatToolRouter <= 16 cap & Domain Isolation
# ---------------------------------------------------------------------------


def test_p5_1_chat_tool_router_domain_isolation_and_16_tool_cap() -> None:
    """ChatToolRouter enforces <= 16 tools per turn and strict domain isolation."""
    router = ChatToolRouter(_merged_tool_catalog())

    trading_tools = router.route_tools_for_query(
        "Check XAUUSD SMC order blocks, structure breaks, and MTF levels",
        domain="trading",
    )
    trading_names = [t["name"] for t in trading_tools]
    assert 1 <= len(trading_names) <= 16
    assert len(trading_names) == len(set(trading_names))
    assert any(n in trading_names for n in ("get_smc_zones", "get_chart", "get_market_quote"))
    assert "apply_file_patch" not in trading_names
    assert "lsp_query" not in trading_names

    coding_tools = router.route_tools_for_query(
        "Refactor src/monika/application/agent/chat/tiers.py and run pytest",
        domain="coding",
    )
    coding_names = [t["name"] for t in coding_tools]
    assert 1 <= len(coding_names) <= 16
    assert len(coding_names) == len(set(coding_names))
    assert "read_file" in coding_names
    assert "terminal" in coding_names
    assert "propose_action" not in coding_names
    assert "get_smc_zones" not in coding_names
    assert "computer_use" not in coding_names

    cua_tools = router.route_tools_for_query("Click Save button on desktop app", domain="cua")
    cua_names = [t["name"] for t in cua_tools]
    assert 1 <= len(cua_names) <= 16
    assert "computer_use" in cua_names
    assert "propose_action" not in cua_names
    assert "get_smc_zones" not in cua_names

    research_tools = router.route_tools_for_query(
        "Research modern Bayesian calibration literature and summarize findings",
        domain="research",
    )
    research_names = [t["name"] for t in research_tools]
    assert 1 <= len(research_names) <= 16
    assert any(n in research_names for n in ("web_search", "read_url", "search_tools"))
    assert "propose_action" not in research_names
    assert "apply_file_patch" not in research_names


# ---------------------------------------------------------------------------
# P5.2: ChatAgent Streaming Deltas & Domain Prompt Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_p5_2_chat_agent_streaming_deltas_and_domain_prompt_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ChatAgent isolates coding prompts from MT5 persona and streams deltas via UnifiedAgentLoop."""
    client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [{"id": "tc_1", "name": "read_file", "arguments": {"path": "src/monika/core/foo.py"}}],
                "usage": {"input_tokens": 40, "output_tokens": 12},
            },
            {
                "content": "Inspected src/monika/core/foo.py cleanly.",
                "tool_calls": [],
                "usage": {"input_tokens": 55, "output_tokens": 18},
            },
        ]
    )

    monkeypatch.setattr("monika.application.agent.chat.coordinator.get_client_for_task", lambda role, s: client)
    monkeypatch.setattr("monika.application.agent.chat.coordinator.get_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr("monika.application.agent.chat.streaming.get_session", lambda: _FakeSessionCtx())

    rec_exec = _RecordingExecutor({"read_file": "def foo(): return 42"})
    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_executor.ToolExecutor",
        lambda *args, **kwargs: rec_exec,
    )

    agent = ChatAgent(settings={"agent": {"enable_dynamic_routing": True}}, user_id="cli_dev", interface="cli")

    dom, role = agent._resolve_domain_intent("perbaiki bug di src/monika/core/foo.py")
    assert (dom, role) == ("coding", "coding_agent")

    built = await agent._build_system_prompt(
        _FakeAsyncSession(),
        domain_profile="coding",
        task_role="coding_agent",
        client=client,
    )
    prompt_text = "\n".join(built) if isinstance(built, tuple) else built
    assert "MT5 Trading Agent" not in prompt_text
    assert "Paper Trading & Portfolio Snapshot" not in prompt_text

    deltas: List[str] = []

    async def _on_delta(chunk: str) -> None:
        deltas.append(chunk)

    reply, proposed_action = await agent._handle_token_callback_stream(
        user_message="tolong perbaiki bug di src/monika/core/foo.py",
        token_callback=_on_delta,
        session_id="cli:dev_test",
    )

    assert proposed_action is None
    assert "Inspected src/monika/core/foo.py cleanly." in reply
    assert "".join(deltas).strip() != ""
    assert any(t_name == "read_file" for t_name, _ in rec_exec.executed)


# ---------------------------------------------------------------------------
# P5.3: Gateway /v1/chat/completions Multi-Turn, Tools, Usage & Live SSE
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_p5_3_gateway_chat_completions_multiturn_tools_usage_and_sse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gateway /v1/chat/completions runs UnifiedAgentLoop with multi-turn history, usage, and SSE."""
    client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [{"id": "gw_tc_1", "name": "get_system_health", "arguments": {}}],
                "usage": {"input_tokens": 110, "output_tokens": 20, "cached_tokens": 30},
            },
            {
                "content": "System health verified nominal across all components.",
                "tool_calls": [],
                "usage": {"input_tokens": 140, "output_tokens": 25, "cached_tokens": 40},
            },
            {
                "content": "Streaming Gateway response complete.",
                "tool_calls": [],
                "usage": {"input_tokens": 60, "output_tokens": 12},
            },
        ]
    )
    monkeypatch.setattr("monika.application.agent.chat.coordinator.get_client_for_task", lambda role, s: client)
    monkeypatch.setattr("monika.infrastructure.database.db.get_session", lambda: _FakeSessionCtx())

    rec_exec = _RecordingExecutor({"get_system_health": {"healthy": True, "uptime_s": 999}})
    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_executor.ToolExecutor",
        lambda *args, **kwargs: rec_exec,
    )

    real_agent = ChatAgent(settings={}, user_id="api_client", is_admin=True, interface="cli")
    GatewayAgentRuntime.reset()
    monkeypatch.setattr(
        GatewayAgentRuntime,
        "get_default_chat_agent",
        classmethod(lambda cls, is_admin=False, session_id=None: real_agent),
    )

    try:
        with patch.dict(os.environ, {"DASHBOARD_API_KEY": "test-gw-key"}):
            async with httpx.AsyncClient(
                transport=ASGITransport(app=api_server_app),
                base_url="http://test",
            ) as http_client:
                resp = await http_client.post(
                    "/v1/chat/completions",
                    headers={"X-API-Key": "test-gw-key", "X-Session-ID": "gw_sess_1"},
                    json={
                        "model": "monika-default",
                        "tool_choice": "auto",
                        "messages": [
                            {"role": "system", "content": "Be concise."},
                            {"role": "user", "content": "Previous check question"},
                            {"role": "assistant", "content": "Previous check answer"},
                            {"role": "user", "content": "Check current /status health now"},
                        ],
                    },
                )
                assert resp.status_code == 200
                payload = resp.json()
                assert payload["choices"][0]["message"]["content"] == (
                    "System health verified nominal across all components."
                )
                assert payload["usage"]["prompt_tokens"] == 250
                assert payload["usage"]["completion_tokens"] == 45
                assert payload["usage"]["total_tokens"] == 295
                assert payload["usage"]["prompt_tokens_details"]["cached_tokens"] == 70
                assert any(name == "get_system_health" for name, _ in rec_exec.executed)
                first_call_msgs = client.calls[0]["messages"]
                assert any("Previous check question" in str(m.get("content", "")) for m in first_call_msgs)
                assert any("Previous check answer" in str(m.get("content", "")) for m in first_call_msgs)

                stream_resp = await http_client.post(
                    "/v1/chat/completions",
                    headers={"X-API-Key": "test-gw-key", "X-Session-ID": "gw_sess_1"},
                    json={
                        "model": "monika-default",
                        "stream": True,
                        "messages": [{"role": "user", "content": "Halo Monika"}],
                    },
                )
                assert stream_resp.status_code == 200
                body = stream_resp.text
                assert "data: " in body
                assert "Streaming Gateway response complete." in body
                assert "[DONE]" in body
    finally:
        GatewayAgentRuntime.reset()


# ---------------------------------------------------------------------------
# P5.3: ACP Server Coding Prompt, History, Permissions & Broker-Write Block
# ---------------------------------------------------------------------------


def test_p5_3_acp_server_coding_prompt_history_permission_and_broker_block(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AcpServer uses UnifiedAgentLoop with coding prompt, history persistence, permission gate, and broker block."""
    target_file = tmp_path / "sample.py"
    target_file.write_text("value = 1\n", encoding="utf-8")

    client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [
                    {"id": "acp_bw", "name": "propose_action", "arguments": {"action_type": "buy", "params": {}}},
                    {
                        "id": "acp_wr",
                        "name": "write_file",
                        "arguments": {"path": str(target_file), "content": "value = 2\n"},
                    },
                ],
                "usage": {"input_tokens": 50, "output_tokens": 20},
            },
            {
                "content": "Broker write blocked and denied write respected.",
                "tool_calls": [],
                "usage": {"input_tokens": 45, "output_tokens": 12},
            },
        ]
    )
    loop = UnifiedAgentLoop(llm_client=client, tool_executor=None, settings={}, max_tool_turns=5)
    server = AcpServer(unified_loop=loop, settings={})
    server.enable_permission_prompts = True

    notifications: List[tuple[str, Dict[str, Any]]] = []
    responses: List[Dict[str, Any]] = []
    perm_requests: List[tuple[str, Dict[str, Any]]] = []

    monkeypatch.setattr(server, "send_notification", lambda m, p=None: notifications.append((m, dict(p or {}))))
    monkeypatch.setattr(
        server,
        "send_response",
        lambda rid, result=None, error=None: responses.append({"id": rid, "result": result, "error": error}),
    )

    def _deny_permission(method: str, params: Any = None) -> str:
        req_id = f"monika_req_{len(perm_requests) + 1}"
        with server._lock:
            ev = threading.Event()
            server._pending_client_requests[req_id] = {"event": ev, "result": None, "error": None}
        perm_requests.append((method, dict(params or {})))
        server._handle_client_response(req_id, {"decision": "deny"}, None)
        return req_id

    monkeypatch.setattr(server, "send_request", _deny_permission)

    server._handle_new_session("req_new", {"session_id": "acp_coding_1", "cwd": str(tmp_path)})
    cancel_ev = threading.Event()
    server._run_prompt_worker("acp_coding_1", "Inspect sample.py safely", cancel_ev)

    assert len(client.calls) == 2
    assert "propose_action" not in client.calls[0]["tools"]
    # Broker write was blocked fail-closed in turn 1 tool results passed to turn 2; write_file denied via permission prompt
    turn2_blob = json.dumps(client.calls[1]["messages"])
    assert "BLOCKED" in turn2_blob.upper() or "SECURITY" in turn2_blob.upper()
    assert target_file.read_text(encoding="utf-8") == "value = 1\n"
    assert any(m == "request_permission" for m, _ in perm_requests)
    assert any(m == "text_delta" for m, _ in notifications)
    assert any(m == "turn_complete" and p.get("status") == "completed" for m, p in notifications)
    hist = server._sessions["acp_coding_1"]["history"]
    assert len(hist) == 2
    assert hist[0]["role"] == "user"
    assert hist[1]["role"] == "assistant"
    assert "Broker write blocked" in hist[1]["content"]


# ---------------------------------------------------------------------------
# P5.3: UnifiedCronEngine Capability Scopes & Fail-Closed Tool Filtering
# ---------------------------------------------------------------------------


def test_p5_3_unified_cron_capability_scopes_and_fail_closed_tool_filtering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """UnifiedCronEngine rejects unsafe capability scopes and filters mutating/broker tools."""
    assert ALLOWED_CRON_CAPABILITY_SCOPES == frozenset({"read_only", "analysis_only", "coding_readonly"})
    db_path = str(tmp_path / "cron_test.db")
    engine = UnifiedCronEngine(db_path=db_path)

    with pytest.raises(ValueError, match="capability_scope"):
        engine.register_job(
            job_id="unsafe_cron_job",
            schedule_expression="every 1 hour",
            prompt="Place order",
            capability_scope="broker_write",
        )

    client = _ScriptedLoopClient(
        [
            {
                "content": "Cron market scan completed safely.",
                "tool_calls": [],
                "usage": {"input_tokens": 35, "output_tokens": 11},
            }
        ]
    )
    monkeypatch.setattr("monika.infrastructure.providers.llm_factory.get_client_for_task", lambda role, s: client)
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {})
    monkeypatch.setattr("monika.infrastructure.database.db.get_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_executor.ToolExecutor",
        lambda *args, **kwargs: _RecordingExecutor(),
    )

    job = engine.register_job(
        job_id="safe_analysis_cron",
        schedule_expression="every 1 hour",
        prompt="Summarize EURUSD macro regime",
        task_role="deep_research",
        capability_scope="analysis_only",
        target_delivery="session",
        target_destination="cron_outbox_test",
    )
    assert job.capability_scope == "analysis_only"
    assert job.task_role == "deep_research"

    engine._dispatch_job(job)

    assert len(client.calls) == 1
    passed_tools = client.calls[0]["tools"]
    assert len(passed_tools) > 0
    for t_name in passed_tools:
        assert not is_broker_write_tool(t_name)
        assert not is_mutating_mcp_tool(t_name)
        assert t_name not in FILE_WRITE_TOOLS

    updated = engine.get_job("safe_analysis_cron")
    assert updated is not None
    assert updated.last_exit_code == 0
    assert "Cron market scan completed safely." in (updated.last_output or "")
    assert updated.pending_slot is False


# ---------------------------------------------------------------------------
# P5.3: MacroJudge, InvestmentJudge Prefix Invariance & Benchmark Invoker
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_p5_3_judges_and_benchmark_invoker_unified_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """MacroJudge, InvestmentJudge (with static prefix invariance), and invoke_chat run on UnifiedAgentLoop."""
    macro_client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [{"id": "mj_1", "name": "get_economic_calendar", "arguments": {"currency": "USD"}}],
                "usage": {"input_tokens": 60, "output_tokens": 15},
            },
            {
                "content": json.dumps(
                    {
                        "bull_arguments_score": 8,
                        "bear_arguments_score": 4,
                        "rationale": "USD macro surprises remain supportive after calendar check.",
                        "winner": "RISK_OFF_USD_BULL",
                        "dxy_bias": "BULLISH",
                        "risk_asset_bias": "BEARISH",
                        "escalation_required": False,
                    }
                ),
                "tool_calls": [],
                "usage": {"input_tokens": 80, "output_tokens": 30},
            },
        ]
    )
    macro_exec = _RecordingExecutor({"get_economic_calendar": {"events": [{"title": "CPI", "actual": "3.1%"}]}})
    monkeypatch.setattr("monika.application.analysis.debate.macro_judge.get_client_for_task", lambda t, s: macro_client)

    macro_out = await run_macro_judge(
        bull_thesis={"thesis": "USD strong"},
        bear_thesis={"thesis": "USD weak"},
        context="Macro context",
        settings={"analysis": {"agentic": {"enabled": True}}},
        tool_executor=macro_exec,
    )
    assert macro_out["winner"] == "RISK_OFF_USD_BULL"
    assert any(t == "get_economic_calendar" for t, _ in macro_exec.executed)

    canonical_prefix = CacheBreakpointManager.get_canonical_debate_system_prompt()
    judge_client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [{"id": "ij_1", "name": "get_market_quote", "arguments": {"symbol": "EURUSD"}}],
                "usage": {"input_tokens": 70, "output_tokens": 12},
            },
            {
                "content": json.dumps(
                    {
                        "final_decision": "execute",
                        "decision": "buy",
                        "confidence": 0.78,
                        "risk_multiplier": 1.0,
                        "thesis_winner": "BULL",
                        "reason": "Trend confirmed by live quote.",
                    }
                ),
                "tool_calls": [],
                "usage": {"input_tokens": 90, "output_tokens": 25},
            },
            {
                "content": json.dumps(
                    {
                        "final_decision": "avoid",
                        "decision": "wait",
                        "confidence": 0.40,
                        "risk_multiplier": 0.0,
                        "thesis_winner": "BEAR",
                        "reason": "High VIX shock veto.",
                    }
                ),
                "tool_calls": [],
                "usage": {"input_tokens": 90, "output_tokens": 25},
            },
        ]
    )
    judge_exec = _RecordingExecutor({"get_market_quote": {"bid": 1.084, "ask": 1.0841}})

    res_eur = await evaluate_debate(
        client=judge_client,
        symbol="EURUSD",
        original_context={"symbol": "EURUSD", "decision": "buy", "market_regime": "trending", "vix": 14.0},
        bull_claim={"thesis": "H4 trend intact", "strength_score": 8.0},
        bear_dissent={"counter_thesis": "Minor pullback risk", "risk_severity": 3.0},
        tool_executor=judge_exec,
    )
    res_xau = await evaluate_debate(
        client=judge_client,
        symbol="XAUUSD",
        original_context={"symbol": "XAUUSD", "decision": "buy", "market_regime": "volatile", "vix": 31.0},
        bull_claim={"thesis": "Breakout", "strength_score": 6.0},
        bear_dissent={"counter_thesis": "VIX shock", "risk_severity": 8.5},
        tool_executor=judge_exec,
    )
    assert res_eur["final_decision"] == "execute"
    assert res_xau["final_decision"] == "avoid"
    # Canonical static debate prefix remains identical across calls and regimes
    assert judge_client.calls[0]["system_prompt"].startswith(canonical_prefix)
    assert judge_client.calls[0]["system_prompt"] == judge_client.calls[1]["system_prompt"]
    assert judge_client.calls[1]["system_prompt"] == judge_client.calls[2]["system_prompt"]

    inv_client = _ScriptedLoopClient(
        [
            {
                "content": "Benchmark UnifiedAgentLoop answer.",
                "tool_calls": [],
                "usage": {"input_tokens": 22, "output_tokens": 7},
            }
        ]
    )
    monkeypatch.setattr("monika.application.benchmark.invoker.make_client", lambda m, s, **kw: inv_client)
    inv_res = await invoke_chat(
        model_name="gpt-5-mini",
        settings={},
        system_prompt="You are a concise analyst.",
        history=[{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}],
        message="Confirm ready state",
        tools=[],
    )
    assert inv_res.error is None
    assert "Benchmark UnifiedAgentLoop answer." in str(inv_res.raw_output)
    assert inv_res.input_tokens == 22
    assert inv_res.output_tokens == 7
