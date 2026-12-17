"""Unit and integration tests for Wave 2 single-harness & registry consolidation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from monika.application.agent.harness.fs_observation_policy import ObservedStateGate
from monika.application.agent.harness.interactive_todo import TodoItem, TodoListState
from monika.application.agent.harness.physical_deliverable_gate import (
    is_substantive_verification_command,
)
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.turn_journal import TurnJournal
from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.tools.executor import ToolExecutor
from monika.application.bootstrap import ensure_risk_ports_registered
from monika.application.plugins.engine.engine import PluginEngine, get_plugin_engine
from monika.infrastructure.providers.base_provider import BaseLLMClient


class _Fn:
    def __init__(self, name: str, arguments: str) -> None:
        self.name = name
        self.arguments = arguments


class _ToolCall:
    def __init__(self, call_id: str, name: str, arguments: Dict[str, Any]) -> None:
        self.id = call_id
        self.function = _Fn(name=name, arguments=json.dumps(arguments))


class _Usage:
    def __init__(self, inp: int = 20, out: int = 10) -> None:
        self.input_tokens = inp
        self.output_tokens = out
        self.thinking_tokens = 0
        self.cache_read_input_tokens = 0


class _Resp:
    def __init__(self, content: str = "", tool_calls: Optional[List[Any]] = None, stop_reason: str = "stop") -> None:
        self.content = content
        self.tool_calls = tool_calls or []
        self.usage = _Usage()
        self.stop_reason = stop_reason


class _ScriptedLLMClient:
    """Deterministic fake LLM client implementing generate_with_tools."""

    def __init__(
        self,
        outcomes: List[Any],
        content_outcomes: Optional[List[Any]] = None,
        model: str = "gpt-4o",
        provider: str = "openai",
    ) -> None:
        self._outcomes = list(outcomes)
        self._content_outcomes = list(content_outcomes or [])
        self.calls: List[Dict[str, Any]] = []
        self.content_calls: List[Dict[str, Any]] = []
        self.thinking_level = "none"
        self.model = model
        self.provider = provider

    async def generate_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
    ) -> Any:
        self.calls.append(
            {
                "messages": list(messages),
                "tools": list(tools),
                "system_prompt": system_prompt,
                "tool_choice": tool_choice,
            }
        )
        nxt = self._outcomes.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    async def generate_content(
        self,
        system_prompt: str,
        user_message: str,
        response_schema: Optional[Dict[str, Any]] = None,
    ) -> Any:
        self.content_calls.append(
            {
                "system_prompt": system_prompt,
                "user_message": user_message,
                "response_schema": response_schema,
            }
        )
        if not self._content_outcomes:
            return "{}"
        nxt = self._content_outcomes.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class _FakeToolExecutor:
    """Records tool executions and returns canned responses."""

    def __init__(self, handler: Optional[Any] = None, schemas: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        self.executed: List[tuple[str, Dict[str, Any]]] = []
        self._handler = handler
        self._schemas = schemas or {}

    def get_tool_schema(self, tool_name: str) -> Optional[Dict[str, Any]]:
        return self._schemas.get(tool_name)

    async def execute(self, tool_name: str, tool_input: Dict[str, Any]) -> Any:
        self.executed.append((tool_name, dict(tool_input)))
        if self._handler is not None:
            return self._handler(tool_name, tool_input)
        return json.dumps({"status": "ok", "tool": tool_name})


@pytest.mark.asyncio
async def test_pre_llm_call_repair_and_pre_tool_call_abort() -> None:
    plugin_mgr = get_plugin_engine() or PluginEngine()
    llm_hook_seen: List[Dict[str, Any]] = []

    def _on_pre_llm(stage_name: str, turn: int, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> None:
        llm_hook_seen.append({"stage_name": stage_name, "turn": turn, "messages": list(messages)})

    def _on_pre_tool(tool_name: str, args: Dict[str, Any], stage_name: str) -> Optional[Dict[str, Any]]:
        if tool_name == "get_market_quote":
            return {"abort": True, "reason": "Blocked by policy hook"}
        return None

    disposer_llm = plugin_mgr.register_hook("pre_llm_call", _on_pre_llm)
    disposer_tool = plugin_mgr.register_hook("pre_tool_call", _on_pre_tool)
    try:
        client = _ScriptedLLMClient(
            outcomes=[
                _Resp(
                    tool_calls=[
                        _ToolCall("c1", "get_market_quote", {"symbol": "EURUSD"}),
                    ]
                ),
                _Resp(content="Policy prevented tool execution; returning analysis cleanly."),
            ]
        )
        executor = _FakeToolExecutor()
        loop = UnifiedAgentLoop(
            llm_client=client,
            tool_executor=executor,
            domain_profile="coding",
            require_approval=False,
        )
        # Adjacent user messages verify repair_message_history runs before PRE_LLM_CALL
        res = await loop.run_loop(
            session=None,
            system_prompt="You are an assistant.",
            messages=[
                {"role": "user", "content": "Part one."},
                {"role": "user", "content": "Part two."},
            ],
            tools=[{"name": "get_market_quote", "input_schema": {"type": "object", "properties": {}}}],
            stage_name="general",
            max_turns=3,
        )

        assert res.success is True
        assert executor.executed == []
        assert llm_hook_seen
        first_turn_msgs = llm_hook_seen[0]["messages"]
        assert len(first_turn_msgs) == 1
        assert "Part one." in first_turn_msgs[0]["content"]
        assert "Part two." in first_turn_msgs[0]["content"]
        assert any("Blocked by policy hook" in str(m.get("content", "")) for m in client.calls[1]["messages"])
    finally:
        disposer_llm()
        disposer_tool()


@pytest.mark.asyncio
async def test_observed_state_gate_read_before_write_in_unified_loop(tmp_path: Path) -> None:
    target = tmp_path / "module.py"
    target.write_text("value = 1\n", encoding="utf-8")

    obs_gate = ObservedStateGate()
    client = _ScriptedLLMClient(
        outcomes=[
            # 1. Write without prior read -> blocked
            _Resp(tool_calls=[_ToolCall("w1", "write_file", {"filepath": str(target), "content": "value = 2\n"})]),
            # 2. Truncated read -> ReadBeforeMutateGuard sees read, ObservedStateGate rejects next write (FS_UNREAD)
            _Resp(tool_calls=[_ToolCall("r_trunc", "read_file", {"filepath": str(target), "end_line": 1})]),
            _Resp(tool_calls=[_ToolCall("w2", "write_file", {"filepath": str(target), "content": "value = 2\n"})]),
            # 3. Full read -> ObservedStateGate allows write
            _Resp(tool_calls=[_ToolCall("r_full", "read_file", {"filepath": str(target)})]),
            _Resp(tool_calls=[_ToolCall("w3", "write_file", {"filepath": str(target), "content": "value = 3\n"})]),
            # 4. Run substantive verification command so unverified-edit check clears cleanly
            _Resp(tool_calls=[_ToolCall("v1", "run_terminal_command", {"command": "pytest -q"})]),
            _Resp(content="Updated module.py safely."),
        ]
    )

    read_count = 0

    def _handle_tool(name: str, inp: Dict[str, Any]) -> Any:
        nonlocal read_count
        if name == "read_file":
            read_count += 1
            if read_count == 1:
                return {"content": "value = 1", "truncated": True}
            return {"content": target.read_text(encoding="utf-8"), "truncated": False}
        if name == "write_file":
            Path(inp["filepath"]).write_text(inp["content"], encoding="utf-8")
            return {"status": "written", "path": inp["filepath"]}
        return {"exit_code": 0, "stdout": "1 passed"}

    executor = _FakeToolExecutor(handler=_handle_tool)
    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=executor,
        domain_profile="coding",
        require_approval=False,
        fs_observation_gate=obs_gate,
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="You are a coding assistant.",
        messages=[{"role": "user", "content": f"Edit {target}"}],
        tools=[],
        max_turns=8,
    )

    assert res.success is True
    assert target.read_text(encoding="utf-8") == "value = 3\n"
    write_execs = [inp for name, inp in executor.executed if name == "write_file"]
    assert len(write_execs) == 1
    assert any("FS_UNREAD" in str(m.get("content", "")) for m in client.calls[3]["messages"])


@pytest.mark.asyncio
async def test_turn_journal_broker_reconciliation_lock_in_unified_loop(tmp_path: Path) -> None:
    journal = TurnJournal(db_path=tmp_path / "journal.sqlite")
    try:
        sess_id = "sess_recon_lock"
        # Simulate crash during an in-flight financial mutation
        journal.record_turn_started("turn_prev", sess_id, iteration=1, user_prompt="Place order")
        journal.record_tool_dispatched("turn_prev", sess_id, "call_prev_1", "place_order", {"symbol": "EURUSD"})
        recovery = journal.recover_pending_journals(session_id=sess_id)
        assert recovery["broker_reconciliation_required"] is True
        assert journal.is_broker_reconciliation_required(sess_id) is True

        client = _ScriptedLLMClient(
            outcomes=[
                _Resp(tool_calls=[_ToolCall("ord_1", "place_order", {"symbol": "EURUSD", "lots": 0.1})]),
                _Resp(tool_calls=[_ToolCall("q_1", "get_market_quote", {"symbol": "EURUSD"})]),
                _Resp(content="Order blocked pending reconciliation; quoted EURUSD safely."),
            ]
        )
        executor = _FakeToolExecutor()
        loop = UnifiedAgentLoop(
            llm_client=client,
            tool_executor=executor,
            domain_profile="coding",
            require_approval=False,
            journal=journal,
        )
        surface = SessionSurface(session_id=sess_id)
        res = await loop.run_loop(
            session=None,
            system_prompt="You are an assistant.",
            messages=[{"role": "user", "content": "Check and act."}],
            tools=[],
            surface=surface,
            max_turns=4,
        )

        assert res.success is True
        assert [n for n, _ in executor.executed] == ["get_market_quote"]
        assert any("BROKER_RECONCILIATION_REQUIRED" in str(m.get("content", "")) for m in client.calls[1]["messages"])
        import sqlite3

        with sqlite3.connect(str(journal.db_path)) as conn:
            rows = conn.execute(
                "SELECT event_type FROM turn_journals WHERE session_id = ? ORDER BY id ASC",
                (sess_id,),
            ).fetchall()
        events_by_type = [r[0] for r in rows]
        assert "TOOL_DISPATCHED" in events_by_type
        assert "TOOL_COMPLETED" in events_by_type
    finally:
        journal.close()


@pytest.mark.asyncio
async def test_next_turn_tool_choice_survives_transient_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fast_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("monika.application.agent.harness.unified_agent_loop.asyncio.sleep", _fast_sleep)

    client = _ScriptedLLMClient(
        outcomes=[
            RuntimeError("rate limit 429 temporary"),
            _Resp(tool_calls=[_ToolCall("t1", "get_market_quote", {"symbol": "EURUSD"})]),
            _Resp(content="Fetched quote reliably."),
        ]
    )
    executor = _FakeToolExecutor()
    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=executor,
        domain_profile="coding",
        require_approval=False,
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="You are an assistant.",
        messages=[{"role": "user", "content": "Fetch quote."}],
        tools=[],
        tool_choice="required",
        max_turns=3,
    )

    assert res.success is True
    assert client.calls[0]["tool_choice"] == "required"
    assert client.calls[1]["tool_choice"] == "required"
    assert client.calls[2]["tool_choice"] is None
    assert loop._next_turn_tool_choice is None


@pytest.mark.asyncio
async def test_phase2_response_schema_synthesis_with_tools() -> None:
    schema = {
        "type": "object",
        "required": ["decision", "rationale"],
        "properties": {
            "decision": {"type": "string"},
            "rationale": {"type": "string"},
        },
    }
    synth_json = json.dumps({"decision": "wait", "rationale": "Rates steady at 4.5% with ATR 0.0082."})
    client = _ScriptedLLMClient(
        outcomes=[
            _Resp(tool_calls=[_ToolCall("q1", "get_market_quote", {"symbol": "EURUSD"})]),
            _Resp(content="Market analysis prose without JSON formatting."),
        ],
        content_outcomes=[synth_json],
    )
    executor = _FakeToolExecutor()
    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=executor,
        domain_profile="coding",
        require_approval=False,
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="You are a quantitative analyst.",
        messages=[{"role": "user", "content": "Analyze EURUSD."}],
        tools=[{"name": "get_market_quote", "input_schema": {"type": "object", "properties": {}}}],
        response_schema=schema,
        max_turns=3,
    )

    assert res.success is True
    assert len(client.content_calls) == 1
    assert client.content_calls[0]["response_schema"] == schema
    assert json.loads(res.final_text) == {"decision": "wait", "rationale": "Rates steady at 4.5% with ATR 0.0082."}


@pytest.mark.asyncio
async def test_load_tool_category_appends_to_active_tools_and_filters_by_role() -> None:
    def _handle_load(name: str, inp: Dict[str, Any]) -> Any:
        cat = str(inp.get("category") or "")
        return json.dumps(
            {
                "category": cat,
                "schemas": [
                    {
                        "name": f"tool_from_{cat.lower()}",
                        "description": f"Dynamic tool for {cat}",
                        "input_schema": {"type": "object", "properties": {}},
                    }
                ],
            }
        )

    base_tools = [
        {
            "name": "load_tool_category",
            "input_schema": {"type": "object", "properties": {"category": {"type": "string"}}},
        }
    ]

    # 1. Allowed category for specialist_technical -> ("CORE", "TECHNICAL")
    allowed_client = _ScriptedLLMClient(
        outcomes=[
            _Resp(tool_calls=[_ToolCall("lc1", "load_tool_category", {"category": "TECHNICAL"})]),
            _Resp(content="Technical tool loaded; RSI at 58.2 across H1 and H4."),
        ]
    )
    allowed_loop = UnifiedAgentLoop(
        llm_client=allowed_client,
        tool_executor=_FakeToolExecutor(handler=_handle_load),
        domain_profile="subagent",
        task_role="specialist_technical",
        require_approval=False,
    )
    res_ok = await allowed_loop.run_loop(
        session=None,
        system_prompt="Specialist technical prompt.",
        messages=[{"role": "user", "content": "Load technical tools."}],
        tools=list(base_tools),
        max_turns=3,
    )
    assert res_ok.success is True
    turn2_tool_names = [t.get("name") for t in allowed_client.calls[1]["tools"]]
    assert "tool_from_technical" in turn2_tool_names

    # 2. Disallowed category (EXECUTION) for specialist_macro -> ("CORE", "MACRO")
    blocked_client = _ScriptedLLMClient(
        outcomes=[
            _Resp(tool_calls=[_ToolCall("lc2", "load_tool_category", {"category": "EXECUTION"})]),
            _Resp(content="Macro summary complete with CPI 2.8% and DXY 104.2."),
        ]
    )
    blocked_loop = UnifiedAgentLoop(
        llm_client=blocked_client,
        tool_executor=_FakeToolExecutor(handler=_handle_load),
        domain_profile="subagent",
        task_role="specialist_macro",
        require_approval=False,
    )
    res_blocked = await blocked_loop.run_loop(
        session=None,
        system_prompt="Specialist macro prompt.",
        messages=[{"role": "user", "content": "Try loading execution tools."}],
        tools=list(base_tools),
        max_turns=3,
    )
    assert res_blocked.success is True
    turn2_blocked_names = [t.get("name") for t in blocked_client.calls[1]["tools"]]
    assert "tool_from_execution" not in turn2_blocked_names

    # 3. COMPACT model (e.g. qwen2.5:7b) enforces PromptCapacityTier max_compact_tools ceiling
    def _handle_load_many(name: str, inp: Dict[str, Any]) -> Any:
        cat = str(inp.get("category") or "")
        return json.dumps(
            {
                "category": cat,
                "schemas": [
                    {
                        "name": f"dyn_macro_{idx:02d}",
                        "description": f"Dynamic tool {idx}",
                        "input_schema": {"type": "object", "properties": {}},
                    }
                    for idx in range(20)
                ],
            }
        )

    compact_client = _ScriptedLLMClient(
        outcomes=[
            _Resp(tool_calls=[_ToolCall("lc3", "load_tool_category", {"category": "MACRO"})]),
            _Resp(content="Compact dynamic cap verified with CPI 2.8%."),
        ],
        model="qwen2.5:7b",
        provider="ollama",
    )
    compact_loop = UnifiedAgentLoop(
        llm_client=compact_client,
        tool_executor=_FakeToolExecutor(handler=_handle_load_many),
        domain_profile="subagent",
        task_role="specialist_macro",
        require_approval=False,
    )
    res_compact = await compact_loop.run_loop(
        session=None,
        system_prompt="Compact specialist macro prompt.",
        messages=[{"role": "user", "content": "Load macro tools on compact model."}],
        tools=list(base_tools),
        max_turns=3,
    )
    assert res_compact.success is True
    assert len(compact_client.calls[1]["tools"]) <= 14
    assert compact_client.calls[1]["tools"][0]["name"] == "load_tool_category"


def test_is_substantive_verification_command() -> None:
    assert is_substantive_verification_command("run_terminal_command", {"command": "ls"}) is False
    assert is_substantive_verification_command("run_terminal_command", {"command": "dir"}) is False
    assert is_substantive_verification_command("run_terminal_command", {"command": "git status"}) is False
    assert is_substantive_verification_command("run_terminal_command", {"command": "git diff"}) is False
    assert is_substantive_verification_command("run_terminal_command", {"command": "git log -n 5"}) is False
    assert is_substantive_verification_command("run_terminal_command", {"command": "echo ok"}) is False
    assert is_substantive_verification_command("run_terminal_command", {"command": "python --version"}) is False
    assert is_substantive_verification_command("run_terminal_command", {"command": "rtk git status"}) is False
    assert is_substantive_verification_command("run_terminal_command", {"command": ""}) is False

    assert is_substantive_verification_command("run_terminal_command", {"command": "pytest -q"}) is True
    assert is_substantive_verification_command("run_terminal_command", {"command": "rtk pytest tests/agent"}) is True
    assert is_substantive_verification_command("run_terminal_command", {"command": "python -m ruff check ."}) is True
    assert is_substantive_verification_command("execute_code", {"code": "assert 1 == 1"}) is True
    assert is_substantive_verification_command("run_verification_gate", {}) is True


@pytest.mark.asyncio
async def test_fail_closed_max_turns_with_unverified_edits_and_open_todo(tmp_path: Path) -> None:
    new_file = tmp_path / "new_deliverable.py"

    def _write_only(name: str, inp: Dict[str, Any]) -> Any:
        if name == "write_file":
            Path(inp["filepath"]).write_text(inp["content"], encoding="utf-8")
            return {"status": "written"}
        return {"exit_code": 0, "stdout": "On branch main"}

    # Scenario A: file mutated + only read-only git status called -> max turns must fail closed
    client_unverified = _ScriptedLLMClient(
        outcomes=[
            _Resp(tool_calls=[_ToolCall("w1", "write_file", {"filepath": str(new_file), "content": "ok = True\n"})]),
            _Resp(tool_calls=[_ToolCall("g1", "run_terminal_command", {"command": "git status"})]),
        ]
    )
    loop_unverified = UnifiedAgentLoop(
        llm_client=client_unverified,
        tool_executor=_FakeToolExecutor(handler=_write_only),
        domain_profile="coding",
        require_approval=False,
    )
    res_unverified = await loop_unverified.run_loop(
        session=None,
        system_prompt="Coding prompt.",
        messages=[{"role": "user", "content": f"Create {new_file} and verify."}],
        tools=[],
        max_turns=2,
    )
    assert res_unverified.success is False
    assert res_unverified.error is not None
    assert "unverified file edits" in res_unverified.error.lower()

    # Scenario B: unfinished TODO items -> max turns must fail closed
    client_todo = _ScriptedLLMClient(
        outcomes=[
            _Resp(tool_calls=[_ToolCall("g2", "run_terminal_command", {"command": "pytest -q"})]),
        ]
    )
    loop_todo = UnifiedAgentLoop(
        llm_client=client_todo,
        tool_executor=_FakeToolExecutor(),
        domain_profile="coding",
        require_approval=False,
    )
    loop_todo.todo_state = TodoListState(todos=[TodoItem(id="1", content="Finish verification", status="in_progress")])
    res_todo = await loop_todo.run_loop(
        session=None,
        system_prompt="Coding prompt.",
        messages=[{"role": "user", "content": "Complete work."}],
        tools=[],
        max_turns=1,
    )
    assert res_todo.success is False
    assert res_todo.error is not None
    assert "todo" in res_todo.error.lower()


@pytest.mark.asyncio
async def test_turn_stop_auditor_runs_anti_slop_once() -> None:
    from monika.application.agent.harness.turn_state import TurnState

    loop = UnifiedAgentLoop(llm_client=_ScriptedLLMClient(outcomes=[]), domain_profile="trading")
    turn_state = TurnState(turn_id="t1", session_id="s1", user_prompt="Analyze EURUSD")
    messages = [{"role": "user", "content": "Analyze EURUSD"}]
    slop_reply = "Certainly! Here is the solution: [TODO insert numbers]."

    verdict1 = await TurnStopAuditor.audit_completion_async(
        harness=loop,
        current_messages=messages,
        final_text=slop_reply,
        stage_name="general",
        stage_symbol=None,
        turns=1,
        effective_max_turns=4,
        called_tools={"get_market_quote"},
        unpersisted_validation_failures=set(),
        turn_state=turn_state,
        tool_calls_made=1,
        emergency_recovery_turns_used=0,
        max_emergency_recovery_turns=1,
        slop_retry_done=False,
    )
    assert verdict1.can_break is False
    assert verdict1.slop_retried is True

    verdict2 = await TurnStopAuditor.audit_completion_async(
        harness=loop,
        current_messages=messages,
        final_text=slop_reply,
        stage_name="general",
        stage_symbol=None,
        turns=2,
        effective_max_turns=4,
        called_tools={"get_market_quote"},
        unpersisted_validation_failures=set(),
        turn_state=turn_state,
        tool_calls_made=1,
        emergency_recovery_turns_used=0,
        max_emergency_recovery_turns=1,
        slop_retry_done=True,
    )
    assert verdict2.can_break is True
    assert verdict2.slop_retried is False


def test_bootstrap_wires_unified_agent_loop_factory() -> None:
    ensure_risk_ports_registered()
    assert BaseLLMClient._agent_harness_factory is UnifiedAgentLoop


def test_tool_executor_get_tool_schema_resolves_unified_registry() -> None:
    executor = ToolExecutor(session=None)
    schema = executor.get_tool_schema("execute_code")
    assert isinstance(schema, dict)
    assert schema.get("name") == "execute_code"
