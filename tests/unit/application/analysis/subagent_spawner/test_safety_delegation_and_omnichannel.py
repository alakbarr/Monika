# ==============================================================================
# File: tests/agent/test_wave1_safety_delegation_and_omnichannel.py
# ==============================================================================

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.subagent_spawner import SubagentSpec, SubagentWorker
from monika.application.analysis.tools.domain.delegate_tool import (
    _ACTIVE_SUBAGENTS,
    DelegateTaskInput,
    _RegistrySubagentToolExecutor,
    _resolve_delegate_role_profile,
    handle_delegate_task,
)
from monika.application.analysis.tools.executor import ToolExecutor
from monika.application.skills.unified_runtime import UnifiedSkillsRuntime
from monika.core.config.profile_applicator import ALL_TASK_ROLES


class _FakeAsyncSession:
    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        res = MagicMock()
        res.scalars.return_value.all.return_value = []
        res.scalar_one_or_none.return_value = None
        return res

    def add(self, obj: Any) -> None:
        return None

    async def commit(self) -> None:
        return None


class _FakeSessionCtx:
    async def __aenter__(self) -> _FakeAsyncSession:
        return _FakeAsyncSession()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class _ScriptedClient:
    def __init__(self, responses: List[Dict[str, Any]], *, stream_chunks: OptionalList = None) -> None:
        self._responses = list(responses)
        self._stream_chunks = stream_chunks
        self.calls: List[Dict[str, Any]] = []
        self.model_name = "test-model"
        self.provider_name = "test-provider"
        self.thinking_level = "none"

    async def generate_with_tools(self, messages: Any, tools: Any, system_prompt: Any, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append({"messages": messages, "tools": tools, "system_prompt": system_prompt, **kwargs})
        if self._responses:
            return self._responses.pop(0)
        return {"content": "Done.", "tool_calls": [], "usage": {"input_tokens": 10, "output_tokens": 5}}


OptionalList = List[str] | None


class _StreamingClient:
    def __init__(self, chunks: List[str]) -> None:
        self._chunks = chunks
        self.model_name = "stream-model"
        self.provider_name = "test-provider"
        self.thinking_level = "none"
        self.stream_calls = 0

    async def generate_content(self, **kwargs: Any) -> str:
        return "".join(self._chunks)

    async def generate_content_stream(self, **kwargs: Any):
        self.stream_calls += 1
        for ch in self._chunks:
            yield ch


@pytest.mark.asyncio
async def test_wave1_submit_asset_analysis_rejects_stop_loss_bypass() -> None:
    executor = ToolExecutor(session=_FakeAsyncSession(), settings={}, symbol="XAUUSD")
    executor.called_tools.add("get_price_history")

    blocked = await executor.execute(
        "submit_asset_analysis",
        {
            "symbol": "XAUUSD",
            "decision": "buy",
            "entry_price": 2500.0,
            "stop_loss": 2490.0,
            "take_profit": 2520.0,
        },
    )
    assert blocked["status"] == "blocked"
    assert blocked["error_type"] == "MandatoryToolViolation"

    # Pre-verified bracket still passes mandatory sizing gate
    executor.domain_handlers = MagicMock()
    executor.domain_handlers.handle_submit_asset_analysis = AsyncMock(return_value={"status": "saved"})
    allowed = await executor.execute(
        "submit_asset_analysis",
        {
            "symbol": "XAUUSD",
            "decision": "buy",
            "adopted_bracket": "LONG_OPTION_A",
            "entry_price": 2500.0,
            "stop_loss": 2490.0,
            "take_profit": 2520.0,
        },
    )
    assert allowed.get("error_type") != "MandatoryToolViolation"


@pytest.mark.asyncio
async def test_wave1_safety_fortress_blocks_config_restart_and_uses_merged_guard_ctx() -> None:
    class _Exec:
        def __init__(self) -> None:
            self.executed: List[tuple[str, Dict[str, Any]]] = []

        def get_tool_schema(self, name: str) -> Dict[str, Any]:
            return {
                "type": "function",
                "function": {
                    "name": name,
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "symbol": {"type": "string"},
                            "limit": {"type": "integer"},
                        },
                    },
                },
            }

        async def execute(self, name: str, arguments: Dict[str, Any], session: Any = None) -> Dict[str, Any]:
            self.executed.append((name, dict(arguments)))
            return {"status": "ok", "limit_type": type(arguments.get("limit")).__name__}

    client = _ScriptedClient(
        [
            {
                "content": "",
                "tool_calls": [{"id": "c0", "name": "read_file", "arguments": {"path": "README.md", "limit": "25"}}],
            },
            {
                "content": "",
                "tool_calls": [{"id": "c1", "name": "update_config_parameter", "arguments": {"key": "a", "value": 1}}],
            },
            {"content": "", "tool_calls": [{"id": "c2", "name": "restart_mt5_service", "arguments": {}}]},
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c3",
                        "name": "propose_action",
                        "arguments": {"action_type": "place_order", "symbol": "EURUSD"},
                    }
                ],
            },
            {"content": "Completed safely.", "tool_calls": []},
        ]
    )
    exec_obj = _Exec()
    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=exec_obj,
        domain_profile="coding",
        task_role="coding_agent",
        guard_context={"allow_broker_write": False, "interactive_chat": True, "plan_mode": False},
        max_tool_turns=8,
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="System prompt",
        messages=[{"role": "user", "content": "Run checks"}],
        tools=[],
        guard_context={"plan_mode": True},
        stage_name="general",
    )
    assert res.success is True
    executed_names = [name for name, _ in exec_obj.executed]
    assert "update_config_parameter" not in executed_names
    assert "restart_mt5_service" not in executed_names
    assert "propose_action" not in executed_names
    assert ("read_file", {"path": "README.md", "limit": 25}) in exec_obj.executed


