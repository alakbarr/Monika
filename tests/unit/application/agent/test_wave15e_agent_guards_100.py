"""Wave 15E tests closing exact residual gaps in verifier, dispatcher, turn_tool_guards, and post_edit_diagnostics."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.chat import _coordinator_response_verifier as ver_mod
from monika.application.agent.chat_tool_dispatcher import ChatToolDispatcher
from monika.application.agent.harness import post_edit_diagnostics as ped_mod
from monika.application.agent.harness import turn_tool_guards as ttg_mod


class _TxCtx:
    async def __aenter__(self) -> object:
        return SimpleNamespace()

    async def __aexit__(self, *_a: object) -> bool:
        return False


@pytest.mark.asyncio
async def test_coordinator_response_verifier_pending_collection_branches() -> None:
    # Covers 384->390 (consume_turn_pending_actions returns non-list), 386-388 (_last_intercepted_pending fallback),
    # 392->399 (proposed_call yields None / duplicate action_id)
    pending_obj = SimpleNamespace(
        action_id="act-1", action_type="other_tool", tool_name="other_tool", params={"symbol": "EURUSD"}
    )

    agent1 = SimpleNamespace(
        interface="telegram",
        consume_turn_pending_actions=lambda: "not-a-list",
        _save_message=AsyncMock(),
        _create_pending_action=lambda _c: pending_obj,
        is_symbol_session_approved=lambda _s: False,
        _pending_actions={},
        _persist_pending_action=AsyncMock(),
        _background_tasks=set(),
    )
    out1 = await ver_mod.verify_and_finalize_chat_response(
        agent1,
        clean_message="halo",
        response={"reply": "ok", "tool_calls_made": 1, "grounding_verified": True, "proposed_action": {"tool": "x"}},
        preference="tier_lite",
        domain_profile="trading",
        resolved_task_role="chat_fast",
        model_label="m",
        system_prompt="sys",
        history=[],
        session_id="s1",
        get_session_fn=lambda: _TxCtx(),
        tool_executor_cls=object,
    )
    assert out1[1] is pending_obj

    agent2 = SimpleNamespace(
        interface="telegram",
        _last_intercepted_pending=pending_obj,
        _save_message=AsyncMock(),
        _create_pending_action=lambda _c: None,
        is_symbol_session_approved=lambda _s: False,
        _pending_actions={},
        _persist_pending_action=AsyncMock(),
        _background_tasks=set(),
    )
    out2 = await ver_mod.verify_and_finalize_chat_response(
        agent2,
        clean_message="halo",
        response={"reply": "ok", "tool_calls_made": 1, "grounding_verified": True, "proposed_action": {"tool": "x"}},
        preference="tier_lite",
        domain_profile="trading",
        resolved_task_role="chat_fast",
        model_label="m",
        system_prompt="sys",
        history=[],
        session_id="s1",
        get_session_fn=lambda: _TxCtx(),
        tool_executor_cls=object,
    )
    assert agent2._last_intercepted_pending is None
    assert out2[1] is pending_obj


def test_chat_tool_dispatcher_cap_catalog_coding_and_exec_audit_branches() -> None:
    # Covers 201 (cap<=10 trimming baseline_present), 418->421 (model catalog empty selected),
    # 559 (coding + backtest/indicator prefix), 647->650 (exec_audit empty selected)
    from monika.application.agent.chat_tool_router import ChatToolRouter

    baseline_gen = list(ChatToolRouter.DOMAIN_BASELINES["general"])
    tools = [
        {"name": n, "description": n, "input_schema": {"type": "object", "properties": {}}}
        for n in [*baseline_gen, "manage_custom_indicator", "read_file", "t1"]
    ]
    router = ChatToolRouter(tools)
    disp = ChatToolDispatcher(router)

    capped = disp.finalize_selected([{"name": "t1"}], intent_domain="general", max_tools=6)
    assert len(capped) <= 6

    # MODEL_CATALOG_PATTERNS and exec audit match with empty catalog -> fall through (418->421, 647->650)
    empty_disp = ChatToolDispatcher(ChatToolRouter([]))
    assert empty_disp.route_special_intents("model catalog daftar model llm") is None
    assert empty_disp.route_special_intents("cek slippage dong") is None

    # CODING + custom indicator hits 559
    res_coding = disp.route_special_intents("bikin mql5 expert advisor custom indicator backtest")
    assert res_coding is not None and any(t["name"] == "manage_custom_indicator" for t in res_coding)


def test_turn_tool_guards_surface_event_and_noncallable_clear() -> None:
    # Covers 746-747 (active_surface.append_event), 763->765 (non-callable record_command_success)
    events: list[tuple[str, object, str]] = []
    surface = SimpleNamespace(
        append_event=lambda *, event_type, message, surface_op: events.append((event_type, message, surface_op))
    )
    gc = SimpleNamespace(
        record_error_signature=lambda *_a, **_k: (3, "pivot now"),
        record_command_success="not-callable",
    )
    harness = SimpleNamespace(guardrail_controller=gc)

    cnt = ttg_mod.record_doom_loop_outcome_and_pivot(
        harness,
        "terminal",
        {"command": "pytest"},
        "Traceback (most recent call last): boom",
        is_error=True,
        active_surface=surface,
        deferred_user_events=None,
    )
    assert cnt == 3 and len(events) == 1 and events[0][0] == "user/message"

    cnt_ok = ttg_mod.record_doom_loop_outcome_and_pivot(
        harness,
        "terminal",
        {"command": "pytest"},
        "ok",
        is_error=False,
    )
    assert cnt_ok == 0


@pytest.mark.asyncio
async def test_post_edit_diagnostics_resolve_local_ruff_and_windows_cmd_wrapper(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers post_edit_diagnostics.py: 172 (shutil.which fallback), 197-198 (win .cmd comspec prefix)
    resolved = ped_mod._resolve_ruff_binary(None, is_windows=False)
    assert resolved is None or "ruff" in resolved.lower()

    captured: list[tuple[object, ...]] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"ok", b""

        def kill(self) -> None:
            return None

        async def wait(self) -> int:
            return 0

    async def _fake_exec(*cmd: object, **_kw: object) -> _FakeProc:
        captured.append(cmd)
        return _FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    rc, out = await ped_mod._run_cli_with_timeout(
        ["oxlint.cmd", "--version"],
        cwd=tmp_path,
        timeout_s=2.0,
        is_windows=True,
    )
    assert rc == 0 and out == "ok"
    assert len(captured) == 1 and captured[0][1] == "/c"
