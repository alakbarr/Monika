"""Phase 3 tests: Mission Engine v2 (CODING_ENGINEERING, SSoT toolsets, 16K hydration, Dual-Gate Evaluator & PoC-E)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.agent.missions import (
    EVALUATOR_READONLY_TOOLS,
    MAX_HYDRATED_CONTEXT_CHARS,
    AutonomousMissionService,
    LlmMissionWaveExecutor,
    MissionCapabilityPack,
    MissionEvaluationVerdict,
    MissionEvaluator,
    MissionRunner,
    WaveExecutionOutcome,
    build_hydrated_wave_context,
    verify_coding_or_contract_mission,
)
from monika.application.agent.missions.mission_evaluator import (
    _extract_eval_json,
    _run_deterministic_gate,
    capture_workspace_diff_summary,
)
from monika.application.analysis.tools.definitions._strategy_lab import START_AUTONOMOUS_MISSION
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.security.tool_classification import FILE_WRITE_TOOLS, is_broker_write_tool
from monika.domain.ports.mission_store_port import (
    MissionAcceptanceCriteria,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
    MissionSteeringEvent,
    MissionWaveRecord,
    compute_goal_hash,
)
from monika.infrastructure.database.repositories.mission_store_repo import SQLiteMissionStoreRepo


def test_ssot_mission_capability_packs_and_tool_schema_canonicalization() -> None:
    unified_tool_registry._ensure_builtins_loaded()
    for archetype in MissionArchetype:
        tools = MissionCapabilityPack.tools_for(archetype)
        assert len(tools) >= 6
        for tname in tools:
            assert unified_tool_registry.get_tool(tname) is not None, f"Phantom mission tool {tname!r} in {archetype}"
            assert not is_broker_write_tool(tname), f"Broker write tool {tname!r} forbidden in {archetype}"

    # Coding & general packs include full workspace suite without broker mutations
    coding_tools = set(MissionCapabilityPack.tools_for(MissionArchetype.CODING_ENGINEERING))
    assert {
        "read_file",
        "write_file",
        "patch",
        "terminal",
        "execute_code",
        "delegate_task",
        "todo_write",
        "tool_search",
    } <= coding_tools
    assert "get_mt5_trade_history" not in set(MissionCapabilityPack.tools_for(MissionArchetype.MT5_PERFORMANCE_AUDIT))
    assert "get_trade_history" in set(MissionCapabilityPack.tools_for(MissionArchetype.MT5_PERFORMANCE_AUDIT))

    enum_vals = START_AUTONOMOUS_MISSION["input_schema"]["properties"]["archetype"]["enum"]
    assert "coding_engineering" in enum_vals


def test_criteria_contract_normalization_and_idempotent_wave_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crit = MissionAcceptanceCriteria.from_dict(
        {
            "contract_items": [
                "pytest tests/x passes",
                {"id": "C_LINT", "description": "ruff check passes"},
                {"title": "AST valid"},
                "",
                {"id": "", "description": ""},
            ],
            "workspace_root": str(tmp_path),
            "require_independent_evaluator": False,
        }
    )
    assert len(crit.contract_items) == 3
    assert crit.contract_items[0]["id"] == "C1"
    assert crit.contract_items[1]["id"] == "C_LINT"
    assert crit.require_independent_evaluator is False
    roundtrip = MissionAcceptanceCriteria.from_dict(crit.to_dict())
    assert roundtrip.contract_items == crit.contract_items
    assert MissionAcceptanceCriteria._normalize_contract_items("bad") == ()

    # Legacy standalone missions.db imports into canonical mission_events & re-opens idempotently
    from monika.infrastructure.database.legacy_runtime_importer import run_one_time_legacy_runtime_import

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    legacy_dir = tmp_path / "missions"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_db = legacy_dir / "missions.db"
    conn = sqlite3.connect(str(legacy_db))
    with conn:
        conn.executescript(
            """
            CREATE TABLE missions (
                mission_id TEXT PRIMARY KEY, goal TEXT NOT NULL, goal_hash TEXT NOT NULL, archetype TEXT NOT NULL,
                status TEXT NOT NULL, origin_channel TEXT NOT NULL, origin_chat_id TEXT NOT NULL, criteria_json TEXT NOT NULL,
                budget_json TEXT NOT NULL, current_wave INTEGER NOT NULL DEFAULT 0, no_improvement_waves INTEGER NOT NULL DEFAULT 0,
                total_exploration_trials INTEGER NOT NULL DEFAULT 0, holdout_audit_count INTEGER NOT NULL DEFAULT 0,
                best_score REAL NOT NULL DEFAULT 0.0, paid_cost_usd REAL NOT NULL DEFAULT 0.0, free_tier_tokens INTEGER NOT NULL DEFAULT 0,
                winning_profile_id TEXT, deliverable_paths_json TEXT NOT NULL DEFAULT '[]', summary_text TEXT NOT NULL DEFAULT '',
                last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE mission_waves (
                id INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT NOT NULL, wave_number INTEGER NOT NULL,
                status TEXT NOT NULL, summary TEXT NOT NULL, best_score_after REAL NOT NULL DEFAULT 0.0,
                trials_added INTEGER NOT NULL DEFAULT 0, paid_cost_usd REAL NOT NULL DEFAULT 0.0,
                free_tier_tokens INTEGER NOT NULL DEFAULT 0, elapsed_seconds REAL NOT NULL DEFAULT 0.0,
                started_at TEXT NOT NULL, finished_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO missions VALUES ('m_leg','goal','h','coding_engineering','QUEUED','cli','c1','{}','{}',0,0,0,0,0.0,0.0,0,NULL,'[]','','','now','now')"
        )
        conn.execute(
            "INSERT INTO mission_waves (mission_id,wave_number,status,summary,started_at,finished_at) VALUES ('m_leg',1,'COMPLETED','legacy row','t0','t1')"
        )
    conn.close()

    canonical_db = tmp_path / "canonical_missions.db"
    repo = SQLiteMissionStoreRepo(db_path=canonical_db)
    assert repo._engine is not None
    run_one_time_legacy_runtime_import(engine=repo._engine)
    # Re-opening canonical DB stays idempotent
    repo2 = SQLiteMissionStoreRepo(db_path=canonical_db)
    check_conn = sqlite3.connect(str(canonical_db))
    tables = {r[0] for r in check_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    check_conn.close()
    assert {"missions", "mission_events"} <= tables

    async def _exercise_repo() -> None:
        waves0 = await repo.list_waves("m_leg")
        assert len(waves0) == 1 and waves0[0].evaluation_json == {} and waves0[0].snapshot_id is None
        await repo2.record_wave(
            MissionWaveRecord(
                mission_id="m_leg",
                wave_number=2,
                status="EVAL_REJECTED",
                summary="failed eval",
                evaluation_json={"passed": False, "failed_items": ["C1"]},
                snapshot_id="snap_2",
            )
        )
        waves1 = await repo2.list_waves("m_leg")
        assert waves1[1].evaluation_json["failed_items"] == ["C1"]
        assert waves1[1].snapshot_id == "snap_2"

    try:
        asyncio.run(_exercise_repo())
    finally:
        repo.close()
        repo2.close()


def test_16k_archetype_aware_hydration_preserves_error_tails_and_omits_trading_noise(tmp_path: Path) -> None:
    assert MAX_HYDRATED_CONTEXT_CHARS == 16000
    long_traceback = (
        "FRAME INFO: noisy wrapper line\n" * 60
    ) + "ROOT_CAUSE_TAIL_MARKER: ZeroDivisionError at parser.py:42"
    m_code = MissionRecord(
        mission_id="m_code_hyd",
        goal="Fix parser edge case",
        goal_hash=compute_goal_hash("Fix parser edge case", MissionArchetype.CODING_ENGINEERING),
        archetype=MissionArchetype.CODING_ENGINEERING,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="default",
        criteria=MissionAcceptanceCriteria(
            contract_items=({"id": "C1", "description": "Unit tests pass"}, {"id": "C2", "description": "Ruff clean"}),
            workspace_root=str(tmp_path),
        ),
        deliverable_paths=[str(tmp_path / "parser.py")],
    )
    waves = [
        MissionWaveRecord(
            mission_id="m_code_hyd",
            wave_number=1,
            status="EVAL_REJECTED",
            summary=long_traceback,
            evaluation_json={
                "passed": False,
                "passed_items": ["C2"],
                "failed_items": ["CONTRACT_C1"],
                "remediation_brief": ("noise prefix " * 50) + "TAIL_FIX: handle len == 0 in parse_row",
            },
        )
    ]
    ctx = build_hydrated_wave_context(
        m_code,
        [],
        [],
        [MissionSteeringEvent(event_id=1, mission_id="m_code_hyd", instruction="Keep diff minimal", actor="op")],
        recent_waves=waves,
    )
    assert "Pareto Frontier" not in ctx
    assert "BEST_SCORE" not in ctx
    assert "- [FAIL] C1: Unit tests pass" in ctx
    assert "- [PASS] C2: Ruff clean" in ctx
    assert "ROOT_CAUSE_TAIL_MARKER: ZeroDivisionError" in ctx
    assert "TAIL_FIX: handle len == 0 in parse_row" in ctx
    assert "Keep diff minimal" in ctx

    # Exceeding 16000 caps cleanly at MAX_HYDRATED_CONTEXT_CHARS
    m_huge = MissionRecord(
        mission_id="m_huge",
        goal="X" * 17500,
        goal_hash="hh",
        archetype=MissionArchetype.CODING_ENGINEERING,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="c1",
    )
    capped = build_hydrated_wave_context(m_huge, [], [], [])
    assert len(capped) == 16000 and capped.endswith("...")


def test_deterministic_coding_contract_verifier_all_branches(tmp_path: Path) -> None:
    good_py = tmp_path / "ok.py"
    good_py.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    bad_py = tmp_path / "broken.py"
    bad_py.write_text("def broken(:\n", encoding="utf-8")

    # Fails closed on missing workspace, invalid py, missing deliverables, unverified contract & required checks
    crit_fail = MissionAcceptanceCriteria(
        workspace_root=str(tmp_path / "missing_ws"),
        contract_items=({"id": "C1", "description": "Tests pass"},),
        required_checks=("ruff_check",),
        required_deliverable_extensions=(".py", ".md"),
        required_sections=("Summary",),
        min_verified_sources=1,
    )
    res_fail = verify_coding_or_contract_mission(
        [bad_py, tmp_path / "nonexistent.py"],
        crit_fail,
        completed_checks={},
        diff_summary="",
    )
    assert res_fail.passed is False
    assert "WORKSPACE_MISSING" in res_fail.failed_gates
    assert "PYTHON_SYNTAX_ERROR" in res_fail.failed_gates
    assert "CONTRACT_C1" in res_fail.failed_gates
    assert "CHECK_ruff_check" in res_fail.failed_gates

    # No deliverables/checks/diff -> NO_VERIFIABLE_EVIDENCE
    res_empty = verify_coding_or_contract_mission([], MissionAcceptanceCriteria())
    assert res_empty.passed is False and "NO_VERIFIABLE_EVIDENCE" in res_empty.failed_gates

    # Passes when valid python deliverable + contract item + check satisfied
    crit_ok = MissionAcceptanceCriteria(
        workspace_root=str(tmp_path),
        contract_items=({"id": "C1", "description": "Tests pass"},),
        required_checks=("ruff_check",),
    )
    res_ok = verify_coding_or_contract_mission(
        [good_py],
        crit_ok,
        completed_checks={"C1": "pytest 3 passed", "ruff_check": "All checks passed"},
        diff_summary="1 file changed",
    )
    assert res_ok.passed is True and res_ok.failed_gates == []


@pytest.mark.asyncio
async def test_independent_skeptic_evaluator_default_fail_readonly_and_pass(tmp_path: Path) -> None:
    # Read-only invariant: zero file write or broker write tools in evaluator allowlist
    for tname in EVALUATOR_READONLY_TOOLS:
        assert tname not in FILE_WRITE_TOOLS
        assert not is_broker_write_tool(tname)

    assert _extract_eval_json("") is None
    assert _extract_eval_json("not json") is None
    assert _extract_eval_json('prefix {"passed": true} trailing {') == {"passed": True}
    assert _extract_eval_json('```json\n{"passed": false, "failed_items": ["X"]}\n```') == {
        "passed": False,
        "failed_items": ["X"],
    }

    target_py = tmp_path / "mod.py"
    target_py.write_text("VALUE = 42\n", encoding="utf-8")

    m_eval = MissionRecord(
        mission_id="m_eval",
        goal="Verify mod.py returns 42",
        goal_hash="h_eval",
        archetype=MissionArchetype.CODING_ENGINEERING,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="c1",
        criteria=MissionAcceptanceCriteria(
            contract_items=({"id": "C1", "description": "mod.py exposes VALUE"},),
            workspace_root=str(tmp_path),
        ),
    )

    # 1. Deterministic failure blocks LLM call cleanly
    ev_no_call = MissionEvaluator(settings={}, client_resolver=lambda _r, _s: None)
    ver_det_fail = await ev_no_call.evaluate_mission(
        m_eval,
        generator_summary="Done",
        deliverable_paths=[str(tmp_path / "missing.py")],
        completed_checks={},
    )
    assert ver_det_fail.passed is False and ver_det_fail.deterministic_passed is False

    # 2. Missing LLM client -> Default-FAIL
    ver_nocli = await ev_no_call.evaluate_mission(
        m_eval,
        generator_summary="Done",
        deliverable_paths=[str(target_py)],
        completed_checks={"C1": "checked"},
        diff_summary="mod.py modified",
    )
    assert ver_nocli.passed is False and "EVALUATOR_UNAVAILABLE" in ver_nocli.failed_items

    # 3. Client resolver exception -> Default-FAIL preserving tail
    ev_err = MissionEvaluator(
        settings={},
        client_resolver=lambda _r, _s: (_ for _ in ()).throw(RuntimeError("boom resolver")),
    )
    assert (
        await ev_err.evaluate_mission(
            m_eval,
            generator_summary="Done",
            deliverable_paths=[str(target_py)],
            completed_checks={"C1": "checked"},
        )
    ).passed is False

    # 4. Unparseable output -> Default-FAIL
    async def _unparseable(**_kw: object) -> dict:
        return {"success": True, "final_text": "looks fine I guess"}

    ev_bad_json = MissionEvaluator(settings={}, client_resolver=lambda _r, _s: SimpleNamespace())
    with (
        patch("monika.application.agent.missions.mission_evaluator.ToolExecutor"),
        patch("monika.application.agent.missions.mission_evaluator.UnifiedAgentLoop") as mock_loop,
    ):
        mock_loop.return_value.run_agent = AsyncMock(side_effect=_unparseable)
        ver_bad = await ev_bad_json.evaluate_mission(
            m_eval,
            generator_summary="Done",
            deliverable_paths=[str(target_py)],
            completed_checks={"C1": "checked"},
        )
        # Ensure fresh SessionSurface was passed with strict_readonly
        init_kw = mock_loop.call_args.kwargs
        assert init_kw["guard_context"]["autonomy_mode"] == "strict_readonly"
        assert init_kw["guard_context"]["allow_broker_write"] is False
    assert ver_bad.passed is False and "EVALUATOR_UNPARSEABLE_VERDICT" in ver_bad.failed_items

    # 5. Loop failure & runtime exception -> Default-FAIL
    with (
        patch("monika.application.agent.missions.mission_evaluator.ToolExecutor"),
        patch("monika.application.agent.missions.mission_evaluator.UnifiedAgentLoop") as mock_loop,
    ):
        mock_loop.return_value.run_agent = AsyncMock(return_value={"success": False, "error": "rate error"})
        ver_loop_fail = await ev_bad_json.evaluate_mission(
            m_eval,
            generator_summary="Done",
            deliverable_paths=[str(target_py)],
            completed_checks={"C1": "checked"},
        )
        assert ver_loop_fail.passed is False and "EVALUATOR_LOOP_FAILED" in ver_loop_fail.failed_items

        mock_loop.return_value.run_agent = AsyncMock(side_effect=RuntimeError("loop crash"))
        ver_exc = await ev_bad_json.evaluate_mission(
            m_eval,
            generator_summary="Done",
            deliverable_paths=[str(target_py)],
            completed_checks={"C1": "checked"},
        )
        assert ver_exc.passed is False and "EVALUATOR_RUNTIME_ERROR" in ver_exc.failed_items

    # 6. Clean Dual-Gate PASS
    with (
        patch("monika.application.agent.missions.mission_evaluator.ToolExecutor"),
        patch("monika.application.agent.missions.mission_evaluator.UnifiedAgentLoop") as mock_loop,
    ):
        mock_loop.return_value.run_agent = AsyncMock(
            return_value={
                "success": True,
                "final_text": json.dumps(
                    {
                        "passed": True,
                        "score": 1.0,
                        "passed_items": ["C1"],
                        "failed_items": [],
                        "evidence": ["mod.py sets VALUE = 42"],
                        "remediation_brief": "",
                    }
                ),
            }
        )
        ver_pass = await ev_bad_json.evaluate_mission(
            m_eval,
            generator_summary="Verified VALUE = 42",
            deliverable_paths=[str(target_py)],
            completed_checks={"C1": "pytest ok"},
        )
    assert ver_pass.passed is True and ver_pass.deterministic_passed is True and ver_pass.score == 1.0

    # Git diff summary capture on real temp git repo & non-git fallback
    assert await capture_workspace_diff_summary("") == ""
    assert await capture_workspace_diff_summary(str(tmp_path)) == ""
    subprocess.run(["git", "-C", str(tmp_path), "init"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@t.local"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Test"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "mod.py"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], capture_output=True, check=True)
    target_py.write_text("VALUE = 99\n", encoding="utf-8")
    diff_txt = await capture_workspace_diff_summary(str(tmp_path))
    assert "mod.py" in diff_txt

    # _run_deterministic_gate helper for research deliverable without contracts
    m_res = MissionRecord(
        mission_id="m_res",
        goal="Research",
        goal_hash="h_r",
        archetype=MissionArchetype.DEEP_RESEARCH_DELIVERABLE,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="c1",
        criteria=MissionAcceptanceCriteria(required_deliverable_extensions=(".md",), min_verified_sources=2),
    )
    assert (
        _run_deterministic_gate(
            m_res, deliverable_paths=[], completed_checks={}, diff_summary="", verified_sources_count=0
        )
        is not None
    )
    m_res_bare = MissionRecord(
        mission_id="m_r2",
        goal="Research",
        goal_hash="h_r2",
        archetype=MissionArchetype.DEEP_RESEARCH_DELIVERABLE,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="c1",
        criteria=MissionAcceptanceCriteria(),
    )
    assert (
        _run_deterministic_gate(
            m_res_bare, deliverable_paths=[], completed_checks={}, diff_summary="", verified_sources_count=0
        )
        is None
    )
    m_strat = MissionRecord(
        mission_id="m_st",
        goal="Strat",
        goal_hash="h_s",
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="c1",
        criteria=MissionAcceptanceCriteria(),
    )
    assert (
        _run_deterministic_gate(
            m_strat, deliverable_paths=[str(target_py)], completed_checks={}, diff_summary="", verified_sources_count=0
        )
        is not None
    )
    assert (
        ev_no_call.should_enforce(m_strat, []) is False
        or MissionEvaluator(default_auto_policy=True).should_enforce(m_strat, []) is False
    )


@pytest.mark.asyncio
async def test_poc_e_multi_wave_coding_reject_fix_pass_plateau_and_circuit_breakers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = SQLiteMissionStoreRepo(db_path=tmp_path / "missions_poc_e.db")
    target = tmp_path / "calc.py"
    target.write_text("def calc(x: int) -> int:\n    return x\n", encoding="utf-8")

    eval_prompts_seen: list[str] = []
    wave_prompts_seen: list[str] = []
    snapshots_captured: list[str] = []
    rollbacks: list[str] = []

    class _MockEvalClient:
        async def run_tool_agent(self, *_a: object, **_kw: object) -> object:
            return {}

    evaluator = MissionEvaluator(settings={}, client_resolver=lambda _r, _s: _MockEvalClient())

    async def _run_fake_eval_loop(
        mission: MissionRecord,
        *,
        generator_summary: str,
        deliverable_paths: tuple[str, ...] | list[str] = (),
        completed_checks: dict[str, str] | None = None,
        verified_sources_count: int = 0,
        diff_summary: str = "",
        recent_waves: list[MissionWaveRecord] | tuple[MissionWaveRecord, ...] = (),
    ) -> MissionEvaluationVerdict:
        _ = generator_summary, verified_sources_count, recent_waves
        eval_prompts_seen.append(diff_summary)
        content = target.read_text(encoding="utf-8")
        if "return x * 2" not in content:
            return MissionEvaluationVerdict(
                passed=False,
                score=0.4,
                passed_items=["C1"],
                failed_items=["CONTRACT_C2"],
                remediation_brief="TAIL_REMEDIATION: calc(5) returned 5 instead of 10; return x * 2",
                diff_summary=diff_summary,
                deterministic_passed=True,
            )
        return MissionEvaluationVerdict(
            passed=True,
            score=1.0,
            passed_items=["C1", "C2"],
            failed_items=[],
            evidence=["calc.py tested and returns x * 2"],
            diff_summary=diff_summary,
            deterministic_passed=True,
        )

    wave_calls = 0

    async def _poc_e_wave_exec(mission: MissionRecord, prompt_ctx: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        nonlocal wave_calls
        wave_calls += 1
        wave_prompts_seen.append(prompt_ctx)
        if wave_calls == 1:
            return WaveExecutionOutcome(
                summary="Implemented calc first draft (buggy)",
                completed=True,
                deliverable_paths=[str(target)],
                completed_checks={"C1": "file created", "C2": "claimed"},
            )
        # Wave 2 reads remediation brief injected by MissionRunner and fixes the code!
        assert "TAIL_REMEDIATION: calc(5) returned 5 instead of 10" in prompt_ctx
        target.write_text("def calc(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
        return WaveExecutionOutcome(
            summary="Fixed calc to return x * 2 per evaluator brief",
            completed=True,
            deliverable_paths=[str(target)],
            completed_checks={"C1": "file valid", "C2": "pytest passed"},
        )

    async def _snap_cap(m: MissionRecord) -> str:
        sid = f"snap_{m.current_wave + 1}"
        snapshots_captured.append(sid)
        return sid

    async def _snap_diff(_m: MissionRecord, sid: str) -> str:
        return f"diff@{sid}: calc.py"

    async def _snap_rb(_m: MissionRecord, sid: str) -> None:
        rollbacks.append(sid)

    m = await repo.create_mission(
        MissionRecord(
            mission_id="m_poc_e",
            goal="Implement calc(x) returning x*2",
            goal_hash="h_poc_e",
            archetype=MissionArchetype.CODING_ENGINEERING,
            status=MissionStatus.QUEUED,
            origin_channel="cli",
            origin_chat_id="default",
            criteria=MissionAcceptanceCriteria(
                contract_items=(
                    {"id": "C1", "description": "calc.py exists"},
                    {"id": "C2", "description": "calc(5)==10"},
                ),
                workspace_root=str(tmp_path),
            ),
            budget=MissionBudgetPolicy(max_waves=6, max_no_improvement_waves=2),
        )
    )
    monkeypatch.setattr(evaluator, "evaluate_mission", AsyncMock(side_effect=_run_fake_eval_loop))
    runner = MissionRunner(
        store=repo,
        wave_executor=_poc_e_wave_exec,
        is_estop_fn=lambda: False,
        evaluator=evaluator,
        snapshot_capture_fn=_snap_cap,
        snapshot_diff_fn=_snap_diff,
        snapshot_rollback_fn=_snap_rb,
    )
    final = await runner.run_mission(m.mission_id)
    assert final.status == MissionStatus.COMPLETED
    assert final.current_wave == 2
    assert snapshots_captured == ["snap_1", "snap_2"]
    assert rollbacks == []
    waves_db = await repo.list_waves("m_poc_e")
    assert waves_db[0].status == "EVAL_REJECTED" and waves_db[0].snapshot_id == "snap_1"
    assert waves_db[1].status == "COMPLETED" and waves_db[1].evaluation_json["passed"] is True

    # Circuit breaker 1: 3 consecutive Evaluator rejections -> AWAITING_OPERATOR_DECISION
    reject_eval = MissionEvaluator(settings={}, client_resolver=lambda _r, _s: None)
    monkeypatch.setattr(
        reject_eval,
        "evaluate_mission",
        AsyncMock(
            return_value=MissionEvaluationVerdict(passed=False, failed_items=["C2"], remediation_brief="still broken")
        ),
    )
    m_rej = await repo.create_mission(
        MissionRecord(
            mission_id="m_eval_3x",
            goal="Always rejected",
            goal_hash="h_rej",
            archetype=MissionArchetype.CODING_ENGINEERING,
            status=MissionStatus.QUEUED,
            origin_channel="cli",
            origin_chat_id="c1",
            criteria=MissionAcceptanceCriteria(workspace_root=str(tmp_path)),
            budget=MissionBudgetPolicy(max_waves=10, max_no_improvement_waves=10),
        )
    )

    async def _always_claim(_m: MissionRecord, _p: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        return WaveExecutionOutcome(summary="claimed", completed=True, completed_checks={"C1": "progress"})

    r_rej = MissionRunner(store=repo, wave_executor=_always_claim, is_estop_fn=lambda: False, evaluator=reject_eval)
    res_rej = await r_rej.run_mission(m_rej.mission_id)
    assert res_rej.status == MissionStatus.AWAITING_OPERATOR_DECISION and res_rej.current_wave == 3

    # Circuit breaker 2: transient 504/network errors retry & rollback, failing only at 3rd consecutive wave
    net_calls = 0
    rb_net: list[str] = []

    async def _flaky_then_fail(_m: MissionRecord, _p: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        nonlocal net_calls
        net_calls += 1
        return WaveExecutionOutcome(
            summary=f"HTTP 504 upstream gateway timeout call #{net_calls}",
            transient_network_error=True,
            failed=True,
        )

    m_net = await repo.create_mission(
        MissionRecord(
            mission_id="m_net_3x",
            goal="Flaky network test",
            goal_hash="h_net",
            archetype=MissionArchetype.CODING_ENGINEERING,
            status=MissionStatus.QUEUED,
            origin_channel="cli",
            origin_chat_id="c1",
            budget=MissionBudgetPolicy(max_waves=10, max_no_improvement_waves=10),
        )
    )
    r_net = MissionRunner(
        store=repo,
        wave_executor=_flaky_then_fail,
        is_estop_fn=lambda: False,
        max_transient_retries=1,
        max_consecutive_wave_failures=3,
        base_retry_delay_seconds=0.0,
        snapshot_capture_fn=lambda m: asyncio.sleep(0, result=f"s_{m.current_wave + 1}"),
        snapshot_rollback_fn=lambda _m, sid: asyncio.sleep(0, result=rb_net.append(sid)),
    )
    res_net = await r_net.run_mission(m_net.mission_id)
    assert res_net.status == MissionStatus.FAILED
    assert res_net.current_wave == 3 and net_calls == 6  # (1 + 1 retry) * 3 waves
    assert len(rb_net) == 3


@pytest.mark.asyncio
async def test_llm_wave_executor_phase3_coding_tail_and_transient_errors(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Follow workspace coding rules strictly.", encoding="utf-8")
    ex = LlmMissionWaveExecutor(settings={}, client_resolver=lambda _r, _s: SimpleNamespace(model="gpt-5"))
    assert ex._max_turns_per_wave == 25
    assert LlmMissionWaveExecutor(max_turns_per_wave=99)._max_turns_per_wave == 60

    m_code = MissionRecord(
        mission_id="m_exec_code",
        goal="Code feature",
        goal_hash="h_ec",
        archetype=MissionArchetype.CODING_ENGINEERING,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="c1",
        criteria=MissionAcceptanceCriteria(
            contract_items=({"id": "C1", "description": "Pass pytest"},),
            workspace_root=str(tmp_path),
        ),
    )

    with (
        patch("monika.application.agent.missions.llm_wave_executor.ToolExecutor"),
        patch("monika.application.agent.missions.llm_wave_executor.UnifiedAgentLoop") as mock_loop_cls,
    ):
        mock_loop_cls.return_value.run_agent = AsyncMock(
            return_value={
                "success": True,
                "final_text": json.dumps(
                    {
                        "summary": "Implemented module",
                        "completed": True,
                        "deliverable_paths": [str(tmp_path / "a.py")],
                        "completed_checks": {"C1": "pytest ok"},
                        "verified_sources_count": 2,
                    }
                ),
            }
        )
        out = await ex(m_code, "context", asyncio.Queue())
        loop_kw = mock_loop_cls.call_args.kwargs
        assert loop_kw["domain_profile"] == "coding"
        assert loop_kw["task_role"] == "coding_agent"
        assert loop_kw["guard_context"]["session_id"] == "m_exec_code"
        assert loop_kw["guard_context"]["autonomy_mode"] == "autonomous_workspace"
        assert loop_kw["guard_context"]["allow_broker_write"] is False
        sys_p = mock_loop_cls.return_value.run_agent.call_args.kwargs["system_prompt"]
        assert "Follow workspace coding rules strictly." in sys_p
        assert out.completed_checks == {"C1": "pytest ok"} and out.verified_sources_count == 2

    # Transient non-429 network errors + tail 500 chars error preservation
    long_err = ("prefix noise " * 60) + "TAIL_TIMEOUT_504_GATEWAY"
    with (
        patch("monika.application.agent.missions.llm_wave_executor.ToolExecutor"),
        patch("monika.application.agent.missions.llm_wave_executor.UnifiedAgentLoop") as mock_loop_cls,
    ):
        mock_loop_cls.return_value.run_agent = AsyncMock(side_effect=TimeoutError(long_err))
        out_to = await ex(m_code, "context", asyncio.Queue())
        assert out_to.transient_network_error is True and out_to.failed is True
        assert "TAIL_TIMEOUT_504_GATEWAY" in out_to.summary

        mock_loop_cls.return_value.run_agent = AsyncMock(
            return_value={"success": False, "error": "502 Bad Gateway " + long_err}
        )
        out_502 = await ex(m_code, "context", asyncio.Queue())
        assert out_502.transient_network_error is True and out_502.failed is True
        assert "TAIL_TIMEOUT_504_GATEWAY" in out_502.summary

    # AutonomousMissionService wires default MissionEvaluator without breaking container lifecycle
    svc = AutonomousMissionService(store=SQLiteMissionStoreRepo(db_path=tmp_path / "svc.db"))
    assert svc._runner._evaluator is not None


@pytest.mark.asyncio
async def test_phase3_remaining_edge_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.core.container import get_container
    from monika.domain.ports.mission_store_port import ExperimentTrialRecord

    # 1. mission_store_port L223->225 (id-only contract item without description)
    c_id_only = MissionAcceptanceCriteria.from_dict({"contract_items": [{"id": "C_ID_ONLY"}]})
    assert c_id_only.contract_items == ({"id": "C_ID_ONLY"},)

    # 2. mission_store_repo L115-116 (corrupt JSON in evaluation_json falls back safely to {})
    db_p = tmp_path / "corrupt_eval.db"
    repo = SQLiteMissionStoreRepo(db_path=db_p)
    await repo.create_mission(
        MissionRecord(
            mission_id="m_corrupt",
            goal="test",
            goal_hash="h_c",
            archetype=MissionArchetype.CODING_ENGINEERING,
            status=MissionStatus.QUEUED,
            origin_channel="cli",
            origin_chat_id="c1",
        )
    )
    conn = sqlite3.connect(str(db_p))
    with conn:
        conn.execute(
            "INSERT INTO mission_events (mission_id,event_kind,wave_number,status,consumed,passed_gate,payload_json,created_at) "
            "VALUES ('m_corrupt','wave',1,'FAILED',0,0,'{bad-json','t0')"
        )
        conn.execute(
            "INSERT INTO mission_events (mission_id,event_kind,wave_number,status,consumed,passed_gate,payload_json,created_at) "
            "VALUES ('m_corrupt','wave',2,'FAILED',0,0,'[]','t1')"
        )
    conn.close()
    corrupt_waves = await repo.list_waves("m_corrupt")
    assert corrupt_waves[0].evaluation_json == {}
    assert corrupt_waves[1].evaluation_json == {}

    # 3. mission_acceptance_verifier 415->410 & 430->429 (non-.py valid file; paths=[] with DELIVERABLE_FILES skip)
    md_f = tmp_path / "notes.md"
    md_f.write_text("# Valid notes\nComplete.", encoding="utf-8")
    v_md = verify_coding_or_contract_mission([md_f], MissionAcceptanceCriteria(workspace_root=str(tmp_path)))
    assert v_md.passed is True
    v_nop = verify_coding_or_contract_mission(
        [],
        MissionAcceptanceCriteria(required_deliverable_extensions=(".md",)),
        diff_summary="1 file modified",
    )
    assert "DELIVERABLE_FILES" not in v_nop.failed_gates and "DELIVERABLE_EXTENSIONS" in v_nop.failed_gates

    # 4. llm_wave_executor 348->353 & 350-351 (missing AGENTS.md + exception in build_instruction_reminder)
    empty_ws = tmp_path / "empty_ws"
    empty_ws.mkdir()
    m_ews = MissionRecord(
        mission_id="m_ews",
        goal="Code",
        goal_hash="h_ews",
        archetype=MissionArchetype.CODING_ENGINEERING,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="c1",
        criteria=MissionAcceptanceCriteria(workspace_root=str(empty_ws)),
    )
    ex_ws = LlmMissionWaveExecutor(settings={}, client_resolver=lambda _r, _s: SimpleNamespace(model="gpt-5"))
    with (
        patch("monika.application.agent.missions.llm_wave_executor.ToolExecutor"),
        patch("monika.application.agent.missions.llm_wave_executor.UnifiedAgentLoop") as mock_l,
        monkeypatch.context() as mp,
    ):
        mock_l.return_value.run_agent = AsyncMock(return_value={"success": True, "final_text": '{"completed": false}'})
        mp.setattr(
            "monika.application.skills.instruction_loader.load_workspace_instructions",
            lambda **_kw: [],
        )
        await ex_ws(m_ews, "ctx", asyncio.Queue())
        mp.setattr(
            "monika.application.skills.instruction_loader.build_instruction_reminder",
            lambda **_kw: (_ for _ in ()).throw(RuntimeError("instr err")),
        )
        await ex_ws(m_ews, "ctx", asyncio.Queue())

    # 5. mission_evaluator uncovered edges
    assert _extract_eval_json("[1, 2]") is None
    assert _extract_eval_json("prefix [1, 2] {bad") is None
    assert (
        _run_deterministic_gate(
            MissionRecord(
                mission_id="m_sd",
                goal="Strat",
                goal_hash="h_sd",
                archetype=MissionArchetype.STRATEGY_DISCOVERY,
                status=MissionStatus.RUNNING,
                origin_channel="cli",
                origin_chat_id="c1",
            ),
            deliverable_paths=[],
            completed_checks={},
            diff_summary="",
            verified_sources_count=0,
        )
        is None
    )

    # Git repo clean status + untracked-only status + OSError + CancelledError in capture_workspace_diff_summary
    git_clean = tmp_path / "git_clean"
    git_clean.mkdir()
    subprocess.run(["git", "-C", str(git_clean), "init"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(git_clean), "config", "user.email", "t@t.local"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(git_clean), "config", "user.name", "Test"], capture_output=True, check=True)
    assert await capture_workspace_diff_summary(str(git_clean)) == ""
    (git_clean / "new.txt").write_text("hi", encoding="utf-8")
    assert "STATUS:" in await capture_workspace_diff_summary(str(git_clean))
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.application.agent.missions.mission_evaluator._git_diff_summary_sync",
            lambda _r: (_ for _ in ()).throw(OSError("git gone")),
        )
        assert await capture_workspace_diff_summary(str(git_clean)) == ""
        mp.setattr(
            "monika.application.agent.missions.mission_evaluator._git_diff_summary_sync",
            lambda _r: (_ for _ in ()).throw(asyncio.CancelledError()),
        )
        with pytest.raises(asyncio.CancelledError):
            await capture_workspace_diff_summary(str(git_clean))

    # MissionEvaluator._load_settings / _resolve_client / should_enforce(False) / CancelledError / bad score / empty remediation
    ev_def = MissionEvaluator(task_role="plan_architect")
    c = get_container()
    c.register("settings", {"harness": {"x": 1}})
    try:
        assert ev_def._load_settings() == {"harness": {"x": 1}}
        c.register("settings", "non-mapping")
        with monkeypatch.context() as mp_s:
            mp_s.setattr("monika.application.agent.missions.mission_evaluator.load_all_config", lambda: {})
            assert ev_def._load_settings() == {}
    finally:
        c.clear()
    with monkeypatch.context() as mp:
        mp.setattr("monika.application.agent.missions.mission_evaluator.load_all_config", lambda: {"k": "v"})
        assert ev_def._load_settings() == {"k": "v"}
        mp.setattr(
            "monika.application.agent.missions.mission_evaluator.load_all_config",
            lambda: (_ for _ in ()).throw(RuntimeError("cfg err")),
        )
        assert ev_def._load_settings() == {}
        mp.setattr(
            "monika.application.agent.missions.mission_evaluator.resolve_task_client_or_fallback",
            lambda role, settings=None: SimpleNamespace(role=role) if role == "plan_architect" else None,
        )
        assert ev_def._resolve_client({}).role == "plan_architect"
        mp.setattr(
            "monika.application.agent.missions.mission_evaluator.resolve_task_client_or_fallback",
            lambda role, settings=None: SimpleNamespace(role=role) if role == "chat_deep" else None,
        )
        assert ev_def._resolve_client({}).role == "chat_deep"
        ev_chat = MissionEvaluator(task_role="chat_deep")
        mp.setattr(
            "monika.application.agent.missions.mission_evaluator.resolve_task_client_or_fallback",
            lambda role, settings=None: None,
        )
        mp.setattr(
            "monika.application.agent.missions.mission_evaluator.create_llm_client",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("no cli")),
        )
        assert ev_chat._resolve_client({}) is None

    m_no_ev = MissionRecord(
        mission_id="m_noev",
        goal="G",
        goal_hash="h_ne",
        archetype=MissionArchetype.CODING_ENGINEERING,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="c1",
        criteria=MissionAcceptanceCriteria(require_independent_evaluator=False),
    )
    assert ev_def.should_enforce(m_no_ev, []) is False

    ev_cli = MissionEvaluator(settings={}, client_resolver=lambda _r, _s: SimpleNamespace())
    m_ev_loop = MissionRecord(
        mission_id="m_evl",
        goal="Check",
        goal_hash="h_evl",
        archetype=MissionArchetype.CODING_ENGINEERING,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="c1",
        criteria=MissionAcceptanceCriteria(workspace_root=str(tmp_path)),
    )
    with (
        patch("monika.application.agent.missions.mission_evaluator.ToolExecutor"),
        patch("monika.application.agent.missions.mission_evaluator.UnifiedAgentLoop") as mock_loop,
    ):
        mock_loop.return_value.run_agent = AsyncMock(side_effect=asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await ev_cli.evaluate_mission(m_ev_loop, generator_summary="ok", deliverable_paths=[str(md_f)])

        mock_loop.return_value.run_agent = AsyncMock(
            return_value={
                "success": True,
                "final_text": json.dumps({"passed": False, "score": "bad-num", "failed_items": ["X"]}),
            }
        )
        ver_badscore = await ev_cli.evaluate_mission(m_ev_loop, generator_summary="ok", deliverable_paths=[str(md_f)])
        assert ver_badscore.score == 0.0 and "Rejected by Independent Evaluator: X" in ver_badscore.remediation_brief

    # 6. mission_runner 164-171, 228-232, 372-373, 414-415, 453-454, 545-546
    # Trading hydration with pareto & recent_trials + trading budget exhaustion + snapshot hook exceptions
    tr_pareto = [
        ExperimentTrialRecord(
            mission_id="m_tr_e",
            wave_number=1,
            param_hash="abcd1234",
            stage="sealed_holdout",
            strategy_ids=["s1"],
            symbols=["XAUUSD"],
            timeframe="H1",
            score=2.2,
            is_pf=2.3,
            oos_pf=2.1,
        )
    ]
    m_tr_ctx = MissionRecord(
        mission_id="m_tr_e",
        goal="Trade",
        goal_hash="h_tr",
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=MissionStatus.RUNNING,
        origin_channel="cli",
        origin_chat_id="c1",
    )
    hyd_tr = build_hydrated_wave_context(m_tr_ctx, tr_pareto, tr_pareto, [])
    assert "Pareto Frontier (Top Kandidat):" in hyd_tr and "RECENT TRIALS:" in hyd_tr

    # snapshot_capture / diff / rollback exceptions non-fatal + trading budget exhausted path
    m_snap_err = await repo.create_mission(
        MissionRecord(
            mission_id="m_snap_err",
            goal="Snap fail test",
            goal_hash="h_se",
            archetype=MissionArchetype.CODING_ENGINEERING,
            status=MissionStatus.QUEUED,
            origin_channel="cli",
            origin_chat_id="c1",
            criteria=MissionAcceptanceCriteria(workspace_root=str(tmp_path)),
        )
    )
    snap_calls = 0

    async def _se_exec(_m: MissionRecord, _p: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        nonlocal snap_calls
        snap_calls += 1
        if snap_calls == 1:
            return WaveExecutionOutcome(summary="bad", failed=True, snapshot_id="s_bad")
        return WaveExecutionOutcome(summary="done", completed=True, deliverable_paths=[str(md_f)], snapshot_id="s_ok")

    async def _boom_cap(_m: MissionRecord) -> str | None:
        raise RuntimeError("cap err")

    async def _boom_diff(_m: MissionRecord, _sid: str) -> str:
        raise RuntimeError("diff err")

    async def _boom_rb(_m: MissionRecord, _sid: str) -> None:
        raise RuntimeError("rb err")

    pass_eval = MissionEvaluator(settings={}, client_resolver=lambda _r, _s: None)
    monkeypatch.setattr(
        pass_eval,
        "evaluate_mission",
        AsyncMock(return_value=MissionEvaluationVerdict(passed=True, score=1.0)),
    )
    r_err1 = MissionRunner(
        store=repo,
        wave_executor=_se_exec,
        is_estop_fn=lambda: False,
        snapshot_capture_fn=_boom_cap,
        snapshot_rollback_fn=_boom_rb,
    )
    assert (await r_err1.run_mission("m_snap_err")).status == MissionStatus.FAILED

    await repo.update_mission_state("m_snap_err", status=MissionStatus.QUEUED)
    r_err2 = MissionRunner(
        store=repo,
        wave_executor=_se_exec,
        is_estop_fn=lambda: False,
        evaluator=pass_eval,
        snapshot_capture_fn=_boom_cap,
        snapshot_diff_fn=_boom_diff,
    )
    assert (await r_err2.run_mission("m_snap_err")).status == MissionStatus.COMPLETED

    # Trading budget exhausted pauses with Pareto summary (414-415)
    m_tr_bud = await repo.create_mission(
        MissionRecord(
            mission_id="m_tr_bud",
            goal="Strat budget",
            goal_hash="h_tb",
            archetype=MissionArchetype.STRATEGY_DISCOVERY,
            status=MissionStatus.QUEUED,
            origin_channel="cli",
            origin_chat_id="c1",
            current_wave=12,
            budget=MissionBudgetPolicy(max_waves=12),
        )
    )
    r_tr_bud = MissionRunner(store=repo, wave_executor=_se_exec, is_estop_fn=lambda: False)
    fin_tb = await r_tr_bud.run_mission(m_tr_bud.mission_id)
    assert fin_tb.status == MissionStatus.AWAITING_OPERATOR_DECISION and "Pareto" in fin_tb.summary_text
