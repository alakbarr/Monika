"""Regression tests verifying Phase P0 agent security, loop wiring, and runtime invariants."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest
import yaml

from monika.application.agent.harness.physical_deliverable_gate import PhysicalDeliverableGate
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.stall_guard import StallGuard
from monika.application.agent.harness.tool_repair import repair_tool_name
from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.agent.harness.turn_state import TurnState
from monika.application.analysis.tools.domain.computer_use_tool import (
    _SNAPSHOT_METADATA,
    get_snapshot_metadata_store,
    record_snapshot_metadata,
)
from monika.application.analysis.tools.domain.file_tools import get_file_patch_engine
from monika.application.analysis.tools.domain.terminal_tools import get_terminal_process_engine
from monika.application.analysis.tools.file_patch_engine import (
    _OBSERVED_FILES,
    _get_observed_files_store,
    record_file_observation,
)
from monika.application.analysis.tools.session_scope import (
    DEFAULT_TOOL_SESSION_ID,
    bind_tool_session_id,
    reset_tool_session_id,
    resolve_tool_session_id,
)
from monika.application.analysis.tools.tool_guardrails import MandatorySizingGuard
from monika.application.analysis.validators.adjudication_verifier import (
    _deterministic_adjudication_audit,
    verify_adjudication,
)
from monika.application.graph.team_compiler import TeamCompiler
from monika.core.config.profile_applicator import ALL_TASK_ROLES
from monika.core.config.role_profiles import ROLE_CAPABILITY_PROFILES
from monika.core.security.tool_classification import (
    FILE_WRITE_TOOLS,
    MUTATING_ACTIONS_MAP,
    is_mutating_mcp_tool,
    is_safe_read_only_terminal,
)
from monika.infrastructure.providers.base_provider import BaseLLMClient
from monika.infrastructure.providers.llm_factory import ROLE_ALIASES, FallbackClientWrapper, LLMFactory


class _ScriptedLoopClient:
    """Minimal async LLM client stub without AsyncMock unawaited coroutine leaks."""

    def __init__(self, responses: List[Dict[str, Any]], provider: str = "openai", model: str = "gpt-test") -> None:
        self._responses = list(responses)
        self.calls: List[Dict[str, Any]] = []
        self.saved_usage: List[Dict[str, Any]] = []
        self.provider = provider
        self.model = model
        self.provider_name = provider
        self.model_name = model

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
                "tools": list(tools),
                "system_prompt": system_prompt,
                "tool_choice": tool_choice,
            }
        )
        if not self._responses:
            return {"content": "done", "tool_calls": [], "usage": {"input_tokens": 10, "output_tokens": 5}}
        return self._responses.pop(0)


class _RecordingToolExecutor:
    """Simple async tool executor recording executed calls cleanly."""

    def __init__(self, outputs: Optional[Dict[str, Any]] = None, prefetch: Optional[set[str]] = None) -> None:
        self.outputs = dict(outputs or {})
        self.prefetch_satisfied_tools = set(prefetch or set())
        self.executed: List[tuple[str, Dict[str, Any]]] = []

    async def execute(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        session: Any = None,
    ) -> Dict[str, Any]:
        self.executed.append((tool_name, dict(arguments)))
        val = self.outputs.get(tool_name, {"status": "ok", "tool": tool_name})
        return val(arguments) if callable(val) else val


class _DummyProvider(BaseLLMClient):
    """Concrete BaseLLMClient subclass verifying generate_text does not mutate instance state."""

    def __init__(self) -> None:
        super().__init__(model="dummy-model", max_tokens=2048)
        self.seen_max_tokens: List[Optional[int]] = []

    async def generate(
        self,
        prompt: str,
        system: str = "",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        self.seen_max_tokens.append(max_tokens)
        return "ok"

    async def classify_json(
        self,
        prompt: str,
        system: str = "",
        schema: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        return {}

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
    ) -> Dict[str, Any]:
        return {}


# ---------------------------------------------------------------------------
# P0.1: SafetyFortress, Tool Classification, and MandatorySizingGuard
# ---------------------------------------------------------------------------


def test_tool_classification_helpers_and_mandatory_sizing_guard():
    assert "patch_source_file" in FILE_WRITE_TOOLS
    assert MUTATING_ACTIONS_MAP["place_order"] == "place_order"
    assert is_safe_read_only_terminal("git status") is True
    assert is_safe_read_only_terminal("cat .env") is False
    assert is_safe_read_only_terminal("pytest -q") is False
    assert is_mutating_mcp_tool("mcp_mt5_get_rates") is False
    assert is_mutating_mcp_tool("mcp_mt5_place_order") is True

    guard = MandatorySizingGuard()
    assert not guard.evaluate("place_order", {"symbol": "XAUUSD", "action": "BUY"}).allowed
    assert guard.evaluate(
        "place_order",
        {"symbol": "XAUUSD", "action": "BUY", "volume": 0.05},
        context={"equity": 1000.0},
    ).allowed
    assert guard.evaluate(
        "place_order",
        {"symbol": "XAUUSD", "action": "BUY", "risk_pct": 1.0},
        context={"equity": 1000.0},
    ).allowed


@pytest.mark.asyncio
async def test_unified_loop_safety_fortress_blocks_hardline_and_fails_closed_on_approval(tmp_path: Path):
    target_file = tmp_path / "sample.py"
    target_file.write_text("x = 1\n", encoding="utf-8")

    # 1. Hardline command blocked + .env write blocked + terminal exec without approval blocked
    responses = [
        {
            "content": "",
            "tool_calls": [
                {"id": "c1", "name": "terminal", "arguments": {"action": "exec", "command": "rm -rf /"}},
                {"id": "c2", "name": "write_file", "arguments": {"filepath": ".env", "content": "SECRET=1"}},
                {"id": "c3", "name": "terminal", "arguments": {"action": "exec", "command": "pytest tests/"}},
            ],
        },
        {"content": "blocked cleanly", "tool_calls": []},
    ]
    client = _ScriptedLoopClient(responses)
    executor = _RecordingToolExecutor()
    loop = UnifiedAgentLoop(llm_client=client, tool_executor=executor, settings={"safety": {"require_approval": True}})
    tools = [
        {"name": "terminal", "description": "term", "input_schema": {"type": "object"}},
        {"name": "write_file", "description": "write", "input_schema": {"type": "object"}},
    ]

    result = await loop.run_loop(
        session=None,
        system_prompt="You are helpful.",
        messages=[{"role": "user", "content": "Run commands"}],
        tools=tools,
        stage_name="coding",
        max_turns=3,
    )

    assert result.success is True
    assert executor.executed == []

    # 2. Mutating terminal allowed when explicit approval callback returns True
    approved_calls: List[tuple[str, str]] = []
    client_ok = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [
                    {"id": "c4", "name": "terminal", "arguments": {"action": "exec", "command": "pytest -q"}}
                ],
            },
            {"content": "verified", "tool_calls": []},
        ]
    )
    executor_ok = _RecordingToolExecutor()
    loop_ok = UnifiedAgentLoop(
        llm_client=client_ok,
        tool_executor=executor_ok,
        approval_callback=lambda name, action_type, _args: approved_calls.append((name, action_type)) or True,
        require_approval=True,
    )
    result_ok = await loop_ok.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "Run pytest"}],
        tools=tools,
        stage_name="coding",
        max_turns=3,
    )
    assert result_ok.success is True
    assert approved_calls == [("execute_terminal_command", "Execute mutating terminal command: pytest -q")]
    assert executor_ok.executed == [("terminal", {"action": "exec", "command": "pytest -q"})]


@pytest.mark.asyncio
async def test_unified_loop_guardrail_controller_enforces_read_before_mutate(tmp_path: Path):
    existing = tmp_path / "existing.py"
    existing.write_text("x = 1\n", encoding="utf-8")
    target_path = str(existing)

    client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "name": "patch_source_file",
                        "arguments": {"filepath": target_path, "search_block": "x = 1", "replace_block": "x = 2"},
                    }
                ],
            },
            {
                "content": "",
                "tool_calls": [{"id": "c2", "name": "read_file", "arguments": {"filepath": target_path}}],
            },
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c3",
                        "name": "patch_source_file",
                        "arguments": {"filepath": target_path, "search_block": "x = 1", "replace_block": "x = 2"},
                    },
                    {"id": "c4", "name": "run_verification_gate", "arguments": {}},
                ],
            },
            {"content": "edited after reading", "tool_calls": []},
        ]
    )
    executor = _RecordingToolExecutor(
        outputs={
            "read_file": {"status": "ok", "content": "x = 1\n"},
            "patch_source_file": {"status": "ok"},
            "run_verification_gate": {"status": "passed", "exit_code": 0},
        }
    )
    loop = UnifiedAgentLoop(llm_client=client, tool_executor=executor, require_approval=False)
    tools = [
        {"name": "patch_source_file", "description": "patch", "input_schema": {"type": "object"}},
        {"name": "read_file", "description": "read", "input_schema": {"type": "object"}},
        {"name": "run_verification_gate", "description": "verify", "input_schema": {"type": "object"}},
    ]

    result = await loop.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "Edit file"}],
        tools=tools,
        stage_name="coding",
        max_turns=5,
    )
    assert result.success is True
    # First patch was blocked (never reached executor); only read -> patch -> verify executed
    assert [name for name, _args in executor.executed] == [
        "read_file",
        "patch_source_file",
        "run_verification_gate",
    ]
    assert "READ-BEFORE-MUTATE" in json.dumps(result.context_messages)


# ---------------------------------------------------------------------------
# P0.2: UnifiedAgentLoop Wiring Fixes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unified_loop_p02_wiring_invariants():
    client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [{"id": "t1", "name": "read_file", "arguments": {"filepath": "a.py"}}],
                "usage": {"input_tokens": 100, "output_tokens": 25},
            },
            {
                "content": "Analysis complete with details.",
                "tool_calls": [],
                "usage": {"input_tokens": 150, "output_tokens": 40},
            },
        ]
    )
    large_payload = "X" * 12000
    executor = _RecordingToolExecutor(
        outputs={"read_file": {"status": "ok", "content": large_payload}},
        prefetch={"get_market_data"},
    )
    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=executor,
        task_role="technical_analyst",
        settings={"max_tool_result_chars": 500},
    )
    loop.stall_guard = StallGuard(warning_threshold=5, force_terminate_threshold=8)
    loop.stall_guard.consecutive_read_count = 4

    tools = [
        {"name": "read_file", "description": "read", "input_schema": {"type": "object"}},
        {"name": "submit_asset_analysis", "description": "submit", "input_schema": {"type": "object"}},
    ]

    result = await loop.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "Analyze"}],
        tools=tools,
        stage_name="general",
        max_turns=4,
    )

    assert result.success is True
    # Stall guard was reset at run_loop start then counted 1 read call (not 4 + 1 = 5)
    assert loop.stall_guard.warning_threshold == 5
    assert loop.stall_guard.consecutive_read_count == 1
    assert client.calls[0]["tool_choice"] is None
    # Telemetry attributed to self.task_role rather than stage_name
    assert client.saved_usage and client.saved_usage[0]["task_role"] == "technical_analyst"
    # Tool output pruned cleanly below the oversized raw payload
    tool_msgs = [m for m in result.context_messages if m.get("role") == "user" and isinstance(m.get("content"), list)]
    assert tool_msgs
    tool_result_text = str(tool_msgs[0]["content"][0]["content"])
    assert len(tool_result_text) < 2000

    # Authentic _next_turn_tool_choice forwarding: TurnStopAuditor sets it when mandatory tool is omitted on Turn 1
    tc_client = _ScriptedLoopClient(
        [
            {"content": "Skipping tool by mistake", "tool_calls": []},
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "m1",
                        "name": "submit_asset_analysis",
                        "arguments": {"decision": "WAIT", "ssvp_rationale": "contradiction"},
                    }
                ],
            },
            {"content": "Submitted.", "tool_calls": []},
        ]
    )
    tc_exec = _RecordingToolExecutor(outputs={"submit_asset_analysis": {"status": "saved", "decision": "WAIT"}})
    tc_loop = UnifiedAgentLoop(llm_client=tc_client, tool_executor=tc_exec)
    await tc_loop.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "Analyze EURUSD"}],
        tools=[{"name": "submit_asset_analysis", "description": "submit", "input_schema": {"type": "object"}}],
        stage_name="per_asset_EURUSD",
        max_turns=4,
    )
    assert tc_client.calls[0]["tool_choice"] is None
    assert tc_client.calls[1]["tool_choice"] == {"type": "function", "function": {"name": "submit_asset_analysis"}}
    assert tc_loop._next_turn_tool_choice is None

    # executor.prefetch_satisfied_tools bypasses Turn-1 submit WAIT anti-laziness nudge
    prefetch_client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [{"id": "s1", "name": "submit_asset_analysis", "arguments": {"decision": "WAIT"}}],
            },
            {"content": "submitted wait cleanly", "tool_calls": []},
        ]
    )
    prefetch_exec = _RecordingToolExecutor(
        outputs={"submit_asset_analysis": {"status": "saved", "decision": "WAIT"}},
        prefetch={"get_market_data"},
    )
    prefetch_loop = UnifiedAgentLoop(llm_client=prefetch_client, tool_executor=prefetch_exec)
    await prefetch_loop.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "Analyze EURUSD"}],
        tools=[{"name": "submit_asset_analysis", "description": "submit", "input_schema": {"type": "object"}}],
        stage_name="per_asset_EURUSD",
        max_turns=3,
    )
    assert prefetch_exec.executed == [("submit_asset_analysis", {"decision": "WAIT"})]


@pytest.mark.asyncio
async def test_unified_loop_fallback_swap_and_mandatory_followup_queue(monkeypatch: pytest.MonkeyPatch):
    async def _noop_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)

    class _FailingPrimaryClient:
        provider = "openai"
        model = "primary-m"

        async def run_tool_agent(
            self,
            messages: list,
            tools: list,
            system_prompt: Any,
            tool_choice: Any = None,
        ) -> Dict[str, Any]:
            raise RuntimeError("primary overloaded")

    fallback = _ScriptedLoopClient(
        [{"content": "recovered via fallback", "tool_calls": []}],
        provider="anthropic",
        model="claude-fallback",
    )
    loop = UnifiedAgentLoop(llm_client=_FailingPrimaryClient(), fallback_client=fallback)
    res = await loop.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "hello"}],
        tools=[],
        stage_name="general",
        max_turns=2,
    )
    assert res.success is True
    assert "recovered via fallback" in res.final_text
    assert loop._fallback_used is True

    # Mandatory tool completion must still drain queued follow-ups before terminating
    mandatory_client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "m1",
                        "name": "submit_asset_analysis",
                        "arguments": {"decision": "WAIT", "ssvp_rationale": "contradiction"},
                    }
                ],
            },
            {"content": "handled followup", "tool_calls": []},
        ]
    )
    mandatory_exec = _RecordingToolExecutor(outputs={"submit_asset_analysis": {"status": "saved", "decision": "WAIT"}})
    mandatory_loop = UnifiedAgentLoop(llm_client=mandatory_client, tool_executor=mandatory_exec)
    mandatory_loop._follow_up_queue.append("Please double check confluence score.")
    m_res = await mandatory_loop.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "Analyze EURUSD"}],
        tools=[{"name": "submit_asset_analysis", "description": "submit", "input_schema": {"type": "object"}}],
        stage_name="per_asset_EURUSD",
        max_turns=4,
    )
    assert m_res.success is True
    assert len(mandatory_client.calls) == 2
    assert list(mandatory_loop._follow_up_queue) == []


# ---------------------------------------------------------------------------
# P0.3: Non-blocking Async PhysicalDeliverableGate + TurnStopAuditor
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_physical_deliverable_gate_and_turn_stop_auditor_async(tmp_path: Path):
    gate = PhysicalDeliverableGate(workspace_root=str(tmp_path))
    snap = await gate.capture_git_snapshot_async()
    assert snap is None or isinstance(snap, set)

    verdict_audit = await gate.audit_claimed_completion_async("All done with tests.", touched_files=None)
    assert verdict_audit.is_valid is True

    verdict_missing = await gate.audit_claimed_completion_async(
        "Created file output/missing.txt",
        touched_files=[str(tmp_path / "missing.txt")],
    )
    assert verdict_missing.is_valid is False

    loop = UnifiedAgentLoop(llm_client=_ScriptedLoopClient([]))
    turn_state = TurnState(turn_id="t1", session_id="s1", user_prompt="hi")
    stop_verdict = await TurnStopAuditor.audit_completion_async(
        harness=loop,
        current_messages=[{"role": "user", "content": "hi"}],
        final_text="Here is your clear direct answer.",
        stage_name="general",
        stage_symbol=None,
        turns=1,
        effective_max_turns=4,
        called_tools=set(),
        unpersisted_validation_failures=set(),
        turn_state=turn_state,
        tool_calls_made=0,
        emergency_recovery_turns_used=0,
        max_emergency_recovery_turns=1,
    )
    assert stop_verdict.can_break is True


# ---------------------------------------------------------------------------
# P0.4: Crypto Desk YAML + TeamCompiler.validate_role_tools
# ---------------------------------------------------------------------------


def test_team_compiler_validates_crypto_desk_tools_cleanly():
    repo_root = Path(__file__).resolve().parents[5]
    yaml_path = repo_root / "src/monika/application/graph/presets/crypto_trading_desk.yaml"
    preset = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    roles = preset.get("roles", [])
    assert roles
    for role in roles:
        expected_tools = list(role.get("tools", []))
        validated = TeamCompiler.validate_role_tools(expected_tools, strict=True)
        assert validated == expected_tools, f"Mismatch for role {role.get('id')}"

    assert TeamCompiler.validate_role_tools(["nonexistent_phantom_tool_xyz"], strict=False) == []
    with pytest.raises(ValueError, match="nonexistent_phantom_tool_xyz"):
        TeamCompiler.validate_role_tools(["nonexistent_phantom_tool_xyz"], strict=True)


# ---------------------------------------------------------------------------
# P0.5: Tool Repair & Fail-Closed Unparseable Tool Arguments
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_repair_and_fail_closed_invalid_tool_args():
    assert repair_tool_name("run_shell") == "terminal"

    parsed = UnifiedAgentLoop._parse_raw_arguments("{not valid json at all ::::")
    assert "__parse_error__" in parsed

    client = _ScriptedLoopClient(
        [
            {"content": "", "tool_calls": [{"id": "bad1", "name": "read_file", "arguments": "{broken json ::::"}]},
            {"content": "repaired after tool error", "tool_calls": []},
        ]
    )
    executor = _RecordingToolExecutor()
    loop = UnifiedAgentLoop(llm_client=client, tool_executor=executor)
    res = await loop.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "read file"}],
        tools=[{"name": "read_file", "description": "read", "input_schema": {"type": "object"}}],
        stage_name="coding",
        max_turns=3,
    )
    assert res.success is True
    assert executor.executed == []
    serialized = json.dumps(res.context_messages)
    assert "invalid_tool_arguments" in serialized
    assert "Malformed JSON arguments for 'read_file'" in serialized


# ---------------------------------------------------------------------------
# P0.6: Provider Non-Mutation, Fallback Wrapper Shallow Copy, Settings Hygiene
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_provider_and_fallback_wrapper_isolation_and_config_hygiene(monkeypatch: pytest.MonkeyPatch):
    provider = _DummyProvider()
    assert provider.max_tokens == 2048
    await provider.generate_text("sys", "hi", max_tokens=512)
    assert provider.seen_max_tokens == [512]
    assert provider.max_tokens == 2048

    shared_cached = {"bias": "BULLISH", "score": 80}

    class _CachedPrimaryClient:
        async def classify_json(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
            return shared_cached

    settings = {
        "llm": {
            "providers": {"anthropic": {"enabled": True}, "gemini": {"enabled": True}},
            "model_catalog": {
                "claude-sonnet-5": {"provider": "anthropic"},
                "gemini-2.5-flash": {"provider": "gemini"},
            },
            "task_roles": {"test_role": {"primary": "claude-sonnet-5", "fallback_1": "gemini-2.5-flash"}},
        }
    }
    factory = LLMFactory(settings)
    monkeypatch.setattr(factory, "_create_client_instance", lambda *_args, **_kwargs: _CachedPrimaryClient())
    wrapper = FallbackClientWrapper(
        factory=factory,
        primary="claude-sonnet-5",
        fallbacks=["gemini-2.5-flash"],
        role_config={"max_tokens": 1000},
        task_role="test_role",
    )
    out = await wrapper.classify_json("sys", "user", {"type": "object"})
    assert out is not shared_cached
    assert out["model_used"] == "claude-sonnet-5"
    assert "model_used" not in shared_cached
    assert hasattr(wrapper, "_background_tasks")

    repo_root = Path(__file__).resolve().parents[5]
    cfg = yaml.safe_load((repo_root / "config/settings.example.yaml").read_text(encoding="utf-8"))
    for role_name in (
        "decision_news_realtime",
        "decision_trigger_validator",
        "decision_position_guard",
        "decision_chat_intent",
        "decision_exit_prescreen",
    ):
        assert cfg["llm"]["task_roles"][role_name].get("fallback_5") == "gemini-3.1-flash-lite"


# ---------------------------------------------------------------------------
# P0.7: Concurrent Session-Scoped FS / Terminal / CUA Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_scoped_tool_state_isolation(tmp_path: Path):
    assert resolve_tool_session_id() == DEFAULT_TOOL_SESSION_ID
    assert _get_observed_files_store() is _OBSERVED_FILES
    assert get_snapshot_metadata_store() is _SNAPSHOT_METADATA

    path_a = tmp_path / "a.py"
    path_b = tmp_path / "b.py"
    path_a.write_text("a = 1\n", encoding="utf-8")
    path_b.write_text("b = 2\n", encoding="utf-8")
    file_a = str(path_a)
    file_b = str(path_b)

    async def _session_worker(sid: str, target_file: str, snap_id: str) -> SimpleNamespace:
        surface = SessionSurface(session_id=sid)
        token = bind_tool_session_id(surface.session_id)
        try:
            await asyncio.sleep(0.01)
            engine = get_file_patch_engine()
            term = get_terminal_process_engine()
            record_file_observation(target_file, truncated=False, session_id=sid)
            record_snapshot_metadata(snap_id, hwnd=1, rect=(0, 0, 100, 100), dpi=(1.0, 1.0), session_id=sid)
            obs = _get_observed_files_store()
            snaps = get_snapshot_metadata_store()
            return SimpleNamespace(engine=engine, term=term, obs=dict(obs), snaps=set(snaps.keys()))
        finally:
            reset_tool_session_id(token)

    res_a, res_b = await asyncio.gather(
        _session_worker("sess-alpha", file_a, "snap-alpha"),
        _session_worker("sess-beta", file_b, "snap-beta"),
    )

    assert res_a.engine is not res_b.engine
    assert res_a.term is not res_b.term
    norm_a = next(iter(res_a.obs.keys()))
    norm_b = next(iter(res_b.obs.keys()))
    assert norm_a != norm_b
    assert norm_a not in res_b.obs
    assert norm_b not in res_a.obs
    assert "snap-alpha" in res_a.snaps and "snap-alpha" not in res_b.snaps
    assert "snap-beta" in res_b.snaps and "snap-beta" not in res_a.snaps
    assert norm_a not in _OBSERVED_FILES
    assert "snap-alpha" not in _SNAPSHOT_METADATA


# ---------------------------------------------------------------------------
# P0.8: Adjudication Verifier Role Separation & Fail-Closed Deterministic Audit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_adjudication_verifier_role_and_deterministic_fail_closed(monkeypatch: pytest.MonkeyPatch):
    assert "adjudication_verifier" in ALL_TASK_ROLES
    assert "adjudication_verifier" not in ROLE_ALIASES
    assert "adjudication_verifier" in ROLE_CAPABILITY_PROFILES

    det_fail = _deterministic_adjudication_audit(
        specialist_biases={"macro": "BEARISH", "technical": "BEARISH", "sentiment": "BEARISH"},
        final_decision="BUY",
        confluence_score=40,
        effective_threshold=70,
    )
    assert det_fail["has_contradiction"] is True
    assert det_fail["expected_outcome"] == "wait"

    captured_roles: List[Optional[str]] = []

    class _EmptyVerifierClient:
        async def classify_json(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
            captured_roles.append(kwargs.get("task_role"))
            return {}

    monkeypatch.setattr(
        "monika.application.analysis.validators.adjudication_verifier.get_client_for_task",
        lambda role, _settings=None: captured_roles.append(role) or _EmptyVerifierClient(),
    )
    res = await verify_adjudication(
        settings={"llm": {}},
        symbol="EURUSD",
        specialist_biases={"macro": "BEARISH", "technical": "BEARISH", "sentiment": "BEARISH"},
        specialist_confidence={"macro": 0.8, "technical": 0.8, "sentiment": 0.8},
        final_decision="BUY",
        rationale="Testing fail closed fallback",
        confluence_score=30,
        effective_threshold=70,
    )
    assert captured_roles == ["adjudication_verifier", "adjudication_verifier"]
    assert res["verdict"] == "CONTRADICTS_OWN_FRAMEWORK"


def test_startup_checker_resolves_role_aliases_cleanly():
    from monika.application.agent.startup_checks import StartupChecker
    from monika.core.config.settings import load_settings

    settings = load_settings()
    checker = StartupChecker(settings)
    ok, _warns = checker._check_task_roles()
    assert ok is True


@pytest.mark.asyncio
async def test_read_before_act_enforced_when_read_tools_equipped():
    # Case A: read tool IS equipped -> submit_asset_analysis(buy) blocked until read happens
    equipped_client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "s1",
                        "name": "submit_asset_analysis",
                        "arguments": {"symbol": "EURUSD", "decision": "buy"},
                    }
                ],
            },
            {
                "content": "",
                "tool_calls": [
                    {"id": "r1", "name": "get_price_history", "arguments": {"symbol": "EURUSD"}},
                ],
            },
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "s2",
                        "name": "submit_asset_analysis",
                        "arguments": {"symbol": "EURUSD", "decision": "buy"},
                    }
                ],
            },
        ]
    )
    executor = _RecordingToolExecutor(outputs={"submit_asset_analysis": {"status": "saved"}})
    loop_equipped = UnifiedAgentLoop(llm_client=equipped_client, tool_executor=executor, settings={})
    res_equipped = await loop_equipped.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "Analyze EURUSD"}],
        tools=[
            {"name": "get_price_history", "description": "read prices", "input_schema": {"type": "object"}},
            {"name": "submit_asset_analysis", "description": "submit", "input_schema": {"type": "object"}},
        ],
        stage_name="per_asset_EURUSD",
        max_turns=5,
    )
    assert res_equipped.success is True
    assert [n for n, _ in executor.executed] == ["get_price_history", "submit_asset_analysis"]

    # Case B: zero read tools equipped -> no impossible deadlock waiting on unavailable reads
    unequipped_client = _ScriptedLoopClient(
        [
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "s_only",
                        "name": "submit_asset_analysis",
                        "arguments": {"symbol": "EURUSD", "decision": "buy"},
                    }
                ],
            }
        ]
    )
    executor_unequipped = _RecordingToolExecutor(outputs={"submit_asset_analysis": {"status": "saved"}})
    loop_unequipped = UnifiedAgentLoop(llm_client=unequipped_client, tool_executor=executor_unequipped, settings={})
    res_unequipped = await loop_unequipped.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "Analyze EURUSD"}],
        tools=[{"name": "submit_asset_analysis", "description": "submit", "input_schema": {"type": "object"}}],
        stage_name="per_asset_EURUSD",
        max_turns=3,
    )
    assert res_unequipped.success is True
    assert [n for n, _ in executor_unequipped.executed] == ["submit_asset_analysis"]


@pytest.mark.asyncio
async def test_unified_loop_fails_closed_on_provider_error_stop_reason():
    error_client = _ScriptedLoopClient(
        [
            {
                "content": "All fallback models failed",
                "tool_calls": [],
                "stop_reason": "error",
                "usage": {"input_tokens": 0, "output_tokens": 0},
            }
        ]
    )
    loop = UnifiedAgentLoop(llm_client=error_client, tool_executor=_RecordingToolExecutor(), settings={})
    res = await loop.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "Analyze market"}],
        tools=[],
        stage_name="general",
        max_turns=2,
    )
    assert res.success is False
    assert "All fallback models failed" in (res.error or "")