def test_wave1_delegate_role_mapping_uses_canonical_roles() -> None:
    cases = {
        "code_auditor": ("code_reviewer", "coding", "DEVELOPER"),
        "python_developer": ("coding_agent", "coding", "DEVELOPER"),
        "system_architect": ("plan_architect", "coding", "DEVELOPER"),
        "repo_explorer": ("repo_researcher", "coding", "DEVELOPER"),
        "quant_researcher": ("deep_research", "research", "RESEARCH"),
        "desktop_cua_operator": ("cua_desktop_operator", "cua", "DEVELOPER"),
        "macro_strategist": ("specialist_macro", "trading", "TRADING"),
    }
    for raw_role, expected in cases.items():
        mapped = _resolve_delegate_role_profile(raw_role)
        assert mapped == expected
        assert mapped[0] in ALL_TASK_ROLES


@pytest.mark.asyncio
async def test_wave1_delegate_worktree_cwd_and_steer_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ACTIVE_SUBAGENTS.clear()

    class _DummyWorktree:
        def __init__(self, subagent_id: str, use_git: bool = True) -> None:
            self.worktree_dir = tmp_path / f"wt_{subagent_id}"

        def setup(self) -> Path:
            self.worktree_dir.mkdir(parents=True, exist_ok=True)
            return self.worktree_dir

        def get_diff(self) -> str:
            if (self.worktree_dir / "note.txt").exists():
                return "Created files in isolated workspace:\n- note.txt"
            return ""

        def cleanup(self) -> None:
            return None

    monkeypatch.setattr("monika.application.analysis.tools.domain.delegate_tool.SubagentWorktree", _DummyWorktree)

    saw_cwd: List[str] = []

    class _FakeWorker:
        def __init__(self, spec: SubagentSpec) -> None:
            self.spec = spec
            self.steered: List[str] = []

        def steer(self, msg: str, *, sender: str = "parent_agent") -> bool:
            self.steered.append(msg)
            return True

        async def run(self):
            cwd_val = str((self.spec.metadata or {}).get("workspace_cwd") or "")
            saw_cwd.append(cwd_val)
            # Simulate _RegistrySubagentToolExecutor dispatching write_file with relative path
            assert isinstance(self.spec.tool_executor, _RegistrySubagentToolExecutor)
            res = await self.spec.tool_executor.execute(
                "write_file",
                {"path": "note.txt", "content": "isolated worktree hello\n", "allow_overwrite": True},
            )
            assert "[SUCCESS]" in res
            from monika.application.analysis.subagent_spawner import SubagentResult

            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=True,
                content="Wrote note cleanly.",
            )

    monkeypatch.setattr("monika.application.analysis.tools.domain.delegate_tool.SubagentWorker", _FakeWorker)

    out = await handle_delegate_task(
        DelegateTaskInput(
            task="Create note inside isolated workspace",
            role="code_auditor",
            action="spawn",
            isolated_worktree=True,
        )
    )
    assert "[SUBAGENT EXECUTION COMPLETE]" in out
    assert "Created files in isolated workspace:" in out
    assert len(saw_cwd) == 1
    assert (Path(saw_cwd[0]) / "note.txt").read_text(encoding="utf-8").strip() == "isolated worktree hello"

    # Steer & cancel lifecycle on SubagentWorker harness
    spec = SubagentSpec(
        worker_id="sub_steer_test",
        role="coding_agent",
        system_prompt="System prompt",
        query="Test",
        task_role="coding_agent",
        domain_profile="coding",
    )
    worker = SubagentWorker(spec, client=_ScriptedClient([{"content": "ok", "tool_calls": []}]))
    mock_harness = MagicMock()
    worker._active_harness = mock_harness
    sub_id = "sub_steer_id"
    _ACTIVE_SUBAGENTS[sub_id] = {
        "role": "coding_agent",
        "task": "t",
        "status": "running",
        "steer_notes": [],
        "worker": worker,
        "async_task": asyncio.create_task(asyncio.Event().wait()),
    }
    steer_res = await handle_delegate_task(
        DelegateTaskInput(task="", action="steer", subagent_id=sub_id, steer_message="focus on tests")
    )
    assert "live_harness" in steer_res
    mock_harness.enqueue_steering.assert_called_once_with("focus on tests", sender="parent_agent", mode="immediate")
    cancel_res = await handle_delegate_task(DelegateTaskInput(task="", action="cancel", subagent_id=sub_id))
    assert "SUBAGENT CANCELLED" in cancel_res
    await asyncio.gather(_ACTIVE_SUBAGENTS[sub_id]["async_task"], return_exceptions=True)


