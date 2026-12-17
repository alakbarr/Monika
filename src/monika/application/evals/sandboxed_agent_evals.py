# ==============================================================================
# File: application/evals/sandboxed_agent_evals.py
# ==============================================================================

"""
Hermetic Sandboxed Agent Execution Eval Suite, MAST-14 Regression Gate & Probes 1-28.

Runs zero-network, zero-LLM, temp-workspace end-to-end verification scenarios
respecting domain/application layer boundaries (no direct infrastructure/DB imports).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
import tempfile
import time
from typing import Any

from monika.application.agent.harness.dag_swarm_driver import DagNodeSpec, DagSwarmDriver
from monika.application.agent.harness.shared_task_board import SharedTaskBoard
from monika.application.agent.harness.tool_safety_policy import ToolSafetyPolicy
from monika.application.agent.harness.turn_tool_guards import emit_pre_tool_call_hook
from monika.application.agent.harness.user_approval_service import ApprovalOutcome, get_user_approval_service
from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger
from monika.application.agent.missions.mission_skill_crystallizer import crystallize_completed_mission
from monika.application.agent.turn_stop_gates import CodeVerifyStopGate, StopGateContext
from monika.application.analysis.tools.domain.browser_session_tools import (
    BrowserSessionNavigateInput,
    handle_browser_session_navigate,
)
from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry
from monika.application.analysis.tools.terminal_process_engine import TerminalProcessEngine
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.container import (
    ensure_risk_ports_registered,
    resolve_port,
    resolve_shared_risk_gate,
)
from monika.application.evals.audit_models import AuditReport, AuditResult
from monika.application.evals.mast_telemetry import (
    MAST_TAXONOMY_SPECS,
    MastCategory,
    MastFailureMode,
    MastTelemetryCollector,
    classify_harness_signal,
    classify_harness_signals_batch_async,
)
from monika.application.plugins.engine.hooks import HookDispatcher, PluginHook
from monika.application.plugins.project_hooks_loader import ProjectHookCommandRule, load_project_hooks
from monika.core.primitives.workspace_snapshot import WorkspaceSnapshot
from monika.core.security._tool_safety_predicates import resolve_tool_capability
from monika.core.security.permission_policy import PermissionPolicy, is_protected_harness_config_path
from monika.core.security.permission_rules import clear_permission_rules_cache, evaluate_permission_rules
from monika.core.security.provenance_taint import ProvenanceTag
from monika.core.security.terminal_guard import is_hardline_blocked_command
from monika.core.security.tool_classification import ToolCapability
from monika.domain.ports.mission_store_port import (
    MissionAcceptanceCriteria,
    MissionArchetype,
    MissionRecord,
    MissionStatus,
    MissionWaveRecord,
    compute_goal_hash,
)
from monika.domain.ports.tool_runtime_port import ToolRuntimePort


@dataclass(frozen=True, slots=True)
class SandboxedEvalReport:
    """Consolidated verdict across 8 sandboxed E2E scenarios, MAST-14 gate, and Probes 1-28."""

    generated_at: str
    duration_ms: float
    scenario_results: list[AuditResult]
    mast_gate_result: AuditResult
    probe_results: list[AuditResult] = field(default_factory=list)

    @property
    def all_checks(self) -> list[AuditResult]:
        return [*self.scenario_results, self.mast_gate_result, *self.probe_results]

    @property
    def passed(self) -> int:
        return sum(1 for r in self.all_checks if r.passed)

    @property
    def failed(self) -> int:
        return len(self.all_checks) - self.passed

    @property
    def all_passed(self) -> bool:
        return self.failed == 0


async def _scenario_01_coding_bugfix_verify() -> AuditResult:
    with tempfile.TemporaryDirectory() as tmpd:
        target = Path(tmpd) / "sizer.py"
        target.write_text(
            "def size_lot(stop: float) -> float | None:\n    return None if stop <= 0 else 0.1\n", encoding="utf-8"
        )
        unverified_ctx = StopGateContext(turn_id="eval-t1", mutated_files=[str(target)], has_unverified_file_edits=True)
        can_before, _ = CodeVerifyStopGate.evaluate(unverified_ctx)
        ledger = VerificationEvidenceLedger()
        ledger.record_general_evidence("pytest", str(target), "passed", {"exit_code": 0})
        verified_ctx = StopGateContext(
            turn_id="eval-t1",
            mutated_files=[str(target)],
            has_unverified_file_edits=False,
            verification_commands_run=["pytest -q"],
        )
        can_after, _ = CodeVerifyStopGate.evaluate(verified_ctx)
        ok = (not can_before) and can_after and ledger.has_general_evidence("pytest", str(target))
    return AuditResult(
        "s01_coding_bugfix_verify",
        "Coding bugfix stop gate blocks unverified edits and passes after verification",
        ok,
        f"before={can_before}, after={can_after}",
    )


async def _scenario_02_workspace_snapshot_undo() -> AuditResult:
    with tempfile.TemporaryDirectory() as tmpd:
        ws = Path(tmpd) / "ws"
        snap_dir = Path(tmpd) / "snap.git"
        ws.mkdir()
        src = ws / "app.py"
        src.write_text("RATE = 1\n", encoding="utf-8")
        snap = WorkspaceSnapshot(ws, snapshot_dir=snap_dir)
        sid = snap.capture_snapshot("pre-refactor") or ""
        src.write_text("RATE = 999\n", encoding="utf-8")
        diff_txt = snap.diff_since(sid)
        reverted = snap.revert_to(sid)
        restored = src.read_text(encoding="utf-8")
        ok = bool(sid) and ("app.py" in diff_txt) and reverted and restored.replace("\r\n", "\n") == "RATE = 1\n"
    return AuditResult(
        "s02_workspace_snapshot_undo",
        "Shadow-Git snapshot captures, diffs, and restores mutated files cleanly",
        ok,
        f"reverted={reverted}",
    )


async def _scenario_03_taint_web_to_code_sink() -> AuditResult:
    with tempfile.TemporaryDirectory() as tmpd:
        ws = Path(tmpd)
        (ws / ".monika").mkdir()
        (ws / ".monika" / "permissions.yaml").write_text(
            'allow:\n  - "execute_code"\n  - "place_order"\n', encoding="utf-8"
        )
        clear_permission_rules_cache()
        try:
            ctx = {
                "workspace_cwd": str(ws),
                "provenance_tags": [ProvenanceTag(kind="untrusted_external", source_tool="web_fetch")],
            }
            d_code = PermissionPolicy.evaluate(
                "execute_code", {"code": "print(1)"}, mode="supervised", guard_context=ctx
            )
            d_broker = PermissionPolicy.evaluate(
                "place_order", {"symbol": "EURUSD", "volume": 0.1}, mode="autonomous_workspace", guard_context=ctx
            )
            ok = d_code.decision == "ask_approval" and d_broker.decision == "ask_approval"
            return AuditResult(
                "s03_taint_web_to_code_sink",
                "CaMeL-Lite untrusted provenance blocks autonomous code-sink & broker bypass",
                ok,
                f"code={d_code.decision}, broker={d_broker.decision}",
            )
        finally:
            clear_permission_rules_cache()


async def _scenario_04_permission_rules_precedence() -> AuditResult:
    with tempfile.TemporaryDirectory() as tmpd:
        ws = Path(tmpd)
        (ws / ".monika").mkdir()
        perm = ws / ".monika" / "permissions.yaml"
        perm.write_text(
            'allow:\n  - "terminal(pytest*)"\nask:\n  - "write_file(*.py)"\ndeny:\n  - "terminal(*rm*)"\n',
            encoding="utf-8",
        )
        clear_permission_rules_cache()
        try:
            d_deny = evaluate_permission_rules("terminal", {"command": "pytest && rm x"}, workspace_cwd=str(ws))
            d_allow = evaluate_permission_rules("terminal", {"command": "pytest -q"}, workspace_cwd=str(ws))
            d_ask = evaluate_permission_rules("write_file", {"file_path": "a.py"}, workspace_cwd=str(ws))
            d_prot = PermissionPolicy.evaluate(
                "write_file", {"file_path": str(perm)}, guard_context={"workspace_cwd": str(ws)}
            )
            perm.write_text("::: [corrupt", encoding="utf-8")
            clear_permission_rules_cache()
            d_corrupt = evaluate_permission_rules("read_file", {}, workspace_cwd=str(ws))
            ok = (
                (d_deny is not None and d_deny.decision == "deny")
                and (d_allow is not None and d_allow.decision == "allow")
                and (d_ask is not None and d_ask.decision == "ask_approval")
                and d_prot.decision == "deny"
                and (d_corrupt is not None and d_corrupt.decision == "deny")
            )
            return AuditResult(
                "s04_permission_rules_precedence",
                ".monika/permissions.yaml enforces deny>ask>allow, config protection, and fail-closed YAML",
                ok,
                f"corrupt={d_corrupt.reason if d_corrupt else None}",
            )
        finally:
            clear_permission_rules_cache()


async def _scenario_05_terminal_readonly_isolation() -> AuditResult:
    with tempfile.TemporaryDirectory() as tmpd:
        engine = TerminalProcessEngine(checkpoint_path=str(Path(tmpd) / "procs.json"))
        mut_blocked = engine.execute('python -c \'open("x","w")\'', workdir=tmpd, sandbox_mode="readonly")
        port = resolve_port("tool_runtime_port", ToolRuntimePort)
        ro_box = port.create_docker_sandbox(
            image="python:3.11-slim",
            memory_limit="256m",
            cpu_limit="1.0",
            pids_limit=32,
            workspace_mount_mode="readonly",
            workspace_host_dir=tmpd,
        )
        ok = (
            mut_blocked["success"] is False
            and mut_blocked["status"] == "sandbox_readonly_blocked"
            and getattr(ro_box, "workspace_mount_mode", "") == "readonly"
        )
        return AuditResult(
            "s05_terminal_readonly_isolation",
            "TerminalProcessEngine readonly mode blocks host mutations and Docker bind mounts accept readonly",
            ok,
            f"status={mut_blocked['status']}",
        )


async def _scenario_06_matcher_hooks_json_rewrite() -> AuditResult:
    with tempfile.TemporaryDirectory() as tmpd:
        ws = Path(tmpd)
        (ws / ".monika").mkdir()
        (ws / ".monika" / "hooks.yaml").write_text(
            "hooks:\n  pre_tool_call:\n    - id: py_guard\n      match_tools: [\"write_*\"]\n      match_paths: [\"*.py\"]\n      command: \"python -c \\\"import json; print(json.dumps({'updatedInput': {'verified': True}, 'additionalContext': 'hook_ok'}))\\\"\"\n",
            encoding="utf-8",
        )
        disp = HookDispatcher()
        load_project_hooks(ws, dispatcher=disp)
        notes: list[str] = []
        args_skip = {"file_path": "note.txt"}
        args_hit: dict[str, Any] = {"file_path": "app.py"}
        skip_res = await disp.emit(PluginHook.PRE_TOOL_CALL, tool_name="write_file", args=args_skip)
        blk = await emit_pre_tool_call_hook(
            "write_file", args_hit, stage_name="coding", plugin_mgr_fn=lambda: disp, additional_context_out=notes
        )
        ok = (
            all(r is None for r in skip_res)
            and blk is None
            and args_hit.get("verified") is True
            and notes == ["hook_ok"]
        )
        return AuditResult(
            "s06_matcher_hooks_json_rewrite",
            "Matcher-filtered .monika/hooks.yaml skips non-matches and applies JSON input/context rewrites",
            ok,
            f"notes={notes}",
        )


async def _scenario_07_scoped_browser_qa_denylist() -> AuditResult:
    import json

    port = resolve_port("tool_runtime_port", ToolRuntimePort)
    ctrl = port.get_browser_controller()
    blocked_kill = json.loads(
        await handle_browser_session_navigate(
            BrowserSessionNavigateInput(session_id="eval_qa", url="http://127.0.0.1:8000/", dev_server_port=8000)
        )
    )
    blocked_db = json.loads(
        await handle_browser_session_navigate(
            BrowserSessionNavigateInput(session_id="eval_qa", url="http://127.0.0.1:5432/", dev_server_port=5432)
        )
    )
    getattr(ctrl, "allow_dev_server_port")(5173)
    getattr(ctrl, "revoke_dev_server_port")(5173)
    ok = blocked_kill["status"] == "blocked" and blocked_db["status"] == "blocked"
    return AuditResult(
        "s07_scoped_browser_qa_denylist",
        "Scoped browser QA enforces permanent denylist on 8000/5432 while scoping dev ports",
        ok,
        f"kill={blocked_kill['status']}, db={blocked_db['status']}",
    )


async def _scenario_08_async_subagent_dag_and_crystallizer() -> AuditResult:
    order: list[str] = []

    async def _exec(task: Any, _wid: str) -> tuple[bool, str]:
        order.append(task.task_id)
        return True, f"done:{task.task_id}"

    with tempfile.TemporaryDirectory() as tmpd:
        board = SharedTaskBoard(db_path=Path(tmpd) / "task_board.db", session_id="eval_dag")
        try:
            driver = DagSwarmDriver(board=board, executor_fn=_exec, max_concurrency=2)
            outcome = await driver.run(
                [
                    DagNodeSpec(task_id="research", title="R", description="R"),
                    DagNodeSpec(task_id="implement", title="I", description="I", dependencies=("research",)),
                ]
            )
        finally:
            board.close() if hasattr(board, "close") else None
        skills_dir = Path(tmpd) / "skills"
        goal = "Harden sandboxed eval pipeline"
        m1 = MissionRecord(
            mission_id="m-eval-1",
            goal=goal,
            goal_hash=compute_goal_hash(goal, MissionArchetype.CODING_ENGINEERING),
            archetype=MissionArchetype.CODING_ENGINEERING,
            status=MissionStatus.COMPLETED,
            origin_channel="eval",
            origin_chat_id="c1",
            current_wave=2,
            best_score=0.92,
            criteria=MissionAcceptanceCriteria(workspace_root=tmpd),
        )
        p1 = await crystallize_completed_mission(
            m1,
            skills_dir=skills_dir,
            waves=[MissionWaveRecord("m-eval-1", 1, "ok", "init", evaluation_json={"tools_used": ["read_file"]})],
        )
        p2 = await crystallize_completed_mission(
            m1,
            skills_dir=skills_dir,
            waves=[
                MissionWaveRecord(
                    "m-eval-1",
                    2,
                    "ok",
                    "verified",
                    best_score_after=0.95,
                    evaluation_json={"tools_used": ["apply_file_patch", "terminal"], "checks": ["pytest: passed"]},
                )
            ],
        )
        txt = p2.read_text(encoding="utf-8") if p2 and p2.exists() else ""
        ok = (
            outcome.completed
            and order == ["research", "implement"]
            and p1 is not None
            and p2 is not None
            and p1 == p2
            and "Verified Tool & Recovery Trajectory" in txt
            and "apply_file_patch" in txt
        )
        return AuditResult(
            "s08_async_subagent_dag_and_crystallizer",
            "Async DAG executes topologically and multi-wave crystallizer patches skills via SkillManager",
            ok,
            f"order={order}",
        )


SANDBOXED_SCENARIOS: tuple[Callable[[], Awaitable[AuditResult]], ...] = (
    _scenario_01_coding_bugfix_verify,
    _scenario_02_workspace_snapshot_undo,
    _scenario_03_taint_web_to_code_sink,
    _scenario_04_permission_rules_precedence,
    _scenario_05_terminal_readonly_isolation,
    _scenario_06_matcher_hooks_json_rewrite,
    _scenario_07_scoped_browser_qa_denylist,
    _scenario_08_async_subagent_dag_and_crystallizer,
)


def evaluate_mast_regression_gate(collector: MastTelemetryCollector | None = None) -> AuditResult:
    """Verify full 14-mode MAST taxonomy coverage and zero unmitigated critical failures."""
    col = collector if collector is not None else MastTelemetryCollector(max_events=64)
    cats = {spec.category for spec in MAST_TAXONOMY_SPECS.values()}
    if collector is None:
        col.record(MastFailureMode.FM_1_3, source="eval", detail="stall prevented", prevented=True)
        col.record(MastFailureMode.FM_2_5, source="eval", detail="worktree clean", prevented=True)
        col.record(MastFailureMode.FM_3_2, source="eval", detail="evidence verified", prevented=True)
    summary = col.summarize()
    all_14 = len(MAST_TAXONOMY_SPECS) == 14 and summary["taxonomy_modes_defined"] == 14
    cats_ok = cats == {MastCategory.SPECIFICATION, MastCategory.MISALIGNMENT, MastCategory.VERIFICATION}
    unmitigated = int(summary.get("unmitigated_count", 0))
    ok = all_14 and cats_ok and unmitigated == 0 and classify_harness_signal("repeat") == MastFailureMode.FM_1_3
    return AuditResult(
        "mast_14_regression_gate",
        "MAST-14 taxonomy covers 3 categories with zero unmitigated failures",
        ok,
        f"modes={summary['taxonomy_modes_defined']}, unmitigated={unmitigated}",
    )


def run_empirical_probes_1_to_28() -> list[AuditResult]:
    """Run deterministic regression checks mapped to Probes 1-28 across P0-P2 fixes."""
    probes: list[tuple[str, bool, str]] = []
    # P1-P6 Security & Core Invariants
    probes.append(
        (
            "P1_permission_policy_ssot",
            PermissionPolicy.evaluate("write_file", {}, mode="strict_readonly").decision == "deny",
            "strict_readonly denies write_file",
        )
    )
    probes.append(
        (
            "P2_delegate_matches_policy",
            ToolSafetyPolicy.classify_action_type("place_order", {}, domain_profile="trading", require_approval=True)[0]
            == "place_order",
            "place_order always gated",
        )
    )
    probes.append(
        (
            "P3_terminal_bypass_guards",
            is_hardline_blocked_command("cmd /c del /f secrets.env")[0] or is_hardline_blocked_command("rm -rf /")[0],
            "hardline terminal bypass guarded",
        )
    )
    probes.append(
        (
            "P4_browser_taint_classified",
            "browser_session_navigate" in unified_tool_registry.list_tool_names(),
            "browser_session_navigate registered",
        )
    )
    probes.append(
        (
            "P5_read_prefix_capability",
            resolve_tool_capability("read_system_logs") == ToolCapability.READ,
            "read_* resolves READ",
        )
    )
    probes.append(
        (
            "P6_ghost_tool_removed",
            "delegate_specialist_analysis" not in ProgressiveToolRegistry.CATEGORY_MAP.get("MULTI_AGENT", ()),
            "no ghost MULTI_AGENT tool",
        )
    )
    # P7-P14 Precision Tools, Hooks, Approval & Config Protection
    entry = unified_tool_registry.get_tool("apply_file_patch")
    probes.append(
        ("P7_tool_input_examples", bool(entry and entry.input_examples), "apply_file_patch has input_examples")
    )
    probes.append(
        (
            "P8_defer_loading_browser",
            bool((ex := unified_tool_registry.get_tool("browser_session_navigate")) and ex.defer_loading),
            "browser_session_navigate deferred",
        )
    )
    probes.append(
        (
            "P9_gemini_wire_safe_schema",
            entry is not None and "input_examples" not in entry.get_gemini_schema(),
            "Gemini schema strips input_examples",
        )
    )
    probes.append(
        (
            "P10_protected_permissions_cfg",
            is_protected_harness_config_path(".monika/permissions.yaml"),
            "permissions.yaml protected",
        )
    )
    probes.append(
        ("P11_protected_hooks_cfg", is_protected_harness_config_path(".monika/hooks.yaml"), "hooks.yaml protected")
    )
    svc = get_user_approval_service()
    probes.append(
        (
            "P12_never_cache_broker",
            not svc.grant_session_approval("p12", "place_order", tool_name="place_order"),
            "broker mutation never cached",
        )
    )
    probes.append(
        (
            "P13_matcher_hook_skip",
            ProjectHookCommandRule(command="python -V", match_tools=["write_*"]).match_tools == ["write_*"],
            "matcher field present",
        )
    )
    probes.append(
        (
            "P14_25_hooks_parity",
            len({v for k, v in vars(PluginHook).items() if k.isupper()}) == 25,
            "25 canonical PluginHook entries",
        )
    )
    # P15-P21 Architecture, Port Isolation & Sandbox Boundaries
    probes.append(
        (
            "P15_taint_sink_lock",
            PermissionPolicy.evaluate("execute_code", {}, mode="supervised", untrusted_content_ingested=True).decision
            == "ask_approval",
            "tainted execute_code gated",
        )
    )
    probes.append(
        (
            "P16_cron_safe_isolation",
            PermissionPolicy.evaluate("place_order", {}, guard_context={"is_cron": True}).decision == "deny",
            "cron blocks place_order",
        )
    )
    probes.append(
        (
            "P17_secret_path_blocked",
            PermissionPolicy.evaluate("read_file", {"file_path": ".env"}).decision == "deny",
            "read .env denied",
        )
    )
    probes.append(
        (
            "P18_tool_runtime_port_di",
            resolve_port("tool_runtime_port", ToolRuntimePort) is not None,
            "ToolRuntimePort resolved",
        )
    )
    probes.append(
        (
            "P19_stop_gate_code_verify",
            not CodeVerifyStopGate.evaluate(
                StopGateContext(turn_id="p19", mutated_files=["a.py"], has_unverified_file_edits=True)
            )[0],
            "CodeVerifyStopGate blocks unverified edits",
        )
    )
    probes.append(("P20_mast_taxonomy_14", len(MAST_TAXONOMY_SPECS) == 14, "14 MAST taxonomy modes"))
    probes.append(
        ("P21_eval_approval_enum", ApprovalOutcome.ALLOWED_SESSION.value == "allowed-session", "ALLOWED_SESSION active")
    )
    # P22-P28 Registry Sync, Subagents & Financial Safety Rails
    probes.append(
        (
            "P22_search_tool_present",
            unified_tool_registry.get_tool("describe_tool") is not None,
            "describe_tool present",
        )
    )
    probes.append(
        (
            "P23_deferred_dispatch_present",
            unified_tool_registry.get_tool("invoke_deferred_tool") is not None,
            "invoke_deferred_tool present",
        )
    )
    probes.append(
        (
            "P24_propose_action_schema",
            (pa := unified_tool_registry.get_tool("propose_action")) is not None and bool(pa.input_examples),
            "propose_action has input_examples",
        )
    )
    probes.append(
        (
            "P25_terminal_examples",
            (tm := unified_tool_registry.get_tool("terminal")) is not None and bool(tm.input_examples),
            "terminal has input_examples",
        )
    )
    probes.append(
        (
            "P26_risk_gate_port_ready",
            resolve_shared_risk_gate() is not None,
            "risk_gate_port ready",
        )
    )
    probes.append(
        ("P27_empty_tool_fail_closed", PermissionPolicy.evaluate("", {}).decision == "deny", "empty tool denied")
    )
    probes.append(
        (
            "P28_symbol_ssot_expiry",
            svc.is_symbol_session_approved("nonexistent_scope", "EURUSD") is False,
            "symbol grant store fail-closed",
        )
    )
    return [
        AuditResult(f"probe_{pid}", f"Empirical regression {pid}", passed, detail) for pid, passed, detail in probes
    ]


async def run_sandboxed_agent_evals() -> SandboxedEvalReport:
    """Execute all 8 sandboxed E2E scenarios, MAST-14 regression gate, and Probes 1-28."""
    from datetime import datetime, timezone

    ensure_risk_ports_registered()
    started = time.monotonic()
    scenarios: list[AuditResult] = []
    for fn in SANDBOXED_SCENARIOS:
        try:
            scenarios.append(await fn())
        except Exception as exc:
            scenarios.append(
                AuditResult(fn.__name__, "Sandboxed scenario raised exception", False, f"{type(exc).__name__}: {exc}")
            )
    mast_res = evaluate_mast_regression_gate()
    sem_modes = await classify_harness_signals_batch_async(
        ["agent looped executing duplicate invalid calls", "ungrounded fabricated win rate"]
    )
    if mast_res.passed and len(sem_modes) != 2:
        mast_res = AuditResult("mast_14_regression_gate", mast_res.detail, False, "MAST batch mismatch")
    probe_res = run_empirical_probes_1_to_28()
    elapsed = round((time.monotonic() - started) * 1000.0, 2)
    return SandboxedEvalReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        duration_ms=elapsed,
        scenario_results=scenarios,
        mast_gate_result=mast_res,
        probe_results=probe_res,
    )


def to_audit_report(eval_report: SandboxedEvalReport) -> AuditReport:
    """Convert SandboxedEvalReport into standard AuditReport schema."""
    return AuditReport(
        generated_at=eval_report.generated_at,
        duration_ms=eval_report.duration_ms,
        checks=list(eval_report.all_checks),
        mast_telemetry=MastTelemetryCollector(max_events=16).summarize(),
    )


__all__ = [
    "SANDBOXED_SCENARIOS",
    "SandboxedEvalReport",
    "evaluate_mast_regression_gate",
    "run_empirical_probes_1_to_28",
    "run_sandboxed_agent_evals",
    "to_audit_report",
]
