# ==============================================================================
# File: tests/unit/application/evals/test_fase5_crystallizer_sandbox_evals.py
# ==============================================================================

"""Comprehensive Fase 5 tests: trajectory skill crystallization, 8 sandboxed E2E evals, MAST-14 & Probes 1-28."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.agent.missions.mission_skill_crystallizer import (
    MissionTrajectory,
    crystallize_completed_mission,
    extract_mission_trajectory,
)
from monika.application.evals import harness_audit, sandboxed_agent_evals
from monika.application.evals.mast_telemetry import MastFailureMode, MastTelemetryCollector
from monika.application.evals.sandboxed_agent_evals import (
    evaluate_mast_regression_gate,
    run_empirical_probes_1_to_28,
    run_sandboxed_agent_evals,
    to_audit_report,
)
from monika.application.skills.skills_guard import SkillsGuard
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.domain.ports.mission_store_port import (
    MissionAcceptanceCriteria,
    MissionArchetype,
    MissionRecord,
    MissionStatus,
    MissionWaveRecord,
    compute_goal_hash,
)
from monika.interfaces.cli import harness_audit as cli_ha
from monika.interfaces.cli.commands.parser import parse_args
from monika.interfaces.cli.dispatch import dispatch_cli_command


def _sample_mission(tmp_path: Path, *, summary: str = "Fixed position sizer and verified pytest.") -> MissionRecord:
    goal = "Repair zero-stop fail-open bug and add verification coverage"
    return MissionRecord(
        mission_id="msn_f5_1",
        goal=goal,
        goal_hash=compute_goal_hash(goal, MissionArchetype.CODING_ENGINEERING),
        archetype=MissionArchetype.CODING_ENGINEERING,
        status=MissionStatus.COMPLETED,
        origin_channel="cli",
        origin_chat_id="op1",
        current_wave=2,
        best_score=0.96,
        deliverable_paths=[str(tmp_path / "sizer.py")],
        summary_text=summary,
        criteria=MissionAcceptanceCriteria(workspace_root=str(tmp_path)),
    )


def test_extract_mission_trajectory_waves_traces_and_fallback(tmp_path: Path) -> None:
    msn = _sample_mission(tmp_path)
    waves = [
        MissionWaveRecord(
            mission_id=msn.mission_id,
            wave_number=1,
            status="retry",
            summary="pytest failed first pass",
            best_score_after=0.55,
            evaluation_json={
                "tools_used": ["", "read_file", "read_file", "terminal"],
                "error_recoveries": ["", "Fixed Decimal(str(x)) construction", "Fixed Decimal(str(x)) construction"],
                "checks": {"ruff": "passed"},
            },
        ),
        MissionWaveRecord(
            mission_id=msn.mission_id,
            wave_number=2,
            status="passed",
            summary="",
            best_score_after=0.96,
            evaluation_json={"checks": ["", "pytest: 12 passed", "pytest: 12 passed"]},
        ),
        SimpleNamespace(
            mission_id=msn.mission_id,
            wave_number=3,
            status="passed",
            summary="dup dict check",
            best_score_after=0.97,
            evaluation_json={"checks": {"ruff": "passed"}},
        ),
        SimpleNamespace(
            mission_id=msn.mission_id,
            wave_number=4,
            status="passed",
            summary="non-dict eval",
            best_score_after=0.98,
            evaluation_json=None,
        ),
    ]
    traces: list[Any] = [
        "non-mapping-ignored",
        {"tool_name": "", "is_error": False},
        {"tool_name": "terminal", "is_error": True, "error": "AssertionError"},
        {"tool": "apply_file_patch", "status": "ok"},
        {"tool_name": "terminal", "is_error": True, "error": "AssertionError"},
        {"tool": "apply_file_patch", "status": "ok"},
        {"name": "terminal", "status": "blocked", "detail": "readonly"},
        {"tool_name": "read_file", "status": "failed"},
    ]
    traj = extract_mission_trajectory(msn, waves=waves, trace_events=traces)
    assert isinstance(traj, MissionTrajectory) and traj.has_entries is True
    assert "apply_file_patch" in traj.tools_used
    assert any("Recovered from terminal" in rec for rec in traj.error_recoveries)
    assert any("ruff: passed" in c for c in traj.verification_checks)
    assert any("pytest: 12 passed" in c for c in traj.verification_checks)
    assert len(traj.wave_notes) == 4

    # Summary fallback when no waves given, plus whitespace-only summary & empty mission
    traj_sum = extract_mission_trajectory(msn)
    assert any("Summary (2 waves" in n for n in traj_sum.wave_notes)
    msn_ws = _sample_mission(tmp_path, summary="   ")
    assert extract_mission_trajectory(msn_ws).has_entries is False
    msn_empty = _sample_mission(tmp_path, summary="")
    assert extract_mission_trajectory(msn_empty).has_entries is False


@pytest.mark.asyncio
async def test_crystallize_mission_create_patch_and_security_gates(tmp_path: Path) -> None:
    msn = _sample_mission(tmp_path)
    skills_dir = tmp_path / "skills"

    # Empty-trajectory mission creates clean markdown & trajectory-with-recovery renders all bullets
    empty_msn = _sample_mission(tmp_path, summary="")
    empty_path = await crystallize_completed_mission(
        empty_msn, skills_dir=tmp_path / "empty_skills", target_skill_name="empty_skill"
    )
    assert empty_path is not None and "Verified Tool & Recovery Trajectory" not in empty_path.read_text(
        encoding="utf-8"
    )

    # Auto-load waves from store and create initial crystallized skill (with error recovery too)
    fake_store = SimpleNamespace(
        list_waves=AsyncMock(
            return_value=[
                MissionWaveRecord(
                    mission_id=msn.mission_id,
                    wave_number=1,
                    status="ok",
                    summary="First verified wave",
                    best_score_after=0.80,
                    evaluation_json={
                        "tools_used": ["read_file"],
                        "error_recoveries": ["Switched to Decimal"],
                        "checks": {"ruff": "ok"},
                    },
                )
            ]
        )
    )
    created_path = await crystallize_completed_mission(msn, skills_dir=skills_dir, store=fake_store)
    assert created_path is not None and created_path.is_file()
    content_1 = created_path.read_text(encoding="utf-8")
    assert "Verified Tool & Recovery Trajectory" in content_1
    assert "read_file" in content_1

    # Second run with new recovery telemetry patches existing skill cleanly via SkillManager.edit_skill
    patched_path = await crystallize_completed_mission(
        msn,
        skills_dir=skills_dir,
        waves=[
            MissionWaveRecord(
                mission_id=msn.mission_id,
                wave_number=2,
                status="ok",
                summary="Regression fixed",
                best_score_after=0.96,
                evaluation_json={
                    "tools_used": ["apply_file_patch"],
                    "error_recoveries": ["Replaced float with Decimal(str(x))"],
                    "checks": {"pytest": "passed"},
                },
            )
        ],
    )
    assert patched_path == created_path
    content_2 = created_path.read_text(encoding="utf-8")
    assert "apply_file_patch" in content_2 and "Decimal(str(x))" in content_2

    # Re-applying identical trajectory leaves file cleanly idempotent without duplicate lines
    idempotent_path = await crystallize_completed_mission(
        msn,
        skills_dir=skills_dir,
        waves=[
            MissionWaveRecord(
                mission_id=msn.mission_id,
                wave_number=2,
                status="ok",
                summary="Regression fixed",
                best_score_after=0.96,
                evaluation_json={
                    "tools_used": ["apply_file_patch"],
                    "error_recoveries": ["Replaced float with Decimal(str(x))"],
                    "checks": {"pytest": "passed"},
                },
            )
        ],
    )
    assert idempotent_path == created_path

    # Fail-closed when patching injected content or when SkillManager.edit_skill rejects
    with patch.object(
        PromptInjectionScanner,
        "scan",
        return_value=SimpleNamespace(is_safe=False, is_threat=True, threat_score=0.95, detected_patterns=["INJECTION"]),
    ):
        assert (
            await crystallize_completed_mission(
                msn,
                skills_dir=skills_dir,
                waves=[MissionWaveRecord(mission_id=msn.mission_id, wave_number=3, status="ok", summary="New note")],
            )
            is None
        )

    from monika.application.skills.skill_manager import SkillManager

    with patch.object(SkillManager, "edit_skill", return_value=(False, "linter rejected")):
        assert (
            await crystallize_completed_mission(
                msn,
                skills_dir=skills_dir,
                waves=[
                    MissionWaveRecord(mission_id=msn.mission_id, wave_number=4, status="ok", summary="Another note")
                ],
            )
            is None
        )

    # SkillsGuard unsafe on fresh create fails closed
    fresh_dir = tmp_path / "fresh_skills"
    with patch.object(
        SkillsGuard,
        "audit_skill_directory",
        return_value=SimpleNamespace(is_safe=False, findings=["DISALLOWED_SCRIPT"]),
    ):
        assert await crystallize_completed_mission(msn, skills_dir=fresh_dir) is None

    # Patch when target skill lacks "## Verified Tool & Recovery Trajectory" header
    bare_skill = skills_dir / "custom_target.md"
    bare_skill.write_text(
        "---\nname: custom_target\ndescription: Short valid skill desc\ncategory: devops\n---\n\n# Custom Target\n\n## Workflow\n- Step 1\n",
        encoding="utf-8",
    )
    bare_res = await crystallize_completed_mission(
        msn,
        skills_dir=skills_dir,
        target_skill_name="custom_target",
        trace_events=[{"tool_name": "grep_search", "is_error": False}],
    )
    assert bare_res == bare_skill.resolve()
    assert "## Verified Tool & Recovery Trajectory" in bare_skill.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_sandboxed_agent_evals_suite_mast_gate_and_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    report = await run_sandboxed_agent_evals()
    assert len(report.scenario_results) == 8
    assert len(report.probe_results) == 28
    assert report.mast_gate_result.passed is True
    assert report.failed == 0, [r for r in report.all_checks if not r.passed]
    assert report.all_passed is True
    assert report.passed == 37

    audit_rep = to_audit_report(report)
    assert audit_rep.passed == 37 and audit_rep.failed == 0

    ha_rep = await harness_audit.run_sandboxed_evals_audit()
    assert len(ha_rep.checks) == 37 and ha_rep.all_passed is True

    # Standalone MAST regression gate failure when an unmitigated event exists
    bad_collector = MastTelemetryCollector(max_events=10)
    bad_collector.record(MastFailureMode.FM_3_1, source="test", detail="premature stop", prevented=False)
    gate_fail = evaluate_mast_regression_gate(bad_collector)
    assert gate_fail.passed is False

    # Direct Probes 1-28 check
    probes = run_empirical_probes_1_to_28()
    assert len(probes) == 28 and all(p.passed for p in probes)

    # Exception resilience inside run_sandboxed_agent_evals
    async def _boom() -> Any:
        raise RuntimeError("scenario crashed")

    monkeypatch.setattr(sandboxed_agent_evals, "SANDBOXED_SCENARIOS", (_boom,))
    crash_rep = await run_sandboxed_agent_evals()
    assert crash_rep.failed == 1 and "RuntimeError" in crash_rep.scenario_results[0].detail


@pytest.mark.asyncio
async def test_cli_include_sandboxed_parser_dispatch_and_runner(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parsed = parse_args(["harness-audit", "--include-wiring", "--include-sandboxed", "--strict"])
    assert parsed.include_wiring is True and parsed.include_sandboxed is True and parsed.strict is True

    fake_audit = SimpleNamespace(
        checks=[SimpleNamespace(check_id="B1", title="Base", passed=True, detail="ok")],
        passed=1,
        duration_ms=1.0,
        all_passed=True,
        mast_telemetry={},
    )
    fake_sbx = SimpleNamespace(
        checks=[SimpleNamespace(check_id="S1", title="Sbx", passed=True, detail="ok")],
        passed=1,
        duration_ms=2.0,
        all_passed=True,
        mast_telemetry={"total_events": 1},
    )
    monkeypatch.setattr(cli_ha, "run_harness_audit", AsyncMock(return_value=fake_audit))
    monkeypatch.setattr(cli_ha, "run_sandboxed_evals_audit", AsyncMock(return_value=fake_sbx))
    monkeypatch.setattr(cli_ha, "report_to_json", lambda r: json.dumps({"count": len(r.checks)}))
    import monika.application.bootstrap as bs_mod
    import monika.interfaces.cli.platform_compat as pc_mod

    monkeypatch.setattr(bs_mod, "ensure_risk_ports_registered", lambda: None)
    monkeypatch.setattr(pc_mod, "ensure_utf8_streams", lambda: None)
    # Also test real dataclass AuditReport merge inside cli_ha.async_main
    from monika.application.evals.audit_models import AuditReport, AuditResult

    real_base = AuditReport("2026-12-16T00:00:00Z", 1.0, [AuditResult("B1", "Base", True, "ok")])
    real_sbx = AuditReport("2026-12-16T00:00:00Z", 2.0, [AuditResult("S1", "Sbx", True, "ok")])
    monkeypatch.setattr(cli_ha, "run_harness_audit", AsyncMock(return_value=real_base))
    monkeypatch.setattr(cli_ha, "run_sandboxed_evals_audit", AsyncMock(return_value=real_sbx))

    rc = await cli_ha.async_main(["--include-sandboxed", "--json", "--strict"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["count"] == 2

    # dispatch_cli_command forwards --include-sandboxed cleanly
    seen_argv: list[str] = []

    async def _fake_async_main(argv: list[str]) -> int:
        seen_argv.extend(argv)
        return 0

    monkeypatch.setattr(cli_ha, "async_main", _fake_async_main)
    exit_code = await dispatch_cli_command(parsed, SimpleNamespace())
    assert exit_code is None and "--include-sandboxed" in seen_argv


def test_harness_audit_sync_wrappers(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.evals.audit_models import AuditReport, AuditResult

    real_base = AuditReport("2026-12-16T00:00:00Z", 1.0, [AuditResult("B1", "Base", True, "ok")])
    real_sbx = AuditReport("2026-12-16T00:00:00Z", 2.0, [AuditResult("S1", "Sbx", True, "ok")])
    monkeypatch.setattr(harness_audit, "run_harness_audit", AsyncMock(return_value=real_base))
    monkeypatch.setattr(harness_audit, "run_wiring_audit", AsyncMock(return_value=real_sbx))
    monkeypatch.setattr(harness_audit, "run_full_harness_audit", AsyncMock(return_value=real_base))
    assert harness_audit.run_harness_audit_sync() is real_base
    assert harness_audit.run_wiring_audit_sync() is real_sbx
    assert harness_audit.run_full_harness_audit_sync() is real_base