def test_wave1_skills_runtime_filters_trading_for_cua_and_chat(tmp_path: Path) -> None:
    trading_skill = tmp_path / "risk-rule" / "SKILL.md"
    trading_skill.parent.mkdir(parents=True)
    trading_skill.write_text(
        "---\nname: risk-rule\ndescription: trading rule\ncategory: TRADING\n---\nBody", encoding="utf-8"
    )

    cua_skill = tmp_path / "desktop-gui-computer-use" / "SKILL.md"
    cua_skill.parent.mkdir(parents=True)
    cua_skill.write_text(
        "---\nname: desktop-gui-computer-use\ndescription: cua guide\ncategory: CUA\n---\nBody",
        encoding="utf-8",
    )

    gen_skill = tmp_path / "software-development" / "SKILL.md"
    gen_skill.parent.mkdir(parents=True)
    gen_skill.write_text(
        "---\nname: software-development\ndescription: dev guide\ncategory: CODING\n---\nBody",
        encoding="utf-8",
    )

    rt = UnifiedSkillsRuntime(search_directories=[str(tmp_path)])
    cua_names = [s["name"] for s in rt.get_skill_catalog(domain_profile="cua")]
    chat_names = [s["name"] for s in rt.get_skill_catalog(domain_profile="chat")]

    assert "risk-rule" not in cua_names
    assert "risk-rule" not in chat_names
    assert cua_names[0] == "desktop-gui-computer-use"
    assert chat_names[0] == "software-development"


def test_wave1_chat_agent_role_mapping_and_cli_interface() -> None:
    assert ChatAgent.resolve_domain_task_role("trading") == "chat_interactive_balanced"
    assert ChatAgent.resolve_domain_task_role("deep_research") == "deep_research"
    assert ChatAgent.resolve_domain_task_role("chat_interactive_pro") == "chat_interactive_pro"
    assert ChatAgent.resolve_domain_task_role("code_review") == "code_reviewer"


