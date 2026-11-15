"""Regression tests for Fase 1 wiring, integration, Plan Mode, and Safety Fortress fixes."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from monika.application.agent.chat.prompt_builder import PromptBuilderMixin
from monika.application.agent.chat.streaming import _FILE_WRITE_TOOLS
from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.agent.turn_phase_machine import TurnState
from monika.application.analysis.tools.domain.plan_mode_tools import (
    ExitPlanModeInput,
    handle_exit_plan_mode,
)
from monika.application.analysis.tools.file_patch_engine import FilePatchEngine
from monika.application.analysis.tools.tool_guardrails import PlanModeGuard
from monika.application.analysis.tools.unified_registry import run_security_interceptors
from monika.core.security.nt_guard import SecurityViolationError
from monika.core.security.tool_classification import FILE_WRITE_TOOLS, is_in_plan_mode, is_tool_error_payload
from monika.interfaces.gateway.acp_server import AcpServer


class _DummyCompactFallbackClient:
    provider_name = "ollama"
    model_name = "qwen3:8b"

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    async def run_tool_agent(self, messages, tools, system_prompt):
        self.calls.append(
            {
                "messages": messages,
                "tools": [t.get("name") for t in (tools or [])],
                "system_prompt": system_prompt,
            }
        )
        return SimpleNamespace(
            content="Fallback completed cleanly.",
            tool_calls=[],
            stop_reason="end_turn",
            usage={"input_tokens": 50, "output_tokens": 10},
        )


class _FailingPrimaryClient:
    provider_name = "anthropic"
    model_name = "claude-sonnet-4-6"

    async def run_tool_agent(self, messages, tools, system_prompt):
        raise RuntimeError("Primary 503 overload")


@pytest.mark.asyncio
async def test_fallback_swap_recompiles_prompt_and_prunes_tools_for_compact_client() -> None:
    fb = _DummyCompactFallbackClient()
    huge_tools = [
        {"name": f"get_indicator_{i}", "description": "desc", "input_schema": {"type": "object"}} for i in range(25)
    ]
    huge_tools.extend(
        [
            {"name": "read_file", "description": "Read", "input_schema": {"type": "object"}},
            {"name": "search_files", "description": "Search", "input_schema": {"type": "object"}},
            {"name": "search_tools", "description": "Find", "input_schema": {"type": "object"}},
            {"name": "load_tool_category", "description": "Load", "input_schema": {"type": "object"}},
        ]
    )
    large_prompt = (
        "## SECTION 1: CANONICAL POLICY\n"
        + ("Detailed anchor policy text.\n" * 600)
        + "\n<skill_catalog>\nDetailed catalog.\n</skill_catalog>"
    )
    loop = UnifiedAgentLoop(
        llm_client=_FailingPrimaryClient(),
        fallback_client=fb,
        settings={},
        domain_profile="coding",
        task_role="coding_agent",
        max_tool_turns=3,
    )
    res = await loop.run_loop(
        session=None,
        system_prompt=large_prompt,
        messages=[{"role": "user", "content": "Check file.py"}],
        tools=huge_tools,
        stage_name="coding",
    )
    assert res.success is True
    assert res.termination_reason == "completed"
    assert len(fb.calls) == 1
    assert len(fb.calls[0]["system_prompt"]) < len(large_prompt)
    assert len(fb.calls[0]["tools"]) <= 12


@pytest.mark.asyncio
async def test_tool_error_payload_detection_and_step_limit_accounting() -> None:
    assert is_tool_error_payload({"status": "blocked", "reason": "nope"}) is True
    assert is_tool_error_payload({"status": "denied"}) is True
    assert is_tool_error_payload({"status": "schema_validation_error", "error": "bad"}) is True
    assert is_tool_error_payload("[BLOCKED] Denied") is True
    assert is_tool_error_payload({"status": "pending_operator_approval", "error": ""}) is False

    class _MultiStepClient:
        provider_name = "anthropic"
        model_name = "claude-sonnet-4-6"

        def __init__(self) -> None:
            self.step = 0

        async def run_tool_agent(self, messages, tools, system_prompt):
            self.step += 1
            if self.step <= 2:
                return SimpleNamespace(
                    content="",
                    tool_calls=[
                        {"id": f"tc_{self.step}", "name": "demo_read", "input": {"q": str(self.step)}},
                    ],
                    stop_reason="tool_use",
                    usage={"input_tokens": 20, "output_tokens": 5},
                )
            return SimpleNamespace(
                content="Done across 3 steps safely.",
                tool_calls=[],
                stop_reason="end_turn",
                usage={"input_tokens": 20, "output_tokens": 10},
            )

    class _DemoExec:
        async def execute(self, tool_name, arguments, session=None):
            if arguments.get("q") == "1":
                return {"status": "blocked_by_safety_fortress", "error": "Blocked first call"}
            return {"status": "ok", "data": "valid"}

    loop = UnifiedAgentLoop(
        llm_client=_MultiStepClient(),
        tool_executor=_DemoExec(),
        settings={},
        domain_profile="coding",
        max_tool_turns=5,
        max_steps_per_turn=2,
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="Help user.",
        messages=[{"role": "user", "content": "Run two steps"}],
        tools=[{"name": "demo_read", "description": "r", "input_schema": {"type": "object"}}],
        stage_name="general",
    )
    assert res.success is True
    assert res.steps == 3
    assert res.termination_reason == "completed"


@pytest.mark.asyncio
async def test_turn_stop_auditor_uses_canonical_manage_todo_name() -> None:
    class _TodoState:
        def has_items(self) -> bool:
            return True

        def audit_completion(self):
            return False, "- [ ] Pending step"

    harness = UnifiedAgentLoop(
        llm_client=_DummyCompactFallbackClient(),
        settings={},
        domain_profile="coding",
    )
    harness.todo_state = _TodoState()
    msgs: List[Dict[str, Any]] = []
    verdict = await TurnStopAuditor.audit_completion_async(
        harness=harness,
        current_messages=msgs,
        final_text="Summary done.",
        stage_name="coding",
        stage_symbol=None,
        turns=1,
        effective_max_turns=3,
        emergency_recovery_turns_used=0,
        max_emergency_recovery_turns=3,
        called_tools=set(),
        unpersisted_validation_failures=set(),
        turn_state=TurnState(turn_id="t1", session_id="s1", user_prompt="demo"),
        tool_calls_made=1,
    )
    assert verdict.can_break is False
    nudge_text = str(msgs[-1]["content"])
    assert "manage_todo" in nudge_text
    assert "todo_write" not in nudge_text


def test_apply_file_patch_safety_fortress_and_relative_move_path(tmp_path: Path) -> None:
    assert "apply_file_patch" in FILE_WRITE_TOOLS
    assert _FILE_WRITE_TOOLS == FILE_WRITE_TOOLS

    with pytest.raises(SecurityViolationError):
        run_security_interceptors(
            "apply_file_patch",
            {"patch_text": "*** Update File: .env ***\n<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE"},
        )
    with pytest.raises(SecurityViolationError):
        run_security_interceptors(
            "apply_file_patch",
            {"patch_text": "*** Move File: safe.py -> .env.production ***"},
        )

    src_dir = tmp_path / "pkg"
    src_dir.mkdir(parents=True)
    orig = tmp_path / "alpha.py"
    orig.write_text("x = 1\n", encoding="utf-8")

    engine = FilePatchEngine()
    engine.guard.record_read(str(orig))
    patch_payload = "*** Move File: alpha.py -> pkg/beta.py ***"
    ok, msg, _ = engine.apply_multi_patch(patch_payload, workspace_root=str(tmp_path))
    assert ok is True, msg
    assert not orig.exists()
    moved = src_dir / "beta.py"
    assert moved.exists()
    assert moved.read_text(encoding="utf-8").strip() == "x = 1"
    assert not (Path(os.getcwd()) / "pkg" / "beta.py").exists()


@pytest.mark.asyncio
async def test_plan_mode_guard_canonical_keys_readonly_tools_and_hitl_exit() -> None:
    assert is_in_plan_mode({"plan_mode": True}) is True
    assert is_in_plan_mode({"is_plan_mode": True}) is True

    guard = PlanModeGuard()
    ctx = {"plan_mode": True, "plan_mode_guard": guard}
    for ro_tool in ("lsp_query", "web_search", "retrieve_spilled_context", "skill_view", "skills_list", "manage_todo"):
        assert guard.evaluate(ro_tool, {}, context=ctx).allowed is True, ro_tool
    assert guard.evaluate("write_file", {"path": "a.py"}, context=ctx).allowed is False

    res_denied = await handle_exit_plan_mode(
        ExitPlanModeInput(approved=True),
        context={"plan_mode_guard": guard, "interactive_chat": True},
    )
    assert res_denied["success"] is False
    assert res_denied["is_plan_mode"] is True
    assert res_denied["status"] == "pending_operator_approval"

    res_approved = await handle_exit_plan_mode(
        ExitPlanModeInput(approved=True),
        context={"plan_mode_guard": guard, "interactive_chat": True, "operator_approved": True},
    )
    assert res_approved["success"] is True
    assert res_approved["is_plan_mode"] is False


def test_acp_server_does_not_mutate_shared_unified_loop_template() -> None:
    class _SimLLM:
        model_name = "claude-sonnet-4-6"
        provider_name = "anthropic"

        async def run_tool_agent(self, messages, tools, system_prompt):
            return SimpleNamespace(
                content="ACP isolated response.",
                tool_calls=[],
                stop_reason="end_turn",
                usage={"input_tokens": 20, "output_tokens": 5},
            )

    template_loop = UnifiedAgentLoop(llm_client=_SimLLM(), domain_profile="trading", task_role=None)
    server = AcpServer(unified_loop=template_loop, settings={})
    server.plan_mode = True
    server.send_notification = lambda *a, **k: None
    server._run_prompt_worker("s_isolated_1", "Plan refactor")

    assert template_loop.task_role is None
    assert template_loop.tool_executor is None
    assert template_loop._active_surface is None


def test_prompt_builder_routes_mql5_coding_queries_to_coding_domain() -> None:
    class _RouterHost(PromptBuilderMixin):
        pass

    host = _RouterHost()
    dom, role = host._resolve_domain_intent("Perbaiki file Indicator.mq5 dan jalankan pytest")
    assert dom == "coding"
    assert role == "coding_agent"
