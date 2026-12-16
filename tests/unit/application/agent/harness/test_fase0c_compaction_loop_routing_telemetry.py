"""Fase 0C regression suite: Compaction, Doom-Loop Pivot, Routing, Telemetry, Snapshots, Steering & CLI /tree."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
from decimal import Decimal
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from rich.console import Console

from monika.application.agent.chat_compaction import ChatMicroCompactor
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness._compaction_state_restoration import proactively_compact_surface
from monika.application.agent.harness._mast_runtime_hooks import (
    emit_turn_pre_execute_event,
    has_pending_steering,
    maybe_capture_interactive_workspace_snapshot,
    record_mast_event,
)
from monika.application.agent.harness.context_budget_manager import ContextBudgetManager
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.stall_guard import resolve_workspace_read_allowance
from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor
from monika.application.agent.harness.tool_scheduler import OrderedToolScheduler, PlannedToolCall, ToolCallOutcome
from monika.application.agent.harness.post_edit_diagnostics import execute_batch_with_post_edit
from monika.application.agent.harness.turn_response_guards import TurnResponseGuards
from monika.application.agent.harness.turn_tool_guards import (
    _is_execution_failure,
    check_broker_reconciliation_lock,
    check_observed_state_write,
    record_doom_loop_outcome_and_pivot,
)
from monika.application.agent.missions.mission_runner import MissionRunner, WaveExecutionOutcome
from monika.application.analysis.tools.tool_guardrails import ToolGuardrailController
from monika.application.analysis.tools.tools_definitions import OPERATOR_INTERACTIVE_TOOLS
from monika.application.evals.mast_telemetry import MastFailureMode, get_mast_telemetry_collector
from monika.domain.ports.mission_store_port import (
    ACTIVE_MISSION_STATUSES,
    MissionAcceptanceCriteria,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
)
from monika.infrastructure.llm.compaction.engine import ContextCompactionEngine
from monika.infrastructure.llm.compaction.summary import (
    _extract_summary_response_text,
    run_compact_with_summary_model,
    run_mask_aged_observations,
)
from monika.interfaces.cli.chat.commands import ChatCommandRouter
from monika.interfaces.cli.chat.completer import ChatCommandCompleter
from monika.interfaces.cli.chat.prompt import ChatPromptManager
from monika.interfaces.cli.chat.renderer import ChatRenderer
from monika.interfaces.cli.chat.session import ChatReplSession
from monika.interfaces.cli.chat.session_local import execute_local_turn


def _mast_count(mode: MastFailureMode, source: str | None = None) -> int:
    events = [e for e in get_mast_telemetry_collector().list_events(limit=200) if e.mode == mode]
    if source is not None:
        events = [e for e in events if e.source == source]
    return len(events)


def test_compaction_summary_extraction_mask_and_warm_prefix_replay() -> None:
    # _extract_summary_response_text variants
    assert _extract_summary_response_text(None) is None
    assert _extract_summary_response_text({}) is None
    assert _extract_summary_response_text({"content": [{"foo": "bar"}]}) is None
    assert (
        _extract_summary_response_text(
            SimpleNamespace(choices=[SimpleNamespace(message=None, text=None)], content="fallback")
        )
        == "fallback"
    )
    assert _extract_summary_response_text({"choices": ["bad"]}) is None
    assert _extract_summary_response_text({"choices": [{"text": "   "}]}) is None
    assert _extract_summary_response_text({"choices": [{"message": {"content": "dm"}}]}) == "dm"
    assert _extract_summary_response_text({"choices": [{"text": "dt"}]}) == "dt"
    assert _extract_summary_response_text({"content": [{"text": "db1"}]}) == "db1"
    assert _extract_summary_response_text(SimpleNamespace(content="plain c")) == "plain c"
    assert _extract_summary_response_text({"content": "from dict"}) == "from dict"
    assert _extract_summary_response_text({"text": "dict text"}) == "dict text"
    c_obj = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="choice msg"))])
    assert _extract_summary_response_text(c_obj) == "choice msg"
    c_text = SimpleNamespace(choices=[SimpleNamespace(message=None, text="choice text")])
    assert _extract_summary_response_text(c_text) == "choice text"
    b_obj = SimpleNamespace(content=[{"text": "blk1"}, "blk2"])
    assert _extract_summary_response_text(b_obj) == "blk1blk2"
    t_obj = SimpleNamespace(content=None, text="plain attr")
    assert _extract_summary_response_text(t_obj) == "plain attr"
    assert _extract_summary_response_text(12345) is None
    assert _extract_summary_response_text("raw string") == "raw string"

    # Masking preserves spill_id pointer on OpenAI and Anthropic tool results
    import json

    spill1 = json.dumps({"blob_id": "abc-123", "status": "spilled_to_disk", "preview": "x" * 1200})
    spill2 = json.dumps({"blob_id": "def-456", "status": "spilled_to_disk", "preview": "z" * 1200})
    msgs = [
        {"role": "user", "content": "Investigate bug"},
        {"role": "assistant", "tool_calls": [{"id": "tc1", "type": "function", "function": {"name": "terminal"}}]},
        {"role": "tool", "tool_call_id": "tc1", "content": spill1},
        {"role": "assistant", "tool_calls": [{"id": "tc2", "type": "function", "function": {"name": "read_file"}}]},
        {"role": "tool", "tool_call_id": "tc2", "content": "mid " + ("y" * 1200)},
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "tu1", "content": spill2}],
        },
        {"role": "assistant", "content": "Turn 3"},
        {"role": "user", "content": "Recent 1"},
        {"role": "assistant", "content": "Recent 2"},
        {"role": "user", "content": "Recent 3"},
    ]
    masked = run_mask_aged_observations(msgs, keep_recent_turns=1)
    assert json.loads(masked[2]["content"]).get("spill_id") == "abc-123"
    assert "[spill_id=abc-123]" in str(masked[2]["content"])
    anth_block = masked[5]["content"][0]
    assert json.loads(anth_block["content"]).get("spill_id") == "def-456"
    assert "[spill_id=def-456]" in str(anth_block["content"])


@pytest.mark.asyncio
async def test_compaction_observation_mask_first_and_surface_restoration(monkeypatch: pytest.MonkeyPatch) -> None:
    get_mast_telemetry_collector().clear()
    eng = ContextCompactionEngine()
    small = [{"role": "user", "content": "hi"}]
    assert await eng.check_and_compact_async(small, context_window=100000) is small
    assert eng.last_compaction_mode == "noop"

    # Large aged tool observations collapse below threshold via Tier-1 without calling summary LLM
    aged = [
        {"role": "user", "content": "start"},
        {"role": "assistant", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "read_file"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "A" * 6000},
        {"role": "assistant", "tool_calls": [{"id": "t2", "type": "function", "function": {"name": "terminal"}}]},
        {"role": "tool", "tool_call_id": "t2", "content": "B" * 6000},
        {"role": "assistant", "content": "step done"},
        {"role": "user", "content": "now finish"},
        {"role": "assistant", "content": "working"},
        {"role": "user", "content": "ok"},
    ]
    monkeypatch.setattr(
        eng, "compact_with_summary_model", AsyncMock(side_effect=AssertionError("Tier-2 LLM should not be called"))
    )
    out_t1 = await eng.check_and_compact_async(aged, context_window=4000)
    assert eng.last_compaction_mode == "observation_mask"
    assert len(out_t1) == len(aged)

    # Partial Tier-1 shrink still above trigger_tokens cascades to Tier-2 summary model (283->286)
    aged_partial = [
        {"role": "user", "content": "start " + ("q " * 120)},
        {"role": "assistant", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "read_file"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "A" * 6000},
        {"role": "assistant", "content": "step done " + ("m " * 120)},
        {"role": "user", "content": "now finish " + ("r " * 120)},
        {"role": "assistant", "content": "working " + ("w " * 120)},
        {"role": "user", "content": "ok " + ("z " * 120)},
    ]
    monkeypatch.setattr(
        eng,
        "compact_with_summary_model",
        AsyncMock(
            return_value=[aged_partial[0], {"role": "user", "content": "<compacted-summary>tier2</compacted-summary>"}]
        ),
    )
    out_t2 = await eng.check_and_compact_async(aged_partial, context_window=200)
    assert eng.last_compaction_mode == "summary_model"
    assert len(out_t2) == 2

    # Proactive surface compaction uses calculate_history_tokens & emits MAST FM_1_4 + strips duplicate restoration
    surf = SessionSurface()
    surf.append_event(event_type="system/message", message={"role": "system", "content": "SYS"}, surface_op="append")
    for m in aged:
        role_ev = "tool/result" if m["role"] == "tool" else f"{m['role']}/message"
        surf.append_event(event_type=role_ev, message=m, surface_op="append")
    surf.append_event(
        event_type="user/message",
        message={
            "role": "user",
            "content": "<post_compaction_state_restoration>OLD</post_compaction_state_restoration>",
        },
        surface_op="append",
    )
    compactor = SimpleNamespace(
        calculate_history_tokens=lambda ms: 9000,
        last_compaction_mode="summary_model",
        check_and_compact_async=AsyncMock(return_value=[{"role": "user", "content": "compacted summary"}]),
    )
    harness = SimpleNamespace(
        compactor=compactor,
        context_window=8000,
        settings={"llm": {"context_window_tokens": 8000}},
        domain_profile="coding",
        llm_client=None,
        todo_state=SimpleNamespace(items=[SimpleNamespace(status="pending", content="verify tests")]),
        guard_context={"todo_list": ["verify tests"]},
    )
    ctx = SimpleNamespace(active_surface=surf, active_tools=[])
    before_fm14 = _mast_count(MastFailureMode.FM_1_4, "ContextCompactionEngine")
    der = await proactively_compact_surface(harness, ctx, "SYS")
    assert _mast_count(MastFailureMode.FM_1_4, "ContextCompactionEngine") == before_fm14 + 1
    assert sum("<post_compaction_state_restoration>" in str(m.get("content", "")) for m in der) == 1

    # Mask fails to shrink & summary model returns unchanged -> falls through to check_and_compact/emergency
    monkeypatch.setattr(eng, "mask_aged_observations", lambda m, **_k: m)
    monkeypatch.setattr(eng, "compact_with_summary_model", AsyncMock(side_effect=lambda m, **_k: m))
    monkeypatch.setattr(eng, "check_and_compact", lambda m, **_k: m)
    monkeypatch.setattr(eng, "emergency_compact", lambda m, **_k: m)
    short_heavy = [{"role": "user", "content": "H" * 2000}]
    assert await eng.check_and_compact_async(short_heavy, context_window=200) is short_heavy
    assert eng.last_compaction_mode == "noop"
    assert await eng.check_and_compact_async(aged, context_window=4000) is aged

    # ChatMicroCompactor domain anchors
    mc = ChatMicroCompactor(max_history_tokens=100, evict_older_turns=True, domain_profile="coding")
    assert "src/foo.py" in mc._summarize_assistant("Updated `src/foo.py` via apply_file_patch pytest pass")


def test_auto_promote_spilled_reader_no_duplicate_and_freeze_prefix() -> None:
    surf = SessionSurface()
    dyn: dict[str, Any] = {}
    lru: deque[str] = deque()
    active_tools: list[dict[str, Any]] = [{"name": "read_file"}]
    name_set = {"read_file", "invoke_deferred_tool"}
    harness = SimpleNamespace(
        llm_client=None, settings={"kv_cache_tool_freeze": True}, _promote_dynamic_tools_with_lru=lambda *a: []
    )
    deferred: list[dict[str, Any]] = []
    with patch(
        "monika.application.agent.harness.dynamic_tool_loader.DynamicToolLoader.is_kv_cache_tool_freeze_enabled",
        return_value=True,
    ):
        ToolOutcomeProcessor._auto_promote_spilled_reader(
            harness=harness,
            active_surface=surf,
            active_tools=active_tools,
            active_tool_name_set=name_set,
            dynamic_tool_schemas=dyn,
            dynamic_promoted_lru=lru,
            deferred_schema_events=deferred,
        )
        ToolOutcomeProcessor._auto_promote_spilled_reader(
            harness=harness,
            active_surface=surf,
            active_tools=active_tools,
            active_tool_name_set=name_set,
            dynamic_tool_schemas=dyn,
            dynamic_promoted_lru=lru,
            deferred_schema_events=deferred,
        )
    assert len(deferred) == 1
    assert 'dispatch_via="invoke_deferred_tool"' in deferred[0]["content"]
    assert "retrieve_spilled_context" in dyn


def test_doom_loop_guard_elastic_budget_suppression_and_stall_allowance() -> None:
    get_mast_telemetry_collector().clear()
    gc = ToolGuardrailController()
    args = {"command": "pytest tests/unit/test_x.py"}
    err_out = "AssertionError: 1 != 2 at tests/unit/test_x.py:44 (run 1001)"
    assert _is_execution_failure("terminal", err_out, False) is True
    assert _is_execution_failure("terminal", "bad", True) is True
    assert _is_execution_failure("terminal", '{"returncode": 1}', False) is True
    assert _is_execution_failure("terminal", '{"status": "failed"}', False) is True
    assert _is_execution_failure("terminal", "{bad json", False) is False
    assert _is_execution_failure("terminal", '{"returncode": 0, "status": "ok"}', False) is False
    assert _is_execution_failure("read_file", "AssertionError: 1 != 2", False) is False
    assert _is_execution_failure("terminal", "ALL PASSED", False) is False
    assert gc.transient_error_budget.normalize_error_signature({"error": "boom"}) == "boom"
    assert gc.transient_error_budget.normalize_error_signature("{bad_json") == "{bad_json"
    assert gc.transient_error_budget.normalize_error_signature('{"message": "msg_x"}') == "msg_x"
    assert gc.transient_error_budget.normalize_error_signature('{"other": 1}') == '{"other": 1}'
    assert gc.transient_error_budget.record_error_signature("read_file", {}, "") == (0, None)
    assert gc.transient_error_budget.record_error("t_err", {"a": 1})[0] == 1
    assert gc.transient_error_budget.record_error("t_err", {"a": 1})[0] == 2
    assert gc.transient_error_budget.record_error("t_err", {"a": 1})[1] is not None
    assert gc.transient_error_budget.count_for("t_err", {"a": 1}) == 3
    gc.transient_error_budget.clear_target_error_signatures("never_seen", {})
    assert record_doom_loop_outcome_and_pivot(SimpleNamespace(), "terminal", args, err_out, is_error=False) == 0
    assert (
        record_doom_loop_outcome_and_pivot(
            SimpleNamespace(guardrail_controller=SimpleNamespace(record_error_signature="not_callable")),
            "terminal",
            args,
            err_out,
            is_error=False,
        )
        == 0
    )
    assert (
        record_doom_loop_outcome_and_pivot(
            SimpleNamespace(guardrail_controller=SimpleNamespace(record_error_signature=lambda *_a: "bad")),
            "terminal",
            args,
            err_out,
            is_error=False,
        )
        == 0
    )
    h_gc = SimpleNamespace(guardrail_controller=gc)
    assert (
        record_doom_loop_outcome_and_pivot(
            h_gc, "terminal", args, "RBAC denied: admin privilege required", is_error=True, error_code="SECURITY_BLOCK"
        )
        == 0
    )
    assert record_doom_loop_outcome_and_pivot(h_gc, "read_file", {"path": "a.py"}, "ok", is_error=False) == 0

    surf = SessionSurface()
    deferred: list[dict[str, Any]] = []
    assert (
        record_doom_loop_outcome_and_pivot(
            h_gc, "terminal", args, err_out, is_error=False, active_surface=surf, deferred_user_events=deferred
        )
        == 1
    )
    assert (
        record_doom_loop_outcome_and_pivot(
            h_gc, "terminal", args, err_out, is_error=False, active_surface=surf, deferred_user_events=deferred
        )
        == 2
    )
    assert deferred == []
    before = _mast_count(MastFailureMode.FM_1_3, "ToolGuardrailController")
    cnt = record_doom_loop_outcome_and_pivot(
        h_gc, "terminal", args, err_out, is_error=False, active_surface=surf, deferred_user_events=deferred
    )
    assert cnt == 3
    assert len(deferred) == 1 and 'type="doom-loop-pivot"' in deferred[0]["content"]
    assert _mast_count(MastFailureMode.FM_1_3, "ToolGuardrailController") == before + 1

    # Elastic turn extension refuses when is_stalled or repeated_error_signature_count >= 2, grants when clean progress
    assert ContextBudgetManager.maybe_extend_elastic_turns(
        None,
        is_stalled=False,
        base_max_turns=8,
        turns=7,
        effective_max_turns=8,
        elastic_max_turns_ceiling=16,
        max_total_steps=24,
        unpersisted_validation_failures=set(),
        has_unverified_edits=True,
        repeated_error_signature_count=2,
    ) == (8, 24)
    assert ContextBudgetManager.maybe_extend_elastic_turns(
        None,
        is_stalled=True,
        base_max_turns=8,
        turns=7,
        effective_max_turns=8,
        elastic_max_turns_ceiling=16,
        max_total_steps=24,
        unpersisted_validation_failures=set(),
        has_unverified_edits=True,
        repeated_error_signature_count=0,
    ) == (8, 24)
    assert ContextBudgetManager.maybe_extend_elastic_turns(
        None,
        is_stalled=False,
        base_max_turns=8,
        turns=7,
        effective_max_turns=8,
        elastic_max_turns_ceiling=16,
        max_total_steps=24,
        unpersisted_validation_failures=set(),
        has_unverified_edits=True,
        repeated_error_signature_count=0,
    ) == (10, 30)
    # Success clears target signatures
    assert record_doom_loop_outcome_and_pivot(h_gc, "terminal", args, "10 passed", is_error=False) == 0
    assert gc.max_repeated_error_signature_count == 0

    assert resolve_workspace_read_allowance("coding") == 25
    assert resolve_workspace_read_allowance("research") == 25
    assert resolve_workspace_read_allowance("trading") == 8
    assert resolve_workspace_read_allowance(None) == 8


def test_chat_tool_router_exclusive_domain_and_p9_fixes() -> None:
    router = ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS))

    # Exclusive signatures beat overlapping read_file/search_tools
    assert router._infer_intent_domain([{"name": "read_file"}, {"name": "get_market_quote"}]) == "trading"
    assert router._infer_intent_domain([{"name": "read_file"}, {"name": "web_search"}]) == "research"
    assert router._infer_intent_domain([{"name": "read_file"}, {"name": "computer_use"}]) == "cua"
    assert router._infer_intent_domain([{"name": "apply_file_patch"}, {"name": "browser_session_navigate"}]) == "coding"
    assert router._infer_intent_domain([{"name": "read_file"}]) == "coding"
    assert router._infer_intent_domain([{"name": "get_economic_calendar"}]) == "trading"

    # Coding + browser query includes browser_session_navigate/snapshot
    cb_names = [
        t["name"]
        for t in router.route_tools_for_query("Perbaiki komponen UI di src/app.tsx dan cek halaman Playwright browser")
    ]
    assert "browser_session_navigate" in cb_names and "browser_session_snapshot" in cb_names

    # Long/comprehensive coding audit includes start_autonomous_mission
    long_coding = [
        t["name"]
        for t in router.route_tools_for_query(
            "Lakukan audit menyeluruh architecture codebase src/monika secara otonom dan perbaiki semua bug"
        )
    ]
    assert "start_autonomous_mission" in long_coding

    # Pure architecture research does NOT leak get_economic_calendar
    arch_tools = [
        t["name"]
        for t in router.route_tools_for_query(
            "Riset mendalam arsitektur agentic engineering harness event loop compaction secara komprehensif"
        )
    ]
    assert "get_economic_calendar" not in arch_tools
    assert "start_autonomous_mission" in arch_tools

    # Explicit coding domain escalation with mission + browser
    exp_coding = [
        t["name"]
        for t in router.route_tools_for_query(
            "Refactor app dan buka localhost:3000 di Playwright secara komprehensif end-to-end", domain="coding"
        )
    ]
    assert "browser_session_navigate" in exp_coding and "start_autonomous_mission" in exp_coding


@pytest.mark.asyncio
async def test_mast_hooks_interactive_snapshot_and_mid_batch_steering(tmp_path: Path) -> None:
    get_mast_telemetry_collector().clear()

    # Non-fatal record_mast_event error handling
    record_mast_event("NONEXISTENT_MODE_XYZ", "Test", "ignored")

    # Guardrail MAST emissions (FM_1_2)
    gate = SimpleNamespace(check_write_allowed=lambda *_a, **_k: (False, "FS_UNREAD", "must read"))
    blk = check_observed_state_write(gate, "write_file", {"path": str(tmp_path / "a.py"), "content": "x"})
    assert blk is not None and _mast_count(MastFailureMode.FM_1_2, "ToolDispatchCoordinator") >= 1
    j_lock = SimpleNamespace(is_broker_reconciliation_required=lambda _s: True)
    rblk = check_broker_reconciliation_lock(j_lock, "propose_action", "s1")
    assert rblk is not None

    # TurnResponseGuards MAST emissions (FM_1_3, FM_1_5, FM_3_2, FM_3_1)
    surf = SessionSurface()
    harness_rep = SimpleNamespace(
        llm_client=None,
        task_role="coding",
        domain_profile="coding",
        settings={},
        todo_state=None,
        get_mandatory_tool_for_stage=lambda _s: None,
        _try_fallback_swap=lambda *_a, **_k: None,
        empty_response_guard=SimpleNamespace(
            is_empty_response=lambda txt, tok: not txt and tok == 0,
            record_empty_response=lambda *_a: None,
            evaluate_retry_eligibility=lambda **_k: (True, "ok"),
            get_recovery_ladder_action=lambda **_k: SimpleNamespace(
                step=1, action_type="nudge", temperature_override=None, prune_tools=False, instruction="retry"
            ),
            record_successful_response=lambda *_a: None,
        ),
    )
    ctx_rep = SimpleNamespace(
        active_surface=surf,
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        stage_name="general",
        escalation_steps=0,
        turns=1,
        effective_max_turns=3,
        max_total_steps=10,
        total_steps=1,
        active_tools=[],
        final_text="",
        turn_state=SimpleNamespace(stop_gate_context=SimpleNamespace(has_unverified_file_edits=True)),
    )
    TurnResponseGuards.handle_post_response_guards(
        harness=harness_rep,
        ctx=ctx_rep,
        tool_calls=[],
        extracted_text=("repeat phrase " * 20).strip(),
        stop_reason="stop",
        out_tok=50,
        model_id="m",
        step_cost_dec=Decimal("0"),
        caller_temperature=None,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=0,
        length_truncated=False,
    )
    assert _mast_count(MastFailureMode.FM_1_3, "TurnResponseGuards") >= 1

    # Unfinished edits & mandatory missing & unfinished todos record FM_3_2 / FM_1_5 / FM_3_1
    ctx_rep.turns = 3
    TurnResponseGuards.finalize_unfinished_reason(harness_rep, ctx_rep, False, "completed", None)
    assert _mast_count(MastFailureMode.FM_3_2, "TurnResponseGuards") >= 1
    ctx_rep.turn_state.stop_gate_context.has_unverified_file_edits = False
    ctx_rep.turns = 2
    harness_rep.todo_state = SimpleNamespace(has_items=lambda: True, audit_completion=lambda: (False, "open"))
    term_todo, _ = TurnResponseGuards.finalize_unfinished_reason(harness_rep, ctx_rep, False, "completed", None)
    assert term_todo == "unfinished_todos"
    assert _mast_count(MastFailureMode.FM_3_1, "TurnResponseGuards") >= 1
    h_trade = SimpleNamespace(
        domain_profile="trading", todo_state=None, get_mandatory_tool_for_stage=lambda _s: "propose_action"
    )
    TurnResponseGuards.finalize_unfinished_reason(
        h_trade,
        SimpleNamespace(
            active_surface=surf,
            stage_name="s",
            turns=3,
            effective_max_turns=3,
            total_steps=1,
            max_total_steps=10,
            called_tools=set(),
            turn_state=SimpleNamespace(stop_gate_context=SimpleNamespace(has_unverified_file_edits=False)),
        ),
        False,
        "completed",
        None,
    )
    assert _mast_count(MastFailureMode.FM_1_5, "TurnResponseGuards") >= 1

    # Interactive WorkspaceSnapshot pre-edit capture (cached per turn + non-fatal)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "f.py").write_text("x = 1\n", encoding="utf-8")
    snap_dir = tmp_path / "snap.git"
    tstate = SimpleNamespace(turn_id="t1", metadata={})
    ctx_guard = {"interactive_chat": True, "workspace_cwd": str(ws), "snapshot_dir": str(snap_dir)}
    sid1 = await maybe_capture_interactive_workspace_snapshot(
        "write_file", {"path": str(ws / "f.py")}, ctx_guard, tstate
    )
    sid2 = await maybe_capture_interactive_workspace_snapshot(
        "write_file", {"path": str(ws / "f.py")}, ctx_guard, tstate
    )
    assert sid1 is not None and sid2 == sid1
    assert (
        await maybe_capture_interactive_workspace_snapshot("read_file", {"path": str(ws / "f.py")}, ctx_guard, tstate)
        is None
    )
    assert (
        await maybe_capture_interactive_workspace_snapshot(
            "write_file", {"path": str(ws / "f.py")}, {"interactive_chat": False}, tstate
        )
        is None
    )
    assert (
        await maybe_capture_interactive_workspace_snapshot(
            "write_file",
            {"path": str(ws / "f.py")},
            {"interactive_chat": True, "workspace_cwd": str(tmp_path / "missing_dir")},
            SimpleNamespace(turn_id="tm", metadata={}),
        )
        is None
    )
    with patch(
        "monika.core.primitives.workspace_snapshot.WorkspaceSnapshot.capture_snapshot_async",
        AsyncMock(return_value=None),
    ):
        assert (
            await maybe_capture_interactive_workspace_snapshot(
                "write_file",
                {"path": str(ws / "f.py")},
                {"interactive_chat": True, "snapshot_dir": str(snap_dir)},
                SimpleNamespace(turn_id="t_none", metadata={}),
            )
            is None
        )
    with patch(
        "monika.core.primitives.workspace_snapshot.WorkspaceSnapshot.capture_snapshot_async",
        AsyncMock(side_effect=OSError("git fail")),
    ):
        assert (
            await maybe_capture_interactive_workspace_snapshot(
                "write_file",
                {"path": str(ws / "f.py")},
                {"interactive_chat": True, "workspace_cwd": str(ws)},
                SimpleNamespace(turn_id="t_err", metadata={}),
            )
            is None
        )

    # has_pending_steering variants
    h_steer = SimpleNamespace(_steering_queue=deque(["stop now"]))
    assert has_pending_steering(h_steer, None) is True
    h_empty = SimpleNamespace(_steering_queue=deque())
    assert has_pending_steering(h_empty, None) is False
    assert has_pending_steering(h_empty, ["plain_list"]) is True
    assert has_pending_steering(h_empty, SimpleNamespace(steering_queue=["x"])) is True
    q_async: asyncio.Queue[str] = asyncio.Queue()
    assert has_pending_steering(h_empty, q_async) is False
    q_async.put_nowait("redirect")
    assert has_pending_steering(h_empty, q_async) is True

    # Mid-batch steering preemption in OrderedToolScheduler + execute_batch_with_post_edit
    executed: list[str] = []
    steer_flag = False

    async def _exec(call: PlannedToolCall) -> ToolCallOutcome:
        nonlocal steer_flag
        executed.append(call.call_id)
        if call.call_id == "c1":
            steer_flag = True
        return ToolCallOutcome(call_id=call.call_id, name=call.name, content="ok", is_error=False)

    sched = OrderedToolScheduler(max_parallel_tool_calls=1)
    calls = [
        PlannedToolCall(
            call_id="c1", name="write_file", arguments={"path": str(ws / "a.txt")}, is_concurrency_safe=False
        ),
        PlannedToolCall(
            call_id="c2", name="write_file", arguments={"path": str(ws / "b.txt")}, is_concurrency_safe=False
        ),
        PlannedToolCall(
            call_id="c3", name="read_file", arguments={"path": str(ws / "c.txt")}, is_concurrency_safe=True
        ),
    ]
    outs = await execute_batch_with_post_edit(
        sched, calls=calls, execute_fn=_exec, workspace_root=ws, steering_check_fn=lambda: steer_flag
    )
    assert executed == ["c1"]
    assert outs[1].is_error and outs[1].error_code == "STEERING_INTERRUPTED"
    assert outs[2].is_error and outs[2].error_code == "STEERING_INTERRUPTED"

    # Serial loop preemption when steering flips between prepare_fn (Stage 1) and execution (Stage 2)
    stage2_flag = False
    s_outs = await sched.execute_batch(
        calls=calls[:1],
        prepare_fn=lambda _c: None,
        execute_fn=_exec,
        steering_check_fn=lambda: stage2_flag,
    )
    assert len(s_outs) == 1

    def _trip_during_prepare(_c: PlannedToolCall) -> None:
        nonlocal stage2_flag
        stage2_flag = True

    s_outs2 = await sched.execute_batch(
        calls=calls[:1],
        prepare_fn=_trip_during_prepare,
        execute_fn=_exec,
        steering_check_fn=lambda: stage2_flag,
    )
    assert s_outs2[0].is_error and s_outs2[0].error_code == "STEERING_INTERRUPTED"

    class _LegacySched:
        async def execute_batch(self, calls: Any, execute_fn: Any) -> list[ToolCallOutcome]:
            return [await execute_fn(c) for c in calls]

    leg_outs = await execute_batch_with_post_edit(
        _LegacySched(), calls=calls[:1], execute_fn=_exec, workspace_root=ws, steering_check_fn=lambda: False
    )
    assert len(leg_outs) == 1
    with patch("inspect.signature", side_effect=TypeError("bad sig")):
        leg_outs2 = await execute_batch_with_post_edit(
            _LegacySched(), calls=calls[:1], execute_fn=_exec, workspace_root=ws, steering_check_fn=lambda: False
        )
        assert len(leg_outs2) == 1
    with patch("monika.application.bootstrap.resolve_port", side_effect=RuntimeError("no port")):
        await emit_turn_pre_execute_event(SimpleNamespace(session=object(), turns=1, cycle_id="c1"), [])
    await emit_turn_pre_execute_event(SimpleNamespace(session=None), [])


@pytest.mark.asyncio
async def test_cli_tree_branch_checkout_and_completer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    surf = SessionSurface(session_id="cli-tree-test", persist_dir=tmp_path)
    surf.append_event(event_type="user/message", message={"role": "user", "content": "msg1"}, surface_op="append")
    surf.append_event(
        event_type="assistant/message", message={"role": "assistant", "content": "ans1"}, surface_op="append"
    )

    out = io.StringIO()
    console = Console(file=out, force_terminal=False, width=100)
    router = ChatCommandRouter(
        renderer=ChatRenderer(console=console),
        prompt_manager=ChatPromptManager(history_path=str(tmp_path / "hist.txt")),
        session_id="cli-tree-test",
        surface=surf,
        surface_dir=tmp_path,
    )
    assert (await router.handle("/tree")).handled
    assert "main" in out.getvalue()

    assert (await router.handle("/branch exp")).handled
    assert surf.active_branch == "exp"

    assert (await router.handle("/checkout main")).handled
    assert surf.active_branch == "main"

    # Validation / error branches
    assert (await router.handle("/branch")).handled
    assert (await router.handle("/branch bad_seq not_an_int")).handled
    assert (await router.handle("/branch exp")).handled  # duplicate
    assert (await router.handle("/checkout")).handled
    assert (await router.handle("/checkout missing_branch")).handled

    empty_router = ChatCommandRouter(
        renderer=ChatRenderer(console=Console(file=io.StringIO(), force_terminal=False)),
        prompt_manager=ChatPromptManager(history_path=str(tmp_path / "hist2.txt")),
        session_id="cli-empty-tree",
        surface_dir=tmp_path,
    )
    assert (await empty_router.handle("/branch b1")).handled

    comp = ChatCommandCompleter()
    assert "/tree" in [c.text for c in comp.get_completions(Document("/tr"), CompleteEvent())]
    assert "/branch" in [c.text for c in comp.get_completions(Document("/br"), CompleteEvent())]
    assert "/checkout" in [c.text for c in comp.get_completions(Document("/ch"), CompleteEvent())]

    # execute_local_turn syncs active surface from local_agent.agent_harness
    fake_agent = SimpleNamespace(
        user_id="cli-tree-test",
        agent_harness=SimpleNamespace(_active_surface=surf),
        handle=AsyncMock(return_value=("done", None)),
    )
    sess = SimpleNamespace(
        session_id="cli-tree-test",
        local_agent=fake_agent,
        renderer=ChatRenderer(console=Console(file=io.StringIO(), force_terminal=False)),
        prompt_manager=ChatPromptManager(history_path=str(tmp_path / "hist3.txt")),
        history=[],
        command_router=router,
    )
    router.surface = None
    await execute_local_turn(sess, "hello", "m1", 0.0)
    assert router.surface is surf

    # MissionRunner MAST hook
    m_rec = MissionRecord(
        mission_id="m_mast",
        goal="test mast",
        goal_hash="h" * 32,
        archetype=MissionArchetype.CODING_ENGINEERING,
        status=MissionStatus.QUEUED,
        origin_channel="cli",
        origin_chat_id="c1",
        budget=MissionBudgetPolicy(max_waves=1, max_wall_clock_hours=1.0, wave_timeout_seconds=10.0),
        criteria=MissionAcceptanceCriteria(),
        created_at=datetime.now(timezone.utc),
    )
    missions_map = {"m_mast": m_rec}

    class _MinStore:
        async def get_mission(self, mid: str) -> MissionRecord | None:
            return missions_map.get(mid)

        async def list_waves(self, mid: str, limit: int = 5) -> list[Any]:
            return []

        async def pop_pending_steering_events(self, mid: str) -> list[Any]:
            return []

        async def record_wave(self, w: Any) -> None:
            return None

        async def update_mission_state(self, mid: str, **kw: Any) -> MissionRecord | None:
            m = missions_map[mid]
            if kw.get("status"):
                m.status = kw["status"]
            if kw.get("current_wave") is not None:
                m.current_wave = kw["current_wave"]
            return m

        async def list_missions(self, **_k: Any) -> list[MissionRecord]:
            return [m_rec] if m_rec.status in ACTIVE_MISSION_STATUSES else []

    get_mast_telemetry_collector().clear()
    min_store: Any = _MinStore()
    runner = MissionRunner(
        store=min_store,
        wave_executor=AsyncMock(return_value=WaveExecutionOutcome(summary="failed wave", failed=True)),
        is_estop_fn=lambda: False,
    )
    res_m = await runner.run_mission("m_mast")
    assert res_m.status == MissionStatus.FAILED
    assert _mast_count(MastFailureMode.FM_3_2, "MissionRunner") >= 1
