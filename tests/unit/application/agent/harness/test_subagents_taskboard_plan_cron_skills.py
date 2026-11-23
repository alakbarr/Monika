from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from monika.application.agent.harness.harness_state import HarnessState
from monika.application.agent.harness.shared_task_board import (
    CASConflictError,
    CycleDependencyError,
    SharedTaskBoard,
)
from monika.application.agent.harness.subagent_coordinator import SubagentCoordinator
from monika.application.analysis.recursive_harness.prober import ScenarioBasedProbeRunner
from monika.application.analysis.recursive_harness.tree import HarnessTree
from monika.application.analysis.subagent.isolated_harness import _subagent_depth
from monika.application.analysis.tools.domain.plan_mode_tools import (
    EnterPlanModeInput,
    ExitPlanModeInput,
    ProposePlanInput,
    handle_enter_plan_mode,
    handle_exit_plan_mode,
    handle_propose_plan,
)
from monika.application.analysis.tools.handlers.interactive_question import (
    TimedQuestionWait,
    handle_ask_question,
)
from monika.application.analysis.tools.tool_guardrails import PlanModeGuard
from monika.application.graph.team_compiler import TeamCompiler
from monika.application.scheduler.unified_cron_engine import (
    UnifiedCronEngine,
    compute_next_cron_timestamp,
)
from monika.application.skills.skills_guard import SkillsGuard
from monika.application.skills.skills_hub import SkillsHub


@pytest.mark.asyncio
async def test_subagent_coordinator_deadlock_free_wait_and_sqlite_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    db_file = tmp_path / "state" / "harness_state.db"
    coord = SubagentCoordinator(max_concurrent_llm_calls=2, max_depth=3, db_path=db_file)

    async def child_work(idx: int) -> int:
        async with coord.llm_slot():
            await asyncio.sleep(0.01)
            return idx * 2

    async def parent_work(idx: int) -> int:
        async with coord.llm_slot():
            return await coord.wait_subagent(child_work(idx))

    # Even with max_concurrent_llm_calls=2 and 4 concurrent parents waiting on children,
    # releasing the parent slot inside wait_subagent prevents deadlock.
    results = await asyncio.wait_for(asyncio.gather(*(parent_work(i) for i in range(4))), timeout=3.0)
    assert results == [0, 2, 4, 6]

    rid = coord.record_run_start(parent_session_id="sess_1", role_name="macro_analyst", depth=1)
    coord.record_run_finish(rid, status="completed", result_summary="All clear")
    row = coord.get_run(rid)
    assert row is not None
    assert row["status"] == "completed"
    assert row["parent_session_id"] == "sess_1"


def test_recursive_prober_uses_deterministic_point_in_time_engine() -> None:
    tree = HarnessTree.from_dict(
        {
            "guardrails.md": "Fail-closed risk gate enabled.",
            "systemprompt.md": "Evaluate market structure with strict risk control.",
            "skills/confluence.md": "Use multi-timeframe confluence.",
        }
    )
    runner = ScenarioBasedProbeRunner()
    scenarios = [
        {"pnl": 100.0, "vix": 14.0, "spread_pips": 1.0},
        {"pnl": -40.0, "vix": 28.0, "spread_pips": 1.2},  # filtered by fail-closed guardrail
    ]
    m1 = runner(tree, {"scenarios": scenarios})
    m2 = runner(tree, {"scenarios": scenarios})
    assert m1.details.get("engine") == "PointInTimeBacktestEngine"
    assert m1.win_rate_estimate == m2.win_rate_estimate
    assert m1.details.get("final_equity") == m2.details.get("final_equity")


def test_team_compiler_preserves_roles_and_validates_yaml_tools() -> None:
    desks = TeamCompiler.list_available_desks()
    assert desks
    cfg = TeamCompiler.load_desk_config(desks[0])
    assert cfg is not None
    assert len(cfg.roles) > 0

    with pytest.raises(ValueError, match="unregistered tools"):
        TeamCompiler.validate_role_tools(["totally_fake_unknown_tool_xyz"], strict=True)


def test_shared_task_board_session_team_scoping_cas_and_kahn_cycle(tmp_path: Path) -> None:
    db_file = tmp_path / "board.db"
    b1 = SharedTaskBoard(db_path=db_file, session_id="sess_a", team_id="team_1")
    b2 = SharedTaskBoard(db_path=db_file, session_id="sess_b", team_id="team_1")

    t1 = b1.create_task("t1", "Task One", "First task")
    t2 = b2.create_task("t1", "Task One in B", "Isolated task")
    assert len(b1.list_tasks()) == 1
    assert len(b2.list_tasks()) == 1
    assert t1.title != t2.title

    claimed = b1.claim_task("t1", "agent_1", expected_revision=1)
    assert claimed.revision == 2
    with pytest.raises(CASConflictError):
        b1.claim_task("t1", "agent_2", expected_revision=1)

    b1.create_task("t2", "Task Two", "Depends on t1", dependencies=["t1"])
    with pytest.raises(CycleDependencyError):
        b1.update_dependencies("t1", ["t2"])

    b1.close()
    b2.close()


