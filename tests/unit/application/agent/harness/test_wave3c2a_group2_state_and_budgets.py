"""Wave 3C-2a Group 2 tests: 100% statement + branch coverage for state, budgets, deliverables, diagnostics."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from monika.application.agent.harness import (
    anti_slop_gate,
    interactive_todo,
    media_token_estimator,
    subagent_coordinator,
    turn_budget,
    turn_deliverables,
    turn_failure_diagnostics,
    turn_liveness,
    turn_state,
    user_approval_service,
)


# ---------------------------------------------------------------------------
# interactive_todo.py
# ---------------------------------------------------------------------------


def test_interactive_todo_all_branches() -> None:
    item_title = interactive_todo.TodoItem(id=1, title="Alpha")
    assert item_title.content == "Alpha"
    item_content = interactive_todo.TodoItem(id=2, content="Beta")
    assert item_content.title == "Beta"
    item_empty = interactive_todo.TodoItem(id=3)
    assert item_empty.content == "" and item_empty.to_dict() == {"id": "3", "content": "", "status": "pending"}

    state = interactive_todo.TodoListState()
    assert state.has_todos() is False
    assert state.has_items() is False
    assert state.has_active_todos() is False
    assert state.get_in_progress_task() is None
    assert state.all_completed() is True
    assert state.format_scaffold() == ""
    assert state.audit_completion() == (True, "No tasks in TODO list.")

    bad_list: Any = "bad"
    bad_item: Any = ["bad"]
    assert state.update_todos(bad_list)[0] is False
    assert state.update_todos(bad_item)[0] is False
    assert state.update_todos([{"content": "  "}])[0] is False
    assert state.update_todos([{"content": "X", "status": "bogus"}])[0] is False
    assert (
        state.update_todos([{"content": "A", "status": "in_progress"}, {"content": "B", "status": "in_progress"}])[0]
        is False
    )

    ok, _ = state.update_todos(
        [
            {"id": "t1", "content": "Pending task", "status": "pending"},
            {"id": "t2", "content": "Active task", "status": "in_progress"},
            {"id": "t3", "content": "Done task", "status": "completed"},
            {"id": "t4", "content": "Cancelled task", "status": "cancelled"},
        ]
    )
    assert ok is True
    assert state.has_todos() is True
    assert state.has_items() is True
    assert state.has_active_todos() is True
    in_prog = state.get_in_progress_task()
    assert in_prog is not None and in_prog.id == "t2"
    assert state.all_completed() is False
    scaffold = state.format_scaffold()
    assert "[>] IN_PROGRESS: Active task" in scaffold
    assert len(state.to_dict_list()) == 4
    assert state.audit_completion()[0] is False

    ok2, _ = state.update_todos(
        [{"content": "Done", "status": "completed"}, {"content": "Skip", "status": "cancelled"}]
    )
    assert ok2 is True
    assert state.get_in_progress_task() is None
    assert state.all_completed() is True
    assert state.audit_completion() == (True, "All tasks in TODO list are finished.")

    state.reset()
    assert state.has_todos() is False


# ---------------------------------------------------------------------------
# media_token_estimator.py
# ---------------------------------------------------------------------------


def test_media_token_estimator_all_branches() -> None:
    MTE = media_token_estimator.MediaTokenEstimator
    assert MTE.is_image_block("not-dict") is False
    assert MTE.is_image_block({"type": "text", "text": "hi"}) is False
    assert MTE.is_image_block({"type": "image"}) is True
    assert MTE.is_image_block({"inline_data": {"data": "abc"}}) is True

    bad_block: Any = "bad"
    assert MTE.estimate_image_block_tokens(bad_block) == media_token_estimator.DEFAULT_IMAGE_TOKENS
    assert MTE.estimate_image_block_tokens({"width": 750, "height": 100}) >= media_token_estimator.MIN_IMAGE_TILE_TOKENS
    assert MTE.estimate_image_block_tokens({"width": True, "height": 100}) == media_token_estimator.DEFAULT_IMAGE_TOKENS
    assert MTE.estimate_image_block_tokens({"image_url": {"url": "data:image/png;base64," + "a" * 3000}}) >= 512
    assert (
        MTE.estimate_image_block_tokens({"image_url": {"url": "https://example.com/a.png"}})
        == media_token_estimator.DEFAULT_IMAGE_TOKENS
    )
    assert MTE.estimate_image_block_tokens({"image_url": {"url": ""}}) == media_token_estimator.DEFAULT_IMAGE_TOKENS
    assert MTE.estimate_image_block_tokens({"source": {"data": "x" * 1000}}) == 512
    assert MTE.estimate_image_block_tokens({"source": {"data": ""}}) == media_token_estimator.DEFAULT_IMAGE_TOKENS
    assert MTE.estimate_image_block_tokens({"inline_data": {"data": "y" * 1000}}) == 512
    assert MTE.estimate_image_block_tokens({"inline_data": {"data": ""}}) == media_token_estimator.DEFAULT_IMAGE_TOKENS

    empty_msg: Any = ""
    str_msg: Any = "hello world"
    assert MTE.estimate_message_tokens(empty_msg) == 0
    assert MTE.estimate_message_tokens(str_msg) >= 1
    assert MTE.estimate_message_tokens({}) == 0
    assert (
        MTE.estimate_message_tokens(
            {
                "content": [
                    {"type": "image", "width": 100, "height": 100},
                    {"type": "text", "text": "hello"},
                    {"type": "other", "text": 12345},
                    {"type": "empty_block"},
                    "raw_string_block",
                ],
                "tool_calls": [{"name": "ping"}],
            }
        )
        > 0
    )
    assert MTE.estimate_message_tokens({"content": 999, "tool_calls": [{"name": "p"}]}) >= 1
    assert MTE.estimate_messages_tokens([{"content": "abcd"}, {"content": ["efgh"]}]) >= 2
    assert MTE.estimate_messages_chars([{"content": "abcd"}]) == 4

    assert media_token_estimator.offload_historical_charts([]) == []
    msgs = [
        {"role": "user", "content": "plain"},
        {"role": "user", "content": [{"type": "text", "text": "only text"}]},
        {"role": "user", "content": [{"type": "image", "width": 100, "height": 100}, {"type": "text", "text": "keep"}]},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": [{"inline_data": {"data": "abc"}}]},
        {"role": "assistant", "content": "a2"},
    ]
    offloaded = media_token_estimator.offload_historical_charts(msgs, retain_recent_turns=2)
    assert offloaded[2]["content"][0]["type"] == "text"
    assert "OFFLOADED" in offloaded[2]["content"][0]["text"]
    assert offloaded[4]["content"][0]["inline_data"]["data"] == "abc"


# ---------------------------------------------------------------------------
# user_approval_service.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_approval_service_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = user_approval_service.UserApprovalService(default_timeout_seconds=0.2)
    svc._max_audit_records = 3

    # Register > 64 scoped answerers to trigger eviction
    async def _allow(_a: str, _d: str, _det: Dict[str, Any]) -> user_approval_service.ApprovalOutcome:
        return user_approval_service.ApprovalOutcome.ALLOWED_ONCE

    for i in range(66):
        svc.register_answerer(_allow, scope=f"scope-{i}")
    assert len(svc._scoped_answerers) == 64
    svc.unregister_answerer(scope="scope-1")

    # Scoped hit
    res1 = await svc.request_approval("exec", "run", details={"session_id": "scope-2"})
    assert res1 == user_approval_service.ApprovalOutcome.ALLOWED_ONCE

    # Global answerer timeout + exception
    async def _timeout(_a: str, _d: str, _det: Dict[str, Any]) -> user_approval_service.ApprovalOutcome:
        await asyncio.sleep(1.0)
        return user_approval_service.ApprovalOutcome.ALLOWED_ONCE

    svc.register_answerer(_timeout)
    assert (
        await svc.request_approval("exec", "slow", timeout_seconds=0.01)
        == user_approval_service.ApprovalOutcome.UNAVAILABLE
    )

    async def _boom(_a: str, _d: str, _det: Dict[str, Any]) -> user_approval_service.ApprovalOutcome:
        raise RuntimeError("answerer crash")

    svc.register_answerer(_boom)
    assert await svc.request_approval("exec", "boom") == user_approval_service.ApprovalOutcome.UNAVAILABLE
    svc.unregister_answerer()

    # No answerer -> ApprovalHub inactive -> UNAVAILABLE
    fake_hub = SimpleNamespace(has_active_listeners=False)
    monkeypatch.setattr("monika.domain.risk.approval_hub.ApprovalHub.get_instance", classmethod(lambda cls: fake_hub))
    assert await svc.request_approval("exec", "no-hub") == user_approval_service.ApprovalOutcome.UNAVAILABLE

    # ApprovalHub active -> approved True / False / Exception
    class _ActiveHub:
        has_active_listeners = True

        def __init__(self, approved: bool, fail: bool = False) -> None:
            self._approved = approved
            self._fail = fail

        def create_request(self, **_kwargs: Any) -> Any:
            return SimpleNamespace(token="tok-1")

        async def await_decision(self, _tok: str, timeout_seconds: float = 60.0) -> tuple[bool, str]:
            if self._fail:
                raise RuntimeError("hub err")
            return self._approved, "ok"

    monkeypatch.setattr(
        "monika.domain.risk.approval_hub.ApprovalHub.get_instance", classmethod(lambda cls: _ActiveHub(True))
    )
    assert await svc.request_approval("exec", "hub-ok") == user_approval_service.ApprovalOutcome.ALLOWED_ONCE

    monkeypatch.setattr(
        "monika.domain.risk.approval_hub.ApprovalHub.get_instance", classmethod(lambda cls: _ActiveHub(False))
    )
    assert await svc.request_approval("exec", "hub-no") == user_approval_service.ApprovalOutcome.REJECTED

    monkeypatch.setattr(
        "monika.domain.risk.approval_hub.ApprovalHub.get_instance",
        classmethod(lambda cls: _ActiveHub(False, fail=True)),
    )
    assert await svc.request_approval("exec", "hub-err") == user_approval_service.ApprovalOutcome.UNAVAILABLE

    # Audit history trimmed to _max_audit_records=3
    hist = await svc.get_audit_history(limit=10)
    assert len(hist) == 3
    assert user_approval_service.get_user_approval_service() is not None


# ---------------------------------------------------------------------------
# anti_slop_gate.py
# ---------------------------------------------------------------------------


def test_anti_slop_gate_all_branches() -> None:
    gate = anti_slop_gate.AntiSlopQualityGate
    v_ok = gate.evaluate("   ")
    assert bool(v_ok) is True

    v_slop = gate.evaluate(
        "Let us delve into this topic [insert details] 🚀",
        stage_name="general",
        forbid_emojis=True,
    )
    assert bool(v_slop) is False and len(v_slop.violations) == 3

    # Quantitative grounding failure
    long_fluff = "Market momentum remains broadly constructive across sessions with notable buyer interest " * 3
    v_quant = gate.evaluate(long_fluff, stage_name="per_asset_EURUSD", require_quantitative_grounding=True)
    assert v_quant.passed is False

    # Trading directional >=250 chars without anchors and without invalidation
    dir_no_inv = ("We should buy EURUSD immediately because trend structure looks strong right now. " * 4).strip()
    v_dir = gate.evaluate(dir_no_inv, stage_name="trading_debate")
    assert v_dir.passed is False and len(v_dir.violations) == 2

    # Trading directional with anchors and invalidation passes
    dir_ok = (
        "We recommend BUY EURUSD at 1.0850 with ATR 0.0065 and RSI 58.2; "
        "invalidation below 1.0810 stop loss level keeps risk bounded at 1.0%."
        + " Additional structural notes on DXY 104.2 and OTE 0.705."
        * 3
    )
    assert gate.evaluate(dir_ok, stage_name="trading_debate", require_quantitative_grounding=True).passed is True

    # Coding ungrounded vs grounded claim vs clean coding text without claim, and forbid_emojis=True clean text
    assert gate.evaluate("Clean analysis text without emojis.", stage_name="general", forbid_emojis=True).passed is True
    assert gate.evaluate("Implemented parser helper cleanly.", stage_name="coding_agent").passed is True
    assert gate.evaluate("All tests pass and fixed.", stage_name="coding_agent").passed is False
    assert gate.evaluate("All tests pass in tests/unit/test_a.py via pytest.", stage_name="coding_agent").passed is True

    # sanitize_surface_slop
    assert gate.sanitize_surface_slop("") == ""
    cleaned = gate.sanitize_surface_slop(
        "Certainly! Here is the answer:\n\nLine 1 🔥\n\n\n\nLine 2\nFeel free to ask!",
        strip_emojis=True,
    )
    assert "Certainly!" not in cleaned and "🔥" not in cleaned and "Feel free" not in cleaned
    kept_emoji = gate.sanitize_surface_slop("Result: 🚀", strip_emojis=False)
    assert "🚀" in kept_emoji

    # smart_distill_text
    assert anti_slop_gate.smart_distill_text(None) == ""
    assert anti_slop_gate.smart_distill_text("   ") == ""
    assert anti_slop_gate.smart_distill_text("Short text.") == "Short text."

    multi_sent = (
        "First lead sentence without numbers. "
        "Second sentence mentions EURUSD at 1.0850 and 1.2% risk. "
        "Third sentence mentions ATR 0.0065 and RSI 62. "
        "Fourth trailing note."
    )
    distilled_s = anti_slop_gate.smart_distill_text(multi_sent, max_chars=140, max_sentences=2)
    assert "Second sentence" in distilled_s

    distilled_trunc = anti_slop_gate.smart_distill_text(
        "Alpha 1.1. Beta 2.2. Gamma 3.3. Delta 4.4.",
        max_chars=22,
    )
    assert len(distilled_trunc) <= 22

    clause_snap = anti_slop_gate.smart_distill_text(
        "Single very long clause before delimiter, followed by many extra trailing characters that exceed limit",
        max_chars=50,
    )
    assert clause_snap.endswith(".")

    word_snap = anti_slop_gate.smart_distill_text("Wordone Wordtwo Wordthree Wordfour Wordfive", max_chars=20)
    assert word_snap.endswith("...")


# ---------------------------------------------------------------------------
# subagent_coordinator.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_subagent_coordinator_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    coord = subagent_coordinator.SubagentCoordinator(
        max_concurrent_llm_calls=2,
        max_depth=2,
        max_total_agents_per_tree=2,
        subtree_cost_cap_usd=Decimal("1.00"),
        db_path=tmp_path / "sub.db",
    )

    # Access semaphore outside running loop (force RuntimeError in get_running_loop)
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(RuntimeError("no loop")))
    sem_no_loop = coord.semaphore
    assert sem_no_loop is not None
    monkeypatch.undo()

    # Wait without holding slot vs while holding slot, with and without timeout
    assert await coord.wait_subagent(asyncio.sleep(0, result="no-slot")) == "no-slot"
    async with coord.llm_slot():
        res_slot = await coord.wait_subagent(asyncio.sleep(0, result="with-slot"), timeout_seconds=1.0)
        assert res_slot == "with-slot"

    # Depth / tree count / cost cap / port errors
    with pytest.raises(ValueError):
        coord.record_run_start("sess-1", "researcher", depth=3)

    class _FakeStore:
        def __init__(self, fail: bool = False, row: Any = None) -> None:
            self.fail = fail
            self.row = row

        def record_subagent_run_start(self, **_kw: Any) -> None:
            if self.fail:
                raise RuntimeError("db start err")

        def record_subagent_run_finish(self, **_kw: Any) -> None:
            if self.fail:
                raise RuntimeError("db finish err")

        def get_subagent_run(self, **_kw: Any) -> Any:
            if self.fail:
                raise RuntimeError("db get err")
            return self.row

    fake_store = _FakeStore(fail=False, row={"run_id": "r1", "status": "completed"})
    monkeypatch.setattr(subagent_coordinator, "resolve_port", lambda _n, _c: fake_store)

    r1 = await coord.arecord_run_start("sess-1", "researcher", depth=1, run_id="r1", estimated_cost_usd=Decimal("0.60"))
    assert r1 == "r1"
    with pytest.raises(RuntimeError, match="exceed ceiling"):
        coord.record_run_start("sess-1", "researcher", depth=1, estimated_cost_usd=Decimal("0.50"))
    coord.record_run_start("sess-1", "researcher", depth=1, run_id="r2")
    with pytest.raises(RuntimeError, match="reached ceiling"):
        coord.record_run_start("sess-1", "researcher", depth=1)

    await coord.arecord_run_finish("r1", "completed", result_summary="ok", error="none")
    assert await coord.aget_run("r1") == {"run_id": "r1", "status": "completed"}

    fake_store.row = None
    assert coord.get_run("missing") is None

    # Port failure paths
    monkeypatch.setattr(subagent_coordinator, "resolve_port", lambda _n, _c: _FakeStore(fail=True))
    r3 = coord.record_run_start("sess-2", "coder", depth=1)
    coord.record_run_finish(r3, "failed")
    assert coord.get_run(r3) is None


# ---------------------------------------------------------------------------
# turn_liveness.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_liveness_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    hang_msgs: List[str] = []
    cancel_ev = asyncio.Event()
    dummy_task = asyncio.create_task(asyncio.sleep(10.0))

    wd = turn_liveness.TurnLivenessWatchdog(
        turn_id="t1",
        timeout_seconds=50.0,
        stall_timeout_seconds=10.0,
        check_interval_seconds=2.0,
        on_hang_detected=hang_msgs.append,
        task_to_cancel=dummy_task,
        cancel_event=cancel_ev,
        abort_on_hang=True,
    )
    wd.set_task_to_cancel(dummy_task)
    assert wd.generation == 0
    assert wd.advance_generation(2) == 2
    wd.record_activity(step_name="step1", chunk_len=1)
    wd.record_activity(step_name="", chunk_len=0)
    wd.stop()  # stop when not started

    # Deterministic monitor loop ticks via fake clock + sleep
    mono_vals = iter([100.0, 100.0, 102.0, 102.0, 104.0, 104.0, 118.0, 118.0, 120.0, 120.0, 200.0])
    wall_vals = iter([1000.0, 1000.0, 1020.0, 1020.0, 1022.0, 1022.0, 1036.0, 1036.0, 1038.0, 1038.0, 1118.0])

    # Let's drive each branch cleanly in focused watchdog runs
    async def _fast_sleep(_sec: float) -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr(turn_liveness, "_real_asyncio_sleep", _fast_sleep)

    # 1. Sleep/resume branch -> generation advance branch -> generation stall branch -> deadlock branch
    seq_mono = [
        0.0,  # iter 1 before
        1.0,  # iter 1 after (delta_wall=70 >> delta_mono=1 -> sleep/resume)
        2.0,  # iter 2 before
        4.0,  # iter 2 after (gen advanced)
        5.0,  # iter 3 before
        20.0,  # iter 3 after (delta_mono=15 <= 60; stall=20-1=19 > 10)
        21.0,  # iter 4 before (sleep raises ValueError)
        22.0,  # iter 5 before
        60.0,  # iter 5 after (delta_mono=38 <= 60; idle=60-1=59 > 50 -> deadlock!)
    ]
    seq_wall = [
        1000.0,  # iter 1 before
        1070.0,  # iter 1 after
        1071.0,  # iter 2 before
        1073.0,  # iter 2 after
        1074.0,  # iter 3 before
        1089.0,  # iter 3 after
        1090.0,  # iter 4 before
        1091.0,  # iter 5 before
        1129.0,  # iter 5 after
    ]
    idx_m = {"i": 0}
    idx_w = {"i": 0}

    def fake_mono() -> float:
        i = idx_m["i"]
        idx_m["i"] += 1
        return seq_mono[i] if i < len(seq_mono) else 200.0

    def fake_wall() -> float:
        i = idx_w["i"]
        idx_w["i"] += 1
        return seq_wall[i] if i < len(seq_wall) else 1200.0

    wd2 = turn_liveness.TurnLivenessWatchdog(
        turn_id="t2",
        timeout_seconds=50.0,
        stall_timeout_seconds=10.0,
        check_interval_seconds=20.0,
        on_hang_detected=hang_msgs.append,
        task_to_cancel=dummy_task,
        cancel_event=cancel_ev,
        abort_on_hang=True,
    )
    monkeypatch.setattr(turn_liveness, "time", SimpleNamespace(monotonic=fake_mono, time=fake_wall))

    # Trigger gen advance before iter 2
    wd2._is_active = True
    wd2._last_activity_mono = 0.0
    wd2._last_gen_advance_mono = 0.0
    wd2._last_checked_gen = 0
    wd2._generation_counter = 1

    # Also test exception branch in _monitor_loop
    sleep_calls = {"n": 0}

    async def _sleep_with_err(_sec: float) -> None:
        sleep_calls["n"] += 1
        if sleep_calls["n"] == 2:
            wd2._generation_counter = 2  # advance gen between iter 1 and 2
        if sleep_calls["n"] == 3:
            wd2._last_gen_advance_mono = 1.0
        if sleep_calls["n"] == 4:
            raise ValueError("transient watchdog glitch")
        await asyncio.sleep(0)

    monkeypatch.setattr(turn_liveness, "_real_asyncio_sleep", _sleep_with_err)
    await wd2._monitor_loop()
    assert wd2.hang_detected is True
    assert cancel_ev.is_set() is True
    with pytest.raises(asyncio.CancelledError):
        await dummy_task
    assert dummy_task.cancelled() is True
    assert any("stalled" in m for m in hang_msgs)
    assert any("deadlocked" in m for m in hang_msgs)

    # Normal async context manager start/stop + idle stall check with on_hang_detected=None
    import time as _stdlib_time

    monkeypatch.setattr(turn_liveness, "time", _stdlib_time)
    monkeypatch.setattr(turn_liveness, "_real_asyncio_sleep", asyncio.sleep)
    async with turn_liveness.TurnLivenessWatchdog(turn_id="t3", check_interval_seconds=5.0) as wd3:
        assert wd3._watchdog_task is not None
    assert wd3._watchdog_task.done()

    # Cover branches where callbacks/events/task are None during stall & deadlock, and clean stop when _is_active becomes False
    monkeypatch.setattr(turn_liveness, "_real_asyncio_sleep", _fast_sleep)
    wd_none = turn_liveness.TurnLivenessWatchdog(
        turn_id="t4",
        timeout_seconds=5.0,
        stall_timeout_seconds=1.0,
        check_interval_seconds=100.0,
        on_hang_detected=None,
        task_to_cancel=None,
        cancel_event=None,
        abort_on_hang=False,
    )
    ticks = iter([0.0, 0.0, 0.0, 2.0, 2.0, 4.0, 4.0, 20.0])
    monkeypatch.setattr(
        turn_liveness, "time", SimpleNamespace(monotonic=lambda: next(ticks, 20.0), time=lambda: 1000.0)
    )
    wd_none._is_active = True
    wd_none._last_activity_mono = 0.0
    wd_none._last_gen_advance_mono = 0.0
    await wd_none._monitor_loop()
    assert wd_none.hang_detected is True

    # Also test while loop exiting cleanly when _is_active turns False + abort_on_hang=True with already-done task
    done_task = asyncio.create_task(asyncio.sleep(0))
    await done_task
    wd_stop = turn_liveness.TurnLivenessWatchdog(
        turn_id="t5",
        timeout_seconds=1.0,
        check_interval_seconds=100.0,
        task_to_cancel=done_task,
        abort_on_hang=True,
    )
    wd_stop._is_active = False
    await wd_stop._monitor_loop()

    ticks_done = iter([0.0, 10.0])
    monkeypatch.setattr(
        turn_liveness, "time", SimpleNamespace(monotonic=lambda: next(ticks_done, 10.0), time=lambda: 1000.0)
    )
    wd_stop._is_active = True
    wd_stop._last_activity_mono = 0.0
    await wd_stop._monitor_loop()

    async with turn_liveness.TurnLivenessWatchdog(turn_id="t6", check_interval_seconds=5.0) as wd6:
        wd6._watchdog_task = None


# ---------------------------------------------------------------------------
# turn_budget.py
# ---------------------------------------------------------------------------


def test_turn_budget_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    cost = turn_budget.calculate_turn_cost_usd("claude-sonnet-4-5", 1000, 500, cached_tokens=100)
    assert cost >= 0.0

    # Dict settings with domain + task_role overrides + non-dict settings objects
    settings_dict = {
        "harness": {"domain_budgets": {"trading": {"max_turn_cost_usd": 2.5, "max_wall_clock_seconds": 90.0}}},
        "llm": {"task_roles": {"analyst": {"max_turn_cost_usd": 4.0, "max_wall_clock_seconds": 0}}},
    }
    assert turn_budget.resolve_domain_turn_budgets(settings_dict, "trading", "analyst") == (4.0, None)

    @dataclass
    class _PairCfg:
        items: list[tuple[str, Any]]

        def __iter__(self) -> Any:
            return iter(self.items)

    obj_settings = SimpleNamespace(
        harness=_PairCfg([("domain_budgets", {"coding": _PairCfg([("max_turn_cost_usd", 1.25)])})]),
        llm=_PairCfg([("task_roles", {"coder": _PairCfg([("max_wall_clock_seconds", 45.0)])})]),
    )
    obj_any: Any = obj_settings
    assert turn_budget.resolve_domain_turn_budgets(obj_any, "coding", "coder") == (1.25, 45.0)
    assert turn_budget.resolve_domain_turn_budgets({}, "trading", None) == (1.5, 180.0)
    assert turn_budget.resolve_domain_turn_budgets({"llm": {"task_roles": []}}, "trading", "analyst") == (1.5, 180.0)
    assert turn_budget.resolve_domain_turn_budgets(
        {"llm": {"task_roles": {"analyst": _PairCfg([("other", 1)])}}}, "trading", "analyst"
    ) == (1.5, 180.0)
    assert turn_budget.resolve_domain_turn_budgets(
        {"llm": {"task_roles": {"analyst": {"max_turn_cost_usd": 3.0}}}}, "trading", "analyst"
    ) == (3.0, 180.0)
    assert turn_budget.resolve_domain_turn_budgets(
        {"llm": {"task_roles": {"analyst": None}}}, "trading", "analyst"
    ) == (1.5, 180.0)

    # WallClockBudgetManager
    now = {"t": 1000.0}
    monkeypatch.setattr(turn_budget.time, "time", lambda: now["t"])
    mgr = turn_budget.WallClockBudgetManager(budget_seconds=100.0, wrapup_ratio=0.8)
    assert mgr.remaining_seconds == 100.0
    assert mgr.is_expired is False
    assert mgr.should_inject_wrapup() is False
    now["t"] = 1085.0
    assert mgr.should_inject_wrapup() is True
    mgr.mark_wrapup_injected()
    assert mgr.should_inject_wrapup() is False
    assert "WRAP-UP" in mgr.get_wrapup_notice()
    now["t"] = 1105.0
    assert mgr.is_expired is True
    mgr.reset()
    mgr.reset(budget_seconds=50.0)
    assert mgr.budget_seconds == 50.0

    # TurnPreflightGate
    assert turn_budget.TurnPreflightGate.validate_context_floor(1024, 4096)[0] is False
    assert turn_budget.TurnPreflightGate.validate_context_floor(8192, 4096)[0] is True
    assert turn_budget.TurnPreflightGate.calculate_token_pressure(100, 0) == 1.0
    assert turn_budget.TurnPreflightGate.calculate_token_pressure(500, 1000) == 0.5
    assert turn_budget.TurnPreflightGate.compression_warrants_another_pass(0, 0) is False
    assert turn_budget.TurnPreflightGate.compression_warrants_another_pass(1000, 990) is False
    assert turn_budget.TurnPreflightGate.compression_warrants_another_pass(1000, 800) is True

    # TurnBudgetEnforcer
    enf_none = turn_budget.TurnBudgetEnforcer(max_turn_cost_usd=0, max_turn_wall_clock_seconds=0)
    assert enf_none.check_cost_ceiling(99.0) == (True, "")
    assert enf_none.check_time_ceiling(999.0) == (True, "")

    enf = turn_budget.TurnBudgetEnforcer(max_turn_cost_usd=1.0, max_turn_wall_clock_seconds=10.0)
    assert enf.check_cost_ceiling(0.5) == (True, "")
    assert enf.check_cost_ceiling(1.0, is_free_tier=True) == (True, "")
    assert enf.check_cost_ceiling(1.5)[0] is False
    assert enf.check_time_ceiling(5.0) == (True, "")
    assert enf.check_time_ceiling(12.0)[0] is False


# ---------------------------------------------------------------------------
# turn_deliverables.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_deliverables_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker_nogit = turn_deliverables.TurnDeliverablesTracker(workspace_root=tmp_path)
    tracker_nogit._git_available = False
    tracker_nogit.capture_turn_start()
    assert tracker_nogit.compute_turn_diff() == []

    # Build untracked new file with OSError test and regular git diff mocking
    new_f = tmp_path / "new_file.txt"
    new_f.write_text("line1\nline2\n", encoding="utf-8")

    tracker = turn_deliverables.TurnDeliverablesTracker(workspace_root=tmp_path)
    tracker._git_available = True

    def _fake_run(cmd: List[str], **_kw: Any) -> Any:
        if cmd[:2] == ["git", "status"]:
            return SimpleNamespace(stdout="?? new_file.txt\n M mod.py\n D del.py\n?? missing_untracked.txt\nxy\n")
        # git diff
        long_diff = "\n".join(["--- a/mod.py", "+++ b/mod.py"] + [f"+added {i}" for i in range(45)] + ["-removed"])
        return SimpleNamespace(stdout=long_diff)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    tracker.capture_turn_start()
    assert "new_file.txt" in tracker._initial_status

    hunks = tracker.compute_turn_diff(target_files=[str(tmp_path / "mod.py"), "/outside/other.py"])
    assert any(h.status == "created" and h.insertions == 2 for h in hunks)
    assert any(h.status == "deleted" for h in hunks)
    assert any("more diff lines omitted" in h.hunks_preview for h in hunks)

    # OSError when reading untracked file
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("perm")))
    hunks_os = tracker.compute_turn_diff()
    assert any(h.path == "new_file.txt" for h in hunks_os)
    monkeypatch.undo()

    # Exception in capture_turn_start and compute_turn_diff
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("git err")))
    tracker.capture_turn_start()
    assert tracker.compute_turn_diff() == []

    # handle_present_deliverables + get_turn_deliverables_tracker
    assert turn_deliverables.get_turn_deliverables_tracker() is not None
    monkeypatch.setattr(turn_deliverables, "get_turn_deliverables_tracker", lambda: tracker_nogit)
    res_json = await turn_deliverables.handle_present_deliverables(
        turn_deliverables.PresentDeliverablesInput(
            title="Report",
            summary="Done",
            files_modified=["a.py"],
            verification_evidence="pytest ok",
            next_steps=["deploy"],
        )
    )
    parsed = json.loads(res_json)
    assert parsed["status"] == "ok" and parsed["deliverables"]["title"] == "Report"


# ---------------------------------------------------------------------------
# turn_failure_diagnostics.py
# ---------------------------------------------------------------------------


def test_turn_failure_diagnostics_all_branches() -> None:
    B = turn_failure_diagnostics.TurnFailureDiagnosticBuilder
    assert B.summarize_schema(None) == ""
    summary = B.summarize_schema(
        {
            "properties": {
                "sym": {"type": "string", "enum": ["EURUSD", "XAUUSD"]},
                "qty": {"type": "number"},
                "raw": "non-dict",
            },
            "required": ["sym", "raw"],
        }
    )
    assert "Required keys=" in summary and "raw (required)" in summary

    summary_noreq = B.summarize_schema(
        {"properties": {"opt": {"type": "boolean"}, "x": "not-dict"}},
        focus_fields=["opt", "x"],
    )
    assert summary_noreq.startswith("Specs=")

    # Schema error with missing keys & invalid values + hint
    diag_missing = B.from_schema_validation_error(
        turn_number=1,
        tool_name="place_order",
        tool_input={},
        error_msg="missing required symbol",
        schema={"properties": {"symbol": {"type": "string"}}, "required": ["symbol"]},
    )
    assert "Expected Schema Contract" in diag_missing.format_directive()
    assert diag_missing.to_dict()["tool_name"] == "place_order"

    diag_invalid = B.from_schema_validation_error(
        turn_number=2,
        tool_name="place_order",
        tool_input={"symbol": 123},
        error_msg="invalid type for symbol",
        schema={"properties": {"symbol": {"type": "string"}}, "required": ["symbol"]},
    )
    assert "parameter type/enum validation" in diag_invalid.root_cause

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.agent.harness.tool_repair.build_diagnostic_error_feedback",
            lambda **_kw: {"hint": ""},
        )
        diag_no_hint = B.from_schema_validation_error(
            turn_number=3,
            tool_name="ping",
            tool_input={},
            error_msg="err",
            schema={},
        )
        assert diag_no_hint.category == "tool_schema_error"

    # Tool execution error branches
    d_val = B.from_tool_execution_error(1, "submit_asset_analysis", {"x": 1}, "ditolak: missing_rr")
    assert "Domain/business validation" in d_val.root_cause
    d_to = B.from_tool_execution_error(1, "fetch_news", {"x": 1}, "Request timed out")
    assert "timeout/connection" in d_to.root_cause

    class _BadJson:
        def __str__(self) -> str:
            return "<bad>"

    d_gen = B.from_tool_execution_error(1, "calc", {"bad": _BadJson()}, "")
    assert "Unknown execution error" in d_gen.root_cause

    # Force json.dumps TypeError fallback
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(json, "dumps", lambda *_a, **_kw: (_ for _ in ()).throw(TypeError("no json")))
        d_fallback = B.from_tool_execution_error(1, "calc", {"k": "v"}, "boom")
        assert "boom" in d_fallback.root_cause

    d_guard = B.from_guardrail_verdict(1, "write_file", "ObsGate", "unread")
    assert d_guard.category == "guardrail_rejection"
    d_stop = B.from_stop_gate_rejection(1, "TradeStopGate", "missing sizing", 3)
    assert "3 turn(s) remaining" in d_stop.actionable_remediation
    d_slop = B.from_slop_rejection(1, ["slop phrase"], "trading")
    assert d_slop.to_dict().get("expected_schema_summary") is None

    # ThinkingTimeoutGuidance
    assert turn_failure_diagnostics.ThinkingTimeoutGuidance.detect("") == (False, None)
    assert turn_failure_diagnostics.ThinkingTimeoutGuidance.detect("normal error") == (False, None)
    ok_t, msg_t = turn_failure_diagnostics.ThinkingTimeoutGuidance.detect("Broken pipe", model_name="deepseek-r1")
    assert ok_t is True and msg_t is not None
    ok_e, _ = turn_failure_diagnostics.ThinkingTimeoutGuidance.detect(
        "Incomplete read", model_name="gpt-4o", elapsed_seconds=45.0
    )
    assert ok_e is True
    assert turn_failure_diagnostics.ThinkingTimeoutGuidance.detect(
        "Broken pipe", model_name="gpt-4o", elapsed_seconds=5.0
    ) == (False, None)
    assert "exceeded budget" in turn_failure_diagnostics.ThinkingTimeoutGuidance.format_turn_timeout_context(
        "o3", 40.0, 30.0
    )


# ---------------------------------------------------------------------------
# turn_state.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_state_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    ib = turn_state.IterationBudget(max_iterations=2)
    assert ib.consume() == 1
    assert ib.consume() == 2
    with pytest.raises(RuntimeError):
        ib.consume()
    ib.refund(1)
    assert ib.current_iteration == 1 and ib.is_exhausted is False
    child_cap = ib.derive_child(max_child_iterations=5)
    assert child_cap.max_iterations == 1
    child_nocap = ib.derive_child()
    assert child_nocap.max_iterations == 1

    # TurnState __post_init__ with non-empty turn_id in stop_gate_context
    st_pre = turn_state.TurnState(
        turn_id="t1",
        session_id="s1",
        user_prompt="hi",
        stop_gate_context=turn_state.StopGateContext(turn_id="preset"),
    )
    assert st_pre.stop_gate_context.turn_id == "preset"

    # Test all phase verdicts (BREAK, RETURN, RETRY_PHASE, sync, coroutine, async, exception)
    monkeypatch.setattr(turn_state, "apply_stop_gates", lambda _txt, _ctx: (True, None))

    for phase_kw in (
        "prepare_handler",
        "assemble_handler",
        "preflight_handler",
        "api_call_handler",
        "normalize_handler",
        "tool_round_handler",
    ):
        for verdict in (turn_state.TurnVerdict.BREAK, turn_state.TurnVerdict.RETURN):
            st = turn_state.TurnState(
                turn_id="t",
                session_id="s",
                user_prompt="p",
                extracted_tool_calls=[{"name": "ping"}] if phase_kw == "tool_round_handler" else [],
            )
            pm = turn_state.TurnPhaseMachine(
                budget=turn_state.IterationBudget(max_iterations=2),
                **{phase_kw: (lambda _s, v=verdict: v)},
            )
            await pm.run_turn_async(st)

        # RETRY_PHASE once then BREAK on iteration 2
        calls = {"n": 0}

        async def _retry_then_break(_s: turn_state.TurnState) -> turn_state.TurnVerdict:
            calls["n"] += 1
            return turn_state.TurnVerdict.RETRY_PHASE if calls["n"] == 1 else turn_state.TurnVerdict.BREAK

        st_r = turn_state.TurnState(
            turn_id="tr",
            session_id="s",
            user_prompt="p",
            extracted_tool_calls=[{"name": "ping"}] if phase_kw == "tool_round_handler" else [],
        )
        pm_r = turn_state.TurnPhaseMachine(
            budget=turn_state.IterationBudget(max_iterations=3),
            **{phase_kw: _retry_then_break},
        )
        await pm_r.run_turn_async(st_r)

    # Sync function returning coroutine + stop gate block then allow
    gate_calls = {"n": 0}

    def _stop_gate(_txt: str, _ctx: Any) -> tuple[bool, str | None]:
        gate_calls["n"] += 1
        return (False, "verify first") if gate_calls["n"] == 1 else (True, None)

    monkeypatch.setattr(turn_state, "apply_stop_gates", _stop_gate)

    def _sync_returning_coro(_s: turn_state.TurnState) -> Any:
        async def _inner() -> turn_state.TurnVerdict:
            return turn_state.TurnVerdict.FALLTHROUGH

        return _inner()

    st_sg = turn_state.TurnState(turn_id="tsg", session_id="s", user_prompt="p")
    pm_sg = turn_state.TurnPhaseMachine(
        budget=turn_state.IterationBudget(max_iterations=3),
        prepare_handler=_sync_returning_coro,
    )
    res_sg = await pm_sg.run_turn_async(st_sg)
    assert res_sg.has_final_response is True and len(res_sg.messages) == 1

    # Exception in handler
    async def _err_handler(_s: turn_state.TurnState) -> turn_state.TurnVerdict:
        raise ValueError("phase boom")

    pm_err = turn_state.TurnPhaseMachine(prepare_handler=_err_handler)
    with pytest.raises(ValueError, match="phase boom"):
        await pm_err.run_turn_async(turn_state.TurnState(turn_id="te", session_id="s", user_prompt="p"))

    # Tool round FALLTHROUGH leading to budget exhaustion (while loop exits normally)
    pm_exhaust = turn_state.TurnPhaseMachine(
        budget=turn_state.IterationBudget(max_iterations=1),
        tool_round_handler=lambda _s: turn_state.TurnVerdict.FALLTHROUGH,
    )
    st_exhaust = turn_state.TurnState(
        turn_id="tex",
        session_id="s",
        user_prompt="p",
        extracted_tool_calls=[{"name": "ping"}],
    )
    res_exhaust = await pm_exhaust.run_turn_async(st_exhaust)
    assert res_exhaust.has_final_response is False

    # run_turn inside running event loop (uses ThreadPoolExecutor)
    monkeypatch.setattr(turn_state, "apply_stop_gates", lambda _txt, _ctx: (True, None))
    pm_sync = turn_state.TurnPhaseMachine(budget=turn_state.IterationBudget(max_iterations=1))
    res_in_loop = pm_sync.run_turn(turn_state.TurnState(turn_id="tin", session_id="s", user_prompt="p"))
    assert res_in_loop.has_final_response is True


def test_turn_state_run_turn_outside_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(turn_state, "apply_stop_gates", lambda _txt, _ctx: (True, None))
    pm = turn_state.TurnPhaseMachine(budget=turn_state.IterationBudget(max_iterations=1))
    res = pm.run_turn(turn_state.TurnState(turn_id="tout", session_id="s", user_prompt="p"))
    assert res.has_final_response is True


def test_sandbox_tool_block_retry_guidance_and_wrapup_overrides() -> None:
    """Verify 1-shot ACP sandbox 502 recovery guidance and wall-clock wrap-up overrides."""
    from types import SimpleNamespace

    # 1. Sandbox tool block retry helper
    msgs: list[dict[str, object]] = [{"role": "user", "content": "start"}]
    assert turn_budget.apply_sandbox_tool_block_retry_guidance(msgs, RuntimeError("other 502"), 0) is None
    sandbox_exc = RuntimeError("Unexpected tool invocation blocked in stateless trading sandbox (tool=read_file)")
    assert turn_budget.apply_sandbox_tool_block_retry_guidance(msgs, sandbox_exc, 0) is True
    assert len(msgs) == 2
    # Idempotent when guidance already present
    assert turn_budget.apply_sandbox_tool_block_retry_guidance(msgs, sandbox_exc, 0) is True
    assert len(msgs) == 2
    assert turn_budget.apply_sandbox_tool_block_retry_guidance(msgs, sandbox_exc, 1) is False

    # 2. Wrap-up turn overrides
    submit_tool = {"type": "function", "function": {"name": "submit_fundamental_brief"}}
    read_tool = {"type": "function", "function": {"name": "get_macro_rates"}}
    client = SimpleNamespace(thinking_level="xhigh", resolved_thinking_level="xhigh", thinking_budget=16000)
    harness = SimpleNamespace(
        llm_client=client,
        get_mandatory_tool_for_stage=lambda stage: "submit_fundamental_brief" if stage == "fundamental" else None,
        _schema_tool_name=lambda t: t["function"]["name"],
    )
    ctx = SimpleNamespace(
        active_tools=[read_tool, submit_tool],
        active_tool_name_set={"get_macro_rates", "submit_fundamental_brief"},
        called_tools=set(),
        unpersisted_validation_failures=set(),
    )

    now_val = [668.2]
    wc = turn_budget.WallClockBudgetManager(budget_seconds=780.0, clock=lambda: now_val[0])
    wc.start_time = 0.0
    snaps: dict[int, tuple[object, dict[str, object]]] = {}

    # Not injected yet -> no-op
    assert turn_budget.resolve_wrapup_turn_overrides(harness, ctx, wc, "fundamental", 1020.0, snaps) == (None, 1020.0)
    assert turn_budget.resolve_wrapup_turn_overrides(harness, ctx, None, "fundamental", 1020.0, snaps) == (None, 1020.0)

    # Inject wrap-up
    wc.mark_wrapup_injected()
    assert turn_budget.resolve_wrapup_turn_overrides(harness, ctx, wc, "test", 1020.0, snaps) == (None, 1020.0)

    # No mandatory tool / already persisted -> no-op
    assert turn_budget.resolve_wrapup_turn_overrides(harness, ctx, wc, "chat", 1020.0, snaps) == (None, 1020.0)

    # Unpersisted mandatory tool -> prunes read tools, clamps 1020s -> 141.8s, downgrades xhigh -> medium
    tools_out, cap_out = turn_budget.resolve_wrapup_turn_overrides(harness, ctx, wc, "fundamental", 1020.0, snaps)
    assert tools_out == [submit_tool]
    assert 141.0 <= cap_out <= 142.5
    assert client.thinking_level == "medium"
    assert client.resolved_thinking_level == "medium"
    assert id(client) in snaps and snaps[id(client)][1]["thinking_level"] == "xhigh"

    # Second call: thinking_level is already "medium" (non-extreme branch)
    tools_out2, _ = turn_budget.resolve_wrapup_turn_overrides(harness, ctx, wc, "fundamental", 1020.0, snaps)
    assert tools_out2 == [submit_tool]

    # Client without resolved_thinking_level & already in snapshots
    client_plain = SimpleNamespace(thinking_level="high")
    harness_plain = SimpleNamespace(
        llm_client=client_plain,
        get_mandatory_tool_for_stage=lambda _s: "submit_fundamental_brief",
        _schema_tool_name=lambda t: t["function"]["name"],
    )
    snaps_plain: dict[int, tuple[object, dict[str, object]]] = {
        id(client_plain): (client_plain, {"thinking_level": "high"})
    }
    turn_budget.resolve_wrapup_turn_overrides(harness_plain, ctx, wc, "fundamental", 1020.0, snaps_plain)
    assert client_plain.thinking_level == "medium"