@pytest.mark.asyncio
async def test_wave1_research_routing_retry_language_and_streaming_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    research_client = _ScriptedClient([{"content": "Deep synthesis report.", "tool_calls": []}])
    deep_client = _ScriptedClient([{"content": "Deep client.", "tool_calls": []}])
    medium_client = _ScriptedClient([{"content": "Medium client.", "tool_calls": []}])
    lite_client = _ScriptedClient([{"content": "Lite client.", "tool_calls": []}])

    def _fake_get_client(role: str, settings: dict) -> Any:
        if role in ("deep_research", "chat_interactive_pro", "deep_research_synthesizer"):
            return research_client
        if role in ("chat_telegram_complex", "chat_interactive_reasoning"):
            return deep_client
        if role in ("chat_telegram_medium", "chat_interactive_balanced"):
            return medium_client
        return lite_client

    monkeypatch.setattr("monika.application.agent.chat.coordinator.get_client_for_task", _fake_get_client)
    monkeypatch.setattr("monika.application.agent.chat.coordinator.get_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr("monika.application.agent.chat.streaming.get_session", lambda: _FakeSessionCtx())

    agent = ChatAgent(settings={}, user_id="cli_user_1", is_admin=True, interface="cli")
    agent._classify_query_complexity = AsyncMock(return_value="complex")
    agent._save_message = AsyncMock()
    agent._load_history = AsyncMock(return_value=[])
    agent._run_tier_deep_research = AsyncMock(
        return_value={"reply": "Multi-agent research summary", "tool_calls_made": 1}
    )

    # 1. Research domain + /research MUST reach _run_tier_deep_research and preserve explicit_preference
    reply, pending = await agent._handle_internal("/research summarize multi-agent architectures")
    assert pending is None
    assert "Multi-agent research summary" in reply
    assert agent._run_tier_deep_research.await_args.kwargs["domain_profile"] == "research"

    # 2. Direct non-tool stream MUST execute through UnifiedAgentLoop with progressive streaming chunks
    stream_cli = _StreamingClient(["Hello ", "world!"])
    agent._client_lite = stream_cli
    collected: List[str] = []
    async for ch in agent._run_tier_lite_stream(
        "System", [], "Hi", domain_profile="trading", task_role="chat_interactive_fast"
    ):
        collected.append(ch)
    assert "".join(collected) == "Hello world!"
    assert stream_cli.stream_calls == 1


@pytest.mark.asyncio
async def test_wave1_grounded_retry_preserves_language_and_domain(monkeypatch: pytest.MonkeyPatch) -> None:
    medium_client = _ScriptedClient([{"content": "EURUSD price is 1.0950 right now.", "tool_calls": []}])
    monkeypatch.setattr(
        "monika.application.agent.chat.coordinator.get_client_for_task", lambda role, settings: medium_client
    )
    monkeypatch.setattr("monika.application.agent.chat.coordinator.get_session", lambda: _FakeSessionCtx())

    agent = ChatAgent(settings={}, user_id="cli_en_user", is_admin=True, interface="cli")
    agent._save_message = AsyncMock()
    agent._load_history = AsyncMock(return_value=[])
    agent._classify_query_complexity = AsyncMock(return_value="medium")

    call_count = 0

    async def _fake_medium(system_prompt: str, history: list, user_message: str, **kwargs: Any) -> Dict[str, Any]:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return {"reply": "EURUSD price is 1.0950 today.", "tool_calls_made": 0, "model_used": "test-med"}
        assert "in English" in user_message
        assert kwargs.get("domain_profile") == "trading"
        assert kwargs.get("task_role") == "chat_interactive_balanced"
        return {"reply": "Verified EURUSD price: 1.0950", "tool_calls_made": 1, "model_used": "test-med"}

    agent._run_tier_medium = AsyncMock(side_effect=_fake_medium)
    reply, _ = await agent._handle_internal("/medium What is the EURUSD price today?")
    assert "Verified EURUSD price: 1.0950" in reply
    assert agent._run_tier_medium.await_count == 2


@pytest.mark.asyncio
async def test_wave1_gateway_api_forwards_plan_mode_and_role(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.interfaces.gateway import api_server

    captured_loop_kwargs: Dict[str, Any] = {}

    class _MockLoop:
        def __init__(self, **kwargs: Any) -> None:
            captured_loop_kwargs.update(kwargs)

        async def run_loop(self, **kwargs: Any) -> Dict[str, Any]:
            return {"final_text": "Planned OK", "input_tokens": 10, "output_tokens": 5, "cached_tokens": 2}

    fake_agent = MagicMock()
    fake_agent._resolve_domain_intent = ChatAgent._resolve_domain_intent.__get__(fake_agent, ChatAgent)
    fake_agent.user_id = "api_client"
    fake_agent.interface = "cli"
    fake_agent.is_admin = False
    fake_agent.settings = {}
    fake_agent.get_domain_client = MagicMock(return_value=MagicMock(model="test-model", provider_name="openai"))
    fake_agent._last_intercepted_pending = None

    monkeypatch.setattr("monika.infrastructure.database.db.get_session", lambda: _FakeSessionCtx())
    monkeypatch.setattr("monika.application.agent.harness.unified_agent_loop.UnifiedAgentLoop", _MockLoop)

    reply, usage = await api_server._execute_gateway_unified_agent(
        agent=fake_agent,
        session_id="gw_plan_1",
        user_text="Refactor Python auth module in src/monika/",
        metadata={"plan_mode": True, "is_admin": False},
    )
    assert reply == "Planned OK"
    assert usage["total_tokens"] == 15
    assert captured_loop_kwargs["domain_profile"] == "coding"
    assert captured_loop_kwargs["task_role"] == "plan_architect"
    assert captured_loop_kwargs["guard_context"]["plan_mode"] is True