@pytest.mark.asyncio
async def test_plan_mode_tools_and_timed_question_wait() -> None:
    guard = PlanModeGuard()
    ctx = {"plan_mode_guard": guard}

    res_enter = await handle_enter_plan_mode(EnterPlanModeInput(reason="Explore first"), context=ctx)
    assert res_enter["is_plan_mode"] is True
    assert guard.evaluate("write_file", {}, context=ctx).allowed is False
    assert guard.evaluate("propose_plan", {}, context=ctx).allowed is True

    res_prop = await handle_propose_plan(ProposePlanInput(title="Fix bug", steps=["Read", "Patch"]), context=ctx)
    assert res_prop["status"] == "plan_proposed"

    res_exit = await handle_exit_plan_mode(ExitPlanModeInput(approved=True), context=ctx)
    assert res_exit["is_plan_mode"] is False
    assert guard.evaluate("write_file", {}, context=ctx).allowed is True

    waiter = TimedQuestionWait()

    async def _answer_soon() -> None:
        await asyncio.sleep(0.02)
        waiter.resolve_answer("q_fast", "Option A (Recommended)")

    asyncio.create_task(_answer_soon())
    answered = await handle_ask_question(
        questions=[{"question": "Pick one", "options": ["Option A (Recommended)", "Option B"]}],
        question_id="q_fast",
        wait_timeout_seconds=1.0,
        waiter=waiter,
    )
    assert answered["answered"] is True
    assert answered["selected_answer"] == "Option A (Recommended)"

    timed_out = await handle_ask_question(
        questions=[{"question": "Pick one", "options": ["DefaultOpt (Recommended)", "Other"]}],
        question_id="q_timeout",
        wait_timeout_seconds=0.02,
        waiter=waiter,
    )
    assert timed_out["answered"] is False
    assert timed_out["selected_answer"] == "DefaultOpt (Recommended)"


def test_unified_cron_engine_tzid_min_interval_subagent_block_and_steering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    cron_db = tmp_path / "cron.db"
    engine = UnifiedCronEngine(db_path=str(cron_db))

    ts_ny = compute_next_cron_timestamp("0 9 * * *", from_ts=1735689600.0, tzid="America/New_York")
    assert ts_ny > 1735689600.0

    with pytest.raises(ValueError, match="Invalid IANA timezone"):
        compute_next_cron_timestamp("0 9 * * *", tzid="Invalid/Zone_XYZ")

    with pytest.raises(ValueError, match="below minimum 60s"):
        engine.register_job("fast_job", "every 10s", "ping")

    token = _subagent_depth.set(1)
    try:
        with pytest.raises(PermissionError, match="Subagents are not permitted"):
            engine.register_job("sub_job", "every 5m", "ping")
    finally:
        _subagent_depth.reset(token)

    state_db = tmp_path / "state" / "harness_state.db"
    engine.enqueue_session_cron_delivery(
        "job_1", target_session_id="sess_cron", payload="Market open", db_path=state_db
    )
    hs = HarnessState()
    drained = UnifiedCronEngine.drain_cron_deliveries("sess_cron", steering_queue=hs, db_path=state_db)
    assert len(drained) == 1
    assert len(hs.steering_queue) == 1
    assert "Market open" in hs.steering_queue[0].content
    engine.close()


def test_skills_guard_syntax_error_high_and_inline_shell_blocked(tmp_path: Path) -> None:
    bad_skill = tmp_path / "bad_skill"
    bad_skill.mkdir()
    (bad_skill / "broken.py").write_text("def broken(:\n    pass\n", encoding="utf-8")

    report = SkillsGuard.audit_skill_directory(str(bad_skill), skill_name="bad_skill")
    assert any(f.rule == "SYNTAX_ERROR" and f.severity == "HIGH" for f in report.findings)

    hub = SkillsHub(search_directories=[str(tmp_path)])
    sanitized = hub._evaluate_inline_shells("Run !`rm -rf /` safely", str(tmp_path))
    assert "rm -rf" not in sanitized
    assert "[blocked_inline_shell_command]" in sanitized
