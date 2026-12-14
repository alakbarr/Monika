"""Tests for Phase 5: 36-probe harness audit, MAST-14 telemetry, and autonomous benchmark tasks."""

from __future__ import annotations

import json
from typing import Any

import pytest

from monika.application.analysis.tools import terminal_process_engine as tpe_mod
from monika.application.benchmark.task_specs import TASKS, general_autonomous_cases
from monika.application.evals import audit_wiring_checks, harness_audit
from monika.application.evals.audit_models import AuditReport, AuditResult
from monika.application.evals.mast_telemetry import (
    MAST_TAXONOMY_SPECS,
    MastCategory,
    MastFailureMode,
    MastTelemetryCollector,
    classify_harness_signal,
    clear_mast_telemetry_collector,
    get_mast_telemetry_collector,
)


@pytest.mark.asyncio
async def test_phase5_36_probe_audit_and_wiring_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_mast_telemetry_collector()
    try:
        collector = get_mast_telemetry_collector()
        assert get_mast_telemetry_collector() is collector
        collector.record(MastFailureMode.FM_1_3, source="test_harness", detail="stall prevented", prevented=True)

        assert len(harness_audit.CHECKS) == 18
        assert len(harness_audit.WIRING_CHECKS) == 18

        wiring_report = await harness_audit.run_wiring_audit()
        assert len(wiring_report.checks) == 18
        assert wiring_report.failed == 0, [c for c in wiring_report.checks if not c.passed]

        full_report = await harness_audit.run_full_harness_audit()
        assert len(full_report.checks) == 36
        serialized = json.loads(harness_audit.report_to_json(full_report))
        assert serialized["summary"]["total"] == 36
        assert "mast_telemetry" in serialized
        assert serialized["mast_telemetry"]["taxonomy_modes_defined"] == 14
        assert serialized["mast_telemetry"]["total_events"] >= 1

        # Exercise Docker-available branch of _check_wiring_process_tree_confinement cleanly
        class _FakeDockerAvailableEngine:
            def execute(self, _cmd: str, require_docker: bool = False) -> dict[str, Any]:
                assert require_docker is True
                return {"success": True, "exit_code": 0, "output": "blocked_docker_probe\n"}

        monkeypatch.setattr(tpe_mod, "TerminalProcessEngine", _FakeDockerAvailableEngine)
        res_docker = await audit_wiring_checks._check_wiring_process_tree_confinement()
        assert res_docker.passed is True

        empty_report = AuditReport(
            generated_at="2026-12-15T00:00:00+00:00",
            duration_ms=1.0,
            checks=[AuditResult("c1", "t1", True, "ok")],
        )
        assert "mast_telemetry" not in empty_report.to_dict()
    finally:
        clear_mast_telemetry_collector()


def test_mast_14_taxonomy_classification_and_collector() -> None:
    assert len(MAST_TAXONOMY_SPECS) == 14
    categories = {spec.category for spec in MAST_TAXONOMY_SPECS.values()}
    assert categories == {
        MastCategory.SPECIFICATION,
        MastCategory.MISALIGNMENT,
        MastCategory.VERIFICATION,
    }

    expected_pairs = [
        ("repeat_call", MastFailureMode.FM_1_3),
        ("compaction_loss", MastFailureMode.FM_1_4),
        ("role_violation", MastFailureMode.FM_1_2),
        ("termination_missing", MastFailureMode.FM_1_5),
        ("premature_stop", MastFailureMode.FM_3_1),
        ("unverified_claim", MastFailureMode.FM_3_2),
        ("incorrect_verification", MastFailureMode.FM_3_3),
        ("task_derailment", MastFailureMode.FM_2_3),
        ("missing_handoff", MastFailureMode.FM_2_4),
        ("dirty_worktree", MastFailureMode.FM_2_5),
        ("action_reasoning_mismatch", MastFailureMode.FM_2_6),
        ("ambiguous_clarification", MastFailureMode.FM_2_2),
        ("truncated_turn_reset", MastFailureMode.FM_2_1),
        ("unrecognized_failure", MastFailureMode.FM_1_1),
    ]
    for signal, expected_mode in expected_pairs:
        assert classify_harness_signal(signal) == expected_mode

    collector = MastTelemetryCollector(max_events=3)
    e1 = collector.record_signal("repeat", source="stall_guard", prevented=True)
    assert e1.to_dict()["mode"] == "FM-1.3"
    collector.record(MastFailureMode.FM_3_2, source="eval", detail="missing tests", prevented=False)
    collector.record(MastFailureMode.FM_2_5, source="worktree")
    collector.record(MastFailureMode.FM_1_4, source="compactor")

    assert len(collector.list_events(limit=0)) == 0
    assert len(collector.list_events(limit=10)) == 3  # Bounded to max_events=3

    summary = collector.summarize()
    assert summary["total_events"] == 3
    assert summary["prevented_count"] == 2
    assert summary["unmitigated_count"] == 1
    assert summary["by_mode"]["FM-3.2"] == 1

    collector.clear()
    assert collector.summarize()["total_events"] == 0


@pytest.mark.asyncio
async def test_general_autonomous_benchmark_cases_registered_and_build() -> None:
    expected_ids = (
        "autonomous_coding_repair",
        "autonomous_multi_turn_research",
        "autonomous_cli_workflow",
        "autonomous_workspace_recovery",
    )
    for task_id in expected_ids:
        assert task_id in TASKS
        spec = TASKS[task_id]
        assert spec.category == "coding"
        case = await spec.build_case(None, {"_use_fixtures": True}, None)
        assert case.context_key == task_id
        assert case.category == "coding"
        assert len(case.user_prompt) > 40

    assert len(general_autonomous_cases.__all__) == 4


def test_harness_lazy_exports_and_cycle_safe_import() -> None:
    import monika.application.agent.harness as harness_pkg
    from monika.application.agent.harness._remediation_playbook import ToolErrorClass
    from monika.application.agent.routing.capability_packs import CapabilityPackRegistry
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS

    assert ToolErrorClass is not None
    assert harness_pkg.UnifiedAgentLoop is not None
    assert harness_pkg.AgentExecutionResult is not None
    with pytest.raises(AttributeError):
        _ = harness_pkg.nonexistent_export_attr

    names = {t["name"] for t in OPERATOR_INTERACTIVE_TOOLS if isinstance(t, dict) and t.get("name")}
    assert CapabilityPackRegistry.find_ghost_tools(names) == []
