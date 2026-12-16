"""Comprehensive unit & regression tests for Fase 1: Mission Engine 2.0 & VerificationEvidenceLedger SSoT."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.agent.chat.prompt_builder import PromptBuilderComponent
from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger
from monika.application.agent.missions import mission_evaluator
from monika.application.agent.missions.llm_wave_executor import (
    LlmMissionWaveExecutor,
    _is_transient_network_error,
    audit_mission_wave_with_decision_model,
)
from monika.application.agent.missions.mission_acceptance_verifier import verify_coding_or_contract_mission_async
from monika.application.agent.missions.mission_evaluator import (
    MissionEvaluator,
    _run_deterministic_gate,
    _run_deterministic_gate_async,
    capture_workspace_diff_summary,
)
from monika.application.agent.missions.mission_initializer import (
    compute_workspace_content_digest,
    count_feature_list_status,
    format_head_tail,
    initialize_mission_artifacts,
    read_mission_progress_snapshot,
    update_mission_artifacts,
)
from monika.application.agent.missions.mission_runner import (
    MissionCapabilityPack,
    MissionRunner,
    WaveExecutionOutcome,
)
from monika.application.analysis.tools.domain.plan_mode_tools import ProposePlanInput, handle_propose_plan
from monika.domain.ports.mission_store_port import (
    MissionAcceptanceCriteria,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
)
from monika.infrastructure.database.repositories.mission_store_repo import SQLiteMissionStoreRepo


def _make_mission(
    workspace_root: str = "",
    *,
    mission_id: str = "msn_f1_001",
    archetype: MissionArchetype = MissionArchetype.CODING_ENGINEERING,
    contract_items: tuple[dict[str, str], ...] = (),
    required_checks: tuple[str, ...] = (),
    verification_commands: tuple[str, ...] = (),
    required_deliverable_extensions: tuple[str, ...] = (),
) -> MissionRecord:
    return MissionRecord(
        mission_id=mission_id,
        goal="Implement feature A safely and verify with pytest.",
        goal_hash="hash_f1",
        archetype=archetype,
        status=MissionStatus.QUEUED,
        origin_channel="cli",
        origin_chat_id="chat_1",
        criteria=MissionAcceptanceCriteria(
            contract_items=contract_items,
            workspace_root=workspace_root,
            required_checks=required_checks,
            verification_commands=verification_commands,
            required_deliverable_extensions=required_deliverable_extensions,
        ),
        budget=MissionBudgetPolicy(max_waves=4, max_no_improvement_waves=2),
    )


def test_verification_evidence_ledger_canonical_tools_and_export() -> None:
    ledger = VerificationEvidenceLedger()

    # Chat advisory grounding path (success & failed)
    ledger.record_tool_execution(
        "get_verified_market_snapshot",
        {"symbol": "eurusd"},
        {"status": "success", "symbol": "eurusd", "current_price": 1.085},
    )
    ledger.record_tool_execution("get_verified_market_snapshot", {"symbol": "xauusd"}, {"status": "failed"})

    # Deferred tool unwrapping + write/patch/terminal/browser categories + failure exit codes
    ledger.record_tool_execution("write_file", {"filepath": "src/a.py"}, {"success": True})
    ledger.record_tool_execution(
        "invoke_deferred_tool",
        {"tool_name": "terminal", "arguments": {"command": "pytest -q"}},
        {"status": "success", "exit_code": 0, "stdout": "5 passed"},
    )
    ledger.record_tool_execution(
        "terminal",
        {"command": "pytest failing.py"},
        {"status": "success", "exit_code": 1, "stdout": "1 failed"},
    )
    ledger.record_tool_execution(
        "browser_session_snapshot",
        {"url": "http://localhost:8000"},
        {"success": True},
    )
    ledger.record_tool_execution(
        "read_file",
        {"filepath": "src/a.py"},
        {"success": True},
    )
    ledger.record_tool_execution(
        "verify_provenance_citations",
        {"target": "claim_1"},
        {"success": True},
    )

    exported = ledger.export_general_records()
    categories = {rec["category"]: rec for rec in exported}
    assert categories["chat_advisory_grounding"]["status"] == "passed"
    assert categories["file_mutation"]["status"] == "passed"
    assert categories["browser_observation"]["status"] == "passed"
    assert categories["execution"]["status"] == "passed"
    assert categories["financial_risk"]["status"] == "passed"

    test_runs = [rec for rec in exported if rec["category"] == "test_execution"]
    assert len(test_runs) == 2
    assert test_runs[0]["status"] == "passed"
    assert test_runs[0]["command"] == "pytest -q"
    assert len(test_runs[0]["output_digest"]) == 16
    assert len(test_runs[0]["evidence_hash"]) >= 16
    assert test_runs[1]["status"] == "failed"


def test_mission_store_port_validation_and_verification_commands() -> None:
    crit = MissionAcceptanceCriteria(
        contract_items=({"id": "C1", "description": "Build"},),
        verification_commands=("pytest -q", "ruff check ."),
    )
    rt = MissionAcceptanceCriteria.from_dict(crit.to_dict())
    assert rt.verification_commands == ("pytest -q", "ruff check .")

    pol = MissionBudgetPolicy.from_dict({"max_waves": "not-an-int", "max_paid_cost_usd": "not-a-float"})
    assert pol.max_waves == 12 and pol.max_paid_cost_usd == 5.0

    with pytest.raises(ValueError, match="max_waves"):
        MissionBudgetPolicy(max_waves=0)
    with pytest.raises(ValueError, match="max_wall_clock_hours"):
        MissionBudgetPolicy(max_wall_clock_hours=0.01)
    with pytest.raises(ValueError, match="max_paid_cost_usd"):
        MissionBudgetPolicy(max_paid_cost_usd=-1.0)
    with pytest.raises(ValueError, match="max_no_improvement_waves"):
        MissionBudgetPolicy(max_no_improvement_waves=0)
    with pytest.raises(ValueError, match="max_holdout_audits"):
        MissionBudgetPolicy(max_holdout_audits=0)
    with pytest.raises(ValueError, match="wave_timeout_seconds"):
        MissionBudgetPolicy(wave_timeout_seconds=1.0)


def test_mission_initializer_head_tail_feature_list_and_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert format_head_tail("abc", max_chars=0) == ""
    assert format_head_tail("abcdef", max_chars=4) == "abcd"
    long_txt = ("HEAD_" * 20) + ("MID_" * 100) + ("_TAIL" * 20)
    bounded = format_head_tail(long_txt, max_chars=200)
    assert "HEAD_" in bounded and "_TAIL" in bounded and "head+tail truncated" in bounded

    assert initialize_mission_artifacts(_make_mission("")) == {"initialized": False, "reason": "no_workspace"}
    assert initialize_mission_artifacts(_make_mission(str(tmp_path / "missing")))["initialized"] is False
    assert update_mission_artifacts("", "m1", wave_number=1, status="COMPLETED", summary="s") == (0, 0)
    assert count_feature_list_status("") == (0, 0)
    assert count_feature_list_status(str(tmp_path)) == (0, 0)
    assert read_mission_progress_snapshot("") == ""
    assert compute_workspace_content_digest("") == ""
    assert compute_workspace_content_digest(str(tmp_path / "missing")) == ""

    # Corrupt pre-existing feature_list.json handled gracefully
    monika_dir = tmp_path / ".monika"
    monika_dir.mkdir(parents=True)
    fl_path = monika_dir / "feature_list.json"
    fl_path.write_text("{corrupt", encoding="utf-8")
    assert count_feature_list_status(str(tmp_path)) == (0, 0)
    assert read_mission_progress_snapshot(str(tmp_path)) == ""

    mission = _make_mission(
        str(tmp_path),
        contract_items=({"id": "C1", "description": "Unit tests"}, {"id": "C2", "description": "Lint"}),
        required_checks=("ruff",),
        verification_commands=("pytest -q",),
    )
    init_res = initialize_mission_artifacts(mission)
    assert init_res["initialized"] is True and init_res["feature_count"] == 3
    assert count_feature_list_status(str(tmp_path)) == (0, 3)

    # Attempt to mark passed WITHOUT evidence fails closed; WITH evidence + command target succeeds
    assert update_mission_artifacts(
        str(tmp_path),
        mission.mission_id,
        wave_number=1,
        status="COMPLETED",
        summary="No proof",
        passed_items=["C1"],
        verified_evidence=[],
    ) == (0, 3)

    passed, total = update_mission_artifacts(
        str(tmp_path),
        mission.mission_id,
        wave_number=2,
        status="COMPLETED",
        summary="A" * 20000,
        passed_items=["C1"],
        failed_items=["CHECK:ruff"],
        verified_evidence=[
            {"status": "passed", "evidence_hash": "evhash_1234", "target": "pytest", "command": "pytest -q"}
        ],
    )
    # Both C1 (explicitly passed) and C2 (inherits cmds[0]='pytest -q' matching passed_targets) pass; CHECK:ruff failed
    assert (passed, total) == (2, 3)
    assert count_feature_list_status(str(tmp_path)) == (2, 3)

    # Re-initializing preserves empirically passed features + skips non-dict items + deduplicates required_checks
    fl_raw = json.loads(fl_path.read_text(encoding="utf-8"))
    fl_raw["features"].append("skip-me-during-reinit")
    fl_path.write_text(json.dumps(fl_raw), encoding="utf-8")
    m_dup_check = _make_mission(
        str(tmp_path),
        contract_items=({"id": "C1", "description": "Unit tests"}, {"id": "C2", "description": "Lint"}),
        required_checks=("ruff", "ruff"),
        verification_commands=("pytest -q",),
    )
    initialize_mission_artifacts(m_dup_check)
    assert count_feature_list_status(str(tmp_path)) == (2, 3)

    # Trim progress.md cleanly once combined log exceeds 16000 chars
    for w_idx in range(10, 28):
        update_mission_artifacts(
            str(tmp_path),
            mission.mission_id,
            wave_number=w_idx,
            status="COMPLETED",
            summary=f"Wave {w_idx} " + ("Z" * 1050),
        )
    progress_txt = (monika_dir / "progress.md").read_text(encoding="utf-8")
    assert len(progress_txt) <= 16000 and "head+tail truncated" in progress_txt

    # Empty features / whitespace progress.md + update_mission_artifacts without feature_list.json
    ws_empty_snap = tmp_path / "empty_snap"
    (ws_empty_snap / ".monika").mkdir(parents=True)
    update_mission_artifacts(str(ws_empty_snap), "m_no_fl", wave_number=1, status="COMPLETED", summary="ok")
    (ws_empty_snap / ".monika" / "feature_list.json").write_text(json.dumps({"features": []}), encoding="utf-8")
    (ws_empty_snap / ".monika" / "progress.md").write_text("   \n  ", encoding="utf-8")
    assert read_mission_progress_snapshot(str(ws_empty_snap)) == ""

    # Non-list feature_list edges, corrupt JSON, and fallback GOAL_1 initialization
    fl_data = json.loads(fl_path.read_text(encoding="utf-8"))
    fl_data["features"].append("non-dict-entry")
    fl_path.write_text(json.dumps(fl_data), encoding="utf-8")
    update_mission_artifacts(
        str(tmp_path),
        mission.mission_id,
        wave_number=3,
        status="COMPLETED",
        summary="Extra check",
        verified_evidence=[{"status": "passed", "evidence_hash": "ev2", "command": "pytest -q"}],
    )
    snap = read_mission_progress_snapshot(str(tmp_path), max_chars=2400)
    assert "FEATURE_LIST" in snap and "PROGRESS_LOG" in snap

    fl_path.write_text(json.dumps({"features": "bad-type"}), encoding="utf-8")
    assert count_feature_list_status(str(tmp_path)) == (0, 0)
    update_mission_artifacts(str(tmp_path), mission.mission_id, wave_number=4, status="FAILED", summary="bad")
    fl_path.write_text("{broken", encoding="utf-8")
    update_mission_artifacts(str(tmp_path), mission.mission_id, wave_number=5, status="FAILED", summary="broken")

    # Goal-only fallback initialization
    ws2 = tmp_path / "goal_only"
    ws2.mkdir()
    goal_m = _make_mission(str(ws2), mission_id="m_goal_only")
    assert initialize_mission_artifacts(goal_m)["feature_count"] == 1

    # Digest skipping .git / progress.md, handling OSError on stat, and max_files limit
    (ws2 / ".git").mkdir()
    (ws2 / ".git" / "config").write_text("git", encoding="utf-8")
    (ws2 / "a.py").write_text("x = 1\n", encoding="utf-8")
    (ws2 / "b.py").write_text("y = 2\n", encoding="utf-8")
    digest_full = compute_workspace_content_digest(str(ws2))
    digest_capped = compute_workspace_content_digest(str(ws2), max_files=1)
    assert len(digest_full) == 16 and len(digest_capped) == 16 and digest_full != digest_capped

    orig_stat = Path.stat

    def _flaky_stat(self: Path, *args, **kwargs):
        if self.name == "a.py":
            raise OSError("stat denied")
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _flaky_stat)
    assert len(compute_workspace_content_digest(str(ws2))) == 16

    # Non-fatal OSError on write/read in progress snapshot & update
    orig_write = Path.write_text
    orig_read = Path.read_text

    def _fail_write(self: Path, *args, **kwargs):
        if self.name in ("feature_list.json", "progress.md"):
            raise OSError("read-only fs")
        return orig_write(self, *args, **kwargs)

    def _fail_read(self: Path, *args, **kwargs):
        if self.name == "progress.md":
            raise OSError("locked progress")
        return orig_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", _fail_write)
    update_mission_artifacts(str(ws2), "m_goal_only", wave_number=1, status="COMPLETED", summary="err")
    monkeypatch.setattr(Path, "read_text", _fail_read)
    assert isinstance(read_mission_progress_snapshot(str(ws2)), str)


@pytest.mark.asyncio
async def test_verify_coding_or_contract_mission_async_ledger_and_commands(tmp_path: Path) -> None:
    crit_claims = MissionAcceptanceCriteria(
        contract_items=({"id": "C1", "description": "Pass pytest"},),
        workspace_root=str(tmp_path),
    )
    (tmp_path / "out.py").write_text("print('hi')\n", encoding="utf-8")

    # Empty verified_evidence rejects self-reported completed_checks
    res_no_ev = await verify_coding_or_contract_mission_async(
        [str(tmp_path / "out.py")],
        crit_claims,
        completed_checks={"C1": "claimed ok"},
        diff_summary="STATUS:\n M out.py",
        verified_evidence=(),
    )
    assert res_no_ev.passed is False and "LEDGER_EVIDENCE_MISSING" in res_no_ev.failed_gates

    # Empirical ledger record unlocks completed checks
    res_with_ev = await verify_coding_or_contract_mission_async(
        [str(tmp_path / "out.py")],
        crit_claims,
        completed_checks={"C1": "pytest ok"},
        diff_summary="STATUS:\n M out.py",
        verified_evidence=({"category": "test_execution", "status": "passed", "evidence_hash": "abc"},),
    )
    assert res_with_ev.passed is True and res_with_ev.metrics_summary["ledger_passed_records"] == 1

    # verification_commands: missing workspace fails closed; pass & fail commands checked empirically
    res_no_ws = await verify_coding_or_contract_mission_async(
        [],
        MissionAcceptanceCriteria(workspace_root="", verification_commands=("echo ok",)),
    )
    assert res_no_ws.passed is False and "VERIFY_CMD_NO_WORKSPACE" in res_no_ws.failed_gates

    import sys

    py_exe = f'"{sys.executable}"'
    res_cmds_ok = await verify_coding_or_contract_mission_async(
        [],
        MissionAcceptanceCriteria(
            workspace_root=str(tmp_path),
            verification_commands=("", f'{py_exe} -c "print(123)"'),
        ),
        diff_summary="STATUS:\n A ok.py",
    )
    assert res_cmds_ok.passed is True and res_cmds_ok.metrics_summary["verification_commands_passed"] == 1

    res_cmds_fail = await verify_coding_or_contract_mission_async(
        [],
        MissionAcceptanceCriteria(
            workspace_root=str(tmp_path),
            verification_commands=(f'{py_exe} -c "import sys; sys.exit(3)"',),
        ),
        diff_summary="STATUS:\n A fail.py",
    )
    assert res_cmds_fail.passed is False and "VERIFY_CMD_FAILED:1" in res_cmds_fail.failed_gates


@pytest.mark.asyncio
async def test_propose_plan_persists_markdown_and_prompt_builder_includes_agents_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = ProposePlanInput(title="Fase 1 Plan", steps=["Step 1", "Step 2"], risks=["Timeout risk"])
    res_obj = await handle_propose_plan(params, context=SimpleNamespace(workspace_cwd=str(tmp_path)))
    assert res_obj["success"] is True and res_obj["plan_path"] is not None
    p_file = Path(res_obj["plan_path"])
    assert p_file.is_file() and "## Risks & Mitigations" in p_file.read_text(encoding="utf-8")

    # Fallback without workspace_cwd writes under get_data_dir()/plans
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path / "app_data")
    res_fb = await handle_propose_plan(params, context={})
    assert res_fb["plan_path"] is not None and "app_data" in res_fb["plan_path"]

    # Non-fatal OSError returns plan_path=None
    monkeypatch.setattr(Path, "write_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")))
    res_err = await handle_propose_plan(params, context={"workspace_cwd": str(tmp_path)})
    assert res_err["success"] is True and res_err["plan_path"] is None

    # P26B: prompt_builder allows AGENTS.md for general & research domains in addition to coding/devops, not cua
    captured_flags: list[tuple[str, bool]] = []
    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt

    def _spy_compile(**kwargs):
        captured_flags.append((kwargs["domain_profile"], bool(kwargs.get("include_workspace_instructions"))))
        return compile_four_block_prompt(**kwargs)

    fake_builder = SimpleNamespace(settings={}, _safe_client_model_provider=lambda _c: ("gpt-5", "openai"))
    with patch(
        "monika.application.analysis.prompt.prompt_compiler.compile_four_block_prompt", side_effect=_spy_compile
    ):
        for dom in ("general", "research", "cua"):
            await PromptBuilderComponent._build_system_prompt(fake_builder, None, domain_profile=dom)
    assert dict(captured_flags) == {"general": True, "research": True, "cua": False}
    follow_ctx = SimpleNamespace(_last_turn_context={"": {"domain_profile": "coding"}})
    assert PromptBuilderComponent._resolve_domain_intent(follow_ctx, "tampilkan detailnya") == ("coding", "chat_fast")
    assert PromptBuilderComponent._resolve_domain_intent(
        SimpleNamespace(_last_turn_context={"": {}}), "tampilkan detailnya"
    ) == ("general", "chat_fast")
    assert PromptBuilderComponent._sanitize_volatile_excerpt("safe excerpt") == "safe excerpt"


@pytest.mark.asyncio
async def test_audit_mission_wave_with_decision_model_and_executor_timeout_branches(tmp_path: Path) -> None:
    mission = _make_mission(str(tmp_path))
    outcome = WaveExecutionOutcome(summary="Tried RSI threshold tweak", best_score=1.1, trials_added=2)

    assert (
        await audit_mission_wave_with_decision_model(
            mission, outcome, settings={"harness": {"mission_wave_auditor_enabled": False}}
        )
        is None
    )

    with patch("monika.application.agent.missions.llm_wave_executor.resolve_native_decision_client", return_value=None):
        assert await audit_mission_wave_with_decision_model(mission, outcome, settings={}) is None

    class _DecClient:
        def __init__(self, payload: object, raise_exc: BaseException | None = None) -> None:
            self._payload = payload
            self._raise_exc = raise_exc

        async def classify_json(self, **_kwargs):
            if self._raise_exc is not None:
                raise self._raise_exc
            return self._payload

    with patch(
        "monika.application.agent.missions.llm_wave_executor.resolve_native_decision_client",
        return_value=_DecClient({}, raise_exc=RuntimeError("boom")),
    ):
        assert await audit_mission_wave_with_decision_model(mission, outcome, settings={}) is None

    with pytest.raises(asyncio.CancelledError):
        with patch(
            "monika.application.agent.missions.llm_wave_executor.resolve_native_decision_client",
            return_value=_DecClient({}, raise_exc=asyncio.CancelledError()),
        ):
            await audit_mission_wave_with_decision_model(mission, outcome, settings={})

    with patch(
        "monika.application.agent.missions.llm_wave_executor.resolve_native_decision_client",
        return_value=_DecClient("non-mapping"),
    ):
        assert await audit_mission_wave_with_decision_model(mission, outcome, settings={}) is None

    # Empty timeout vs Pivot + halt_or_reject branches in wave executor
    halt_client = _DecClient({"has_stall_overfit_or_fragility": True, "wave_verdict": "halt_or_reject"})
    with (
        patch("monika.application.agent.missions.llm_wave_executor.ToolExecutor"),
        patch("monika.application.agent.missions.llm_wave_executor.UnifiedAgentLoop") as mock_loop_cls,
        patch(
            "monika.application.agent.missions.llm_wave_executor.resolve_native_decision_client",
            return_value=halt_client,
        ),
    ):
        mock_ledger = VerificationEvidenceLedger()
        mock_ledger.record_tool_execution("terminal", {"command": "pytest"}, {"status": "success", "exit_code": 0})
        mock_loop_cls.return_value.verification_ledger = mock_ledger
        mock_loop_cls.return_value.run_agent = AsyncMock(
            return_value={"success": True, "final_text": '{"summary": "Overfit", "completed": true}'}
        )
        ex = LlmMissionWaveExecutor(settings={}, client_resolver=lambda _r, _s: SimpleNamespace(model="gpt-5"))
        res_halt = await ex(mission, "ctx", asyncio.Queue())
        assert res_halt.completed is False and res_halt.failed is True
        assert "MISSION WAVE AUDITOR" in res_halt.summary and len(res_halt.verified_evidence or ()) == 1

        # continue_promising returns raw_outcome unmodified
        with patch(
            "monika.application.agent.missions.llm_wave_executor.resolve_native_decision_client",
            return_value=_DecClient({"has_stall_overfit_or_fragility": False, "wave_verdict": "continue_promising"}),
        ):
            mock_loop_cls.return_value.run_agent = AsyncMock(
                return_value={"success": True, "final_text": '{"summary": "Clean win", "completed": true}'}
            )
            res_ok = await ex(mission, "ctx", asyncio.Queue())
            assert res_ok.completed is True and res_ok.failed is False

        # Empty-message TimeoutError hits non-destructive timeout summary branch + exports partial ledger
        mock_loop_cls.return_value.run_agent = AsyncMock(side_effect=TimeoutError())
        res_to_empty = await ex(mission, "ctx", asyncio.Queue())
        assert res_to_empty.timed_out is True and res_to_empty.transient_network_error is True
        assert "mencapai batas waktu" in res_to_empty.summary

    # Verdict normalization & missing prob inference
    norm_client = _DecClient({"has_stall_overfit_or_fragility": 0.72, "wave_verdict": "unknown_value"})
    with patch(
        "monika.application.agent.missions.llm_wave_executor.resolve_native_decision_client", return_value=norm_client
    ):
        norm = await audit_mission_wave_with_decision_model(mission, outcome, settings={})
        assert norm is not None and norm["wave_verdict"] == "pivot_hypothesis"

    no_prob_client = _DecClient({"wave_verdict": "continue_promising"})
    with patch(
        "monika.application.agent.missions.llm_wave_executor.resolve_native_decision_client",
        return_value=no_prob_client,
    ):
        no_prob = await audit_mission_wave_with_decision_model(mission, outcome, settings={})
        assert no_prob is not None and no_prob["risk_prob"] == 0.15


@pytest.mark.asyncio
async def test_evaluator_async_gate_git_hunk_diff_and_runner_timeout_checkpoint(tmp_path: Path) -> None:
    # Real git repo diff -U3 patch capture
    repo = tmp_path / "git_ws"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True, capture_output=True)
    tracked = repo / "app.py"
    tracked.write_text("def val():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    tracked.write_text("def val():\n    return 42\n", encoding="utf-8")

    diff_txt = await capture_workspace_diff_summary(str(repo))
    assert "DIFF:" in diff_txt and "PATCH:" in diff_txt and "+    return 42" in diff_txt

    # _run_deterministic_gate sync + async parity (deliverable & none)
    deliv_file = tmp_path / "report.md"
    deliv_file.write_text("# Report\nContent", encoding="utf-8")
    m_res = _make_mission(
        "", archetype=MissionArchetype.DEEP_RESEARCH_DELIVERABLE, required_deliverable_extensions=(".md",)
    )
    assert (
        _run_deterministic_gate(
            m_res, deliverable_paths=[str(deliv_file)], completed_checks={}, diff_summary="", verified_sources_count=0
        ).passed
        is True
    )
    assert (
        await _run_deterministic_gate_async(
            m_res, deliverable_paths=[str(deliv_file)], completed_checks={}, diff_summary="", verified_sources_count=0
        )
    ).passed is True
    m_code_gate = _make_mission(str(repo), contract_items=({"id": "C1", "description": "Diff present"},))
    assert (
        _run_deterministic_gate(
            m_code_gate,
            deliverable_paths=[str(tracked)],
            completed_checks={"C1": "ok"},
            diff_summary=diff_txt,
            verified_sources_count=0,
        ).passed
        is True
    )

    m_empty = MissionRecord(
        mission_id="m_none",
        goal="Empty research",
        goal_hash="hn",
        archetype=MissionArchetype.DEEP_RESEARCH_DELIVERABLE,
        status=MissionStatus.QUEUED,
        origin_channel="cli",
        origin_chat_id="c",
    )
    assert (
        await _run_deterministic_gate_async(
            m_empty, deliverable_paths=[], completed_checks={}, diff_summary="", verified_sources_count=0
        )
        is None
    )

    # Default max_turns == 12 + lazy ToolExecutor/UnifiedAgentLoop import path when globals are None
    ev = MissionEvaluator(settings={}, client_resolver=lambda _r, _s: SimpleNamespace(model="gpt-5"))
    assert ev._max_turns == 12
    assert mission_evaluator._resolve_deterministic_gate_kind(m_empty, []) == "none"

    with (
        patch.object(mission_evaluator, "UnifiedAgentLoop", None),
        patch.object(mission_evaluator, "ToolExecutor", None),
        patch("monika.application.agent.harness.unified_agent_loop.UnifiedAgentLoop") as mock_ual,
        patch("monika.application.analysis.tools.executor.ToolExecutor"),
    ):
        mock_ual.return_value.run_agent = AsyncMock(
            return_value={
                "success": True,
                "final_text": '{"passed": true, "score": 1.0, "passed_items": ["ok"], "failed_items": [], "evidence": ["checked"], "remediation_brief": ""}',
            }
        )
        verdict = await ev.evaluate_mission(m_empty, generator_summary="Done")
        assert verdict.passed is True

    # MissionRunner: capability packs + Wave-0 init + non-destructive timeout preserving workspace + bad sig evaluator + failing hook
    ws_run = tmp_path / "runner_ws"
    ws_run.mkdir()
    store = SQLiteMissionStoreRepo(db_path=tmp_path / "runner.db")
    m_run = _make_mission(
        str(ws_run), mission_id="m_runner_f1", contract_items=({"id": "C1", "description": "Create mod.py"},)
    )
    await store.create_mission(m_run)

    rollback_calls: list[str] = []
    hook_errors: list[str] = []
    wave_counter = 0

    async def _executor(mission: MissionRecord, ctx: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        nonlocal wave_counter
        wave_counter += 1
        assert "FEATURE_LIST" in ctx or wave_counter == 1
        if wave_counter == 1:
            (ws_run / "mod.py").write_text("VALUE = 7\n", encoding="utf-8")
            return WaveExecutionOutcome(
                summary="Timed out after writing mod.py",
                transient_network_error=True,
                timed_out=True,
                failed=True,
                verified_evidence=({"category": "file_mutation", "status": "passed", "evidence_hash": "h_w1"},),
            )
        return WaveExecutionOutcome(
            summary="Completed cleanly",
            completed=True,
            deliverable_paths=[str(ws_run / "mod.py")],
            verified_evidence=({"category": "test_execution", "status": "passed", "evidence_hash": "h_w2"},),
        )

    class _PassEval:
        def should_enforce(self, *_args, **_kwargs) -> bool:
            return True

        async def evaluate_mission(self, mission: MissionRecord, *, verified_evidence=None, **_kwargs):
            from monika.application.agent.missions.mission_evaluator import MissionEvaluationVerdict

            return MissionEvaluationVerdict(passed=True, score=1.0, passed_items=["C1"])

    async def _bad_hook(_m: MissionRecord) -> None:
        hook_errors.append("raised")
        raise RuntimeError("hook failure non-fatal")

    runner = MissionRunner(
        store=store,
        wave_executor=_executor,
        is_estop_fn=lambda: False,
        evaluator=_PassEval(),
        snapshot_capture_fn=lambda _m: asyncio.sleep(0, result="snap_1"),
        snapshot_rollback_fn=lambda _m, sid: rollback_calls.append(sid) or asyncio.sleep(0),
        on_completed_fn=_bad_hook,
        base_retry_delay_seconds=0.0,
    )
    with patch("monika.application.agent.missions.mission_runner.inspect.signature", side_effect=TypeError("bad sig")):
        final = await runner.run_mission(m_run.mission_id)
    await asyncio.sleep(0.02)

    m_run_sig = _make_mission(
        str(ws_run), mission_id="m_runner_f1_sig", contract_items=({"id": "C1", "description": "Verify sig pass"},)
    )
    await store.create_mission(m_run_sig)
    wave_counter = 1  # Skip wave 1 timeout and complete immediately with verified_evidence param inspection
    final_sig = await runner.run_mission(m_run_sig.mission_id)
    await asyncio.sleep(0.02)
    assert final_sig.status == MissionStatus.COMPLETED

    assert final.status == MissionStatus.COMPLETED
    assert rollback_calls == []  # Non-destructive timeout skips rollback!
    assert (ws_run / "mod.py").is_file()
    assert hook_errors == ["raised", "raised"]
    assert _is_transient_network_error(ConnectionResetError("drop")) is True
    assert "invoke_deferred_tool" in MissionCapabilityPack.tools_for(MissionArchetype.STRATEGY_DISCOVERY)
    assert "propose_plan" in MissionCapabilityPack.tools_for(MissionArchetype.CODING_ENGINEERING)

    # Wave executor raising unexpected Exception with no snapshot exercises rollback-none & exception handler
    m_boom = _make_mission("", mission_id="m_boom")
    await store.create_mission(m_boom)

    async def _boom_exec(*_args, **_kwargs) -> WaveExecutionOutcome:
        raise RuntimeError("unhandled wave exception")

    boom_runner = MissionRunner(
        store=store,
        wave_executor=_boom_exec,
        is_estop_fn=lambda: False,
        base_retry_delay_seconds=0.0,
    )
    boom_res = await boom_runner.run_mission(m_boom.mission_id)
    assert boom_res.status == MissionStatus.FAILED and "wave boom" not in (boom_res.last_error or "")
    assert "unhandled wave exception" in (boom_res.last_error or "")
