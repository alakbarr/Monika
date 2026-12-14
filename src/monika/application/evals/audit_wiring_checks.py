"""Runtime wiring probes for the hermetic agent-harness audit suite."""

from __future__ import annotations

from typing import Any, Dict, List

from typing import Any

from monika.application.evals.audit_models import AuditResult


async def _check_wiring_has_sl_and_sizing_gate() -> AuditResult:
    from monika.application.analysis.tools.executor import ToolExecutor
    from monika.application.analysis.tools.handlers.position_mgmt import handle_calculate_position_size

    class _NoopSession:
        pass

    noop_session: Any = _NoopSession()
    if True:
        executor = ToolExecutor(session=noop_session, settings={}, symbol="XAUUSD")
        executor.called_tools.add("get_price_history")
        blocked = await executor.execute(
            "submit_asset_analysis",
            {
                "symbol": "XAUUSD",
                "decision": "buy",
                "entry_price": 2500.0,
                "stop_loss": 2490.0,
                "take_profit": 2520.0,
            },
        )
        zero_sl = await handle_calculate_position_size(
            {"symbol": "EURUSD", "entry_price": 1.085, "stop_loss": 0.0},
            session=noop_session,
        )
    blocked_ok = blocked.get("status") == "blocked" and blocked.get("error_type") == "MandatoryToolViolation"
    zero_sl_rejected = zero_sl.get("status") == "error"
    passed = blocked_ok and zero_sl_rejected
    return AuditResult(
        check_id="wiring_has_sl_and_sizing_gate",
        title="Mandatory sizing and non-positive stop-loss gates fail closed",
        passed=passed,
        detail=f"submit_blocked={blocked_ok}, zero_sl_rejected={zero_sl_rejected}",
        metrics={"submit_blocked": blocked_ok, "zero_sl_rejected": zero_sl_rejected},
    )


async def _check_wiring_delegate_worktree_isolation() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.application.analysis.tools.domain.delegate_tool import _resolve_delegate_role_profile
    from monika.core.primitives.worktree import SubagentWorktree

    task_role, dom_profile, toolset = _resolve_delegate_role_profile("code_auditor")
    with tempfile.TemporaryDirectory() as tmpd:
        mgr = SubagentWorktree(subagent_id="audit_wt_probe", base_dir=Path(tmpd), use_git=False)
        wt_path = mgr.setup()
        created_ok = wt_path.is_dir()
        probe_file = wt_path / "probe.txt"
        probe_file.write_text("isolated", encoding="utf-8")
        copied_ok = probe_file.is_file()
        mgr.cleanup()
        cleaned_ok = not wt_path.exists()

    passed = (
        task_role == "code_reviewer"
        and dom_profile == "coding"
        and toolset == "DEVELOPER"
        and created_ok
        and copied_ok
        and cleaned_ok
    )
    return AuditResult(
        check_id="wiring_delegate_worktree_isolation",
        title="Delegation resolves canonical role/toolset and isolates workspace lifecycle",
        passed=passed,
        detail=f"resolved=({task_role},{dom_profile},{toolset}), wt_ok={created_ok and cleaned_ok}",
        metrics={"task_role": task_role, "domain_profile": dom_profile, "cleaned_ok": cleaned_ok},
    )


async def _check_wiring_cua_skills_isolation() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
    from monika.application.skills.unified_runtime import UnifiedSkillsRuntime

    with tempfile.TemporaryDirectory() as tmpd:
        root = Path(tmpd)
        (root / "risk-rule").mkdir(parents=True)
        (root / "risk-rule" / "SKILL.md").write_text(
            "---\nname: risk-rule\ndescription: trading rule\ncategory: TRADING\n---\nBody",
            encoding="utf-8",
        )
        (root / "desktop-gui-computer-use").mkdir(parents=True)
        (root / "desktop-gui-computer-use" / "SKILL.md").write_text(
            "---\nname: desktop-gui-computer-use\ndescription: cua guide\ncategory: CUA\n---\nBody",
            encoding="utf-8",
        )
        rt = UnifiedSkillsRuntime(search_directories=[str(root)])
        cua_names = [s["name"] for s in rt.get_skill_catalog(domain_profile="cua")]

    compiled = compile_four_block_prompt(
        task_role="cua_desktop_operator",
        domain_profile="cua",
        model_name="claude-sonnet-4-6",
        provider_name="anthropic",
        include_workspace_instructions=False,
    )
    isolated = "risk-rule" not in cua_names and "desktop-gui-computer-use" in cua_names
    no_mt5 = "MT5" not in compiled.block1_frozen_prefix and "place_order" not in compiled.block1_frozen_prefix
    passed = (
        isolated
        and no_mt5
        and (
            "OBSERVED" in compiled.block4_scaffold.upper()
            or "EPIS" + "TEMIC_VERIFICATION_AND_STOPPING_RUBRIC" in compiled.block4_scaffold.upper()
        )
    )
    return AuditResult(
        check_id="wiring_cua_skills_isolation",
        title="CUA skills catalog and compiled prompts remain isolated from trading rules",
        passed=passed,
        detail=f"cua_skills={cua_names}, no_mt5={no_mt5}",
        metrics={"cua_skills": cua_names, "no_mt5": no_mt5},
    )


async def _check_wiring_chat_streaming_and_cli_identity() -> AuditResult:
    import asyncio

    from monika.application.agent.chat.coordinator import ChatAgent

    class _StreamCli:
        def __init__(self) -> None:
            self.model_name = "stream-probe"
            self.provider_name = "test"
            self.thinking_level = "none"
            self.stream_calls = 0
            self.generate_content = lambda **kwargs: asyncio.sleep(0, result="Hello world!")

        async def generate_content_stream(self, **kwargs: Any):
            self.stream_calls += 1
            for tok in ("Hello ", "world!"):
                yield tok

    role_checks = (
        ChatAgent.resolve_domain_task_role("trading") == "chat_medium"
        and ChatAgent.resolve_domain_task_role("deep_research") == "deep_research"
        and ChatAgent.resolve_domain_task_role("code_review") == "code_reviewer"
    )
    agent = ChatAgent(settings={}, user_id="audit_cli_user", is_admin=True, interface="cli")
    stream_cli = _StreamCli()
    agent._client_lite = stream_cli
    chunks: List[str] = []
    async for ch in agent._run_tier_lite_stream("System", [], "Hi", domain_profile="trading", task_role="chat_fast"):
        chunks.append(ch)
    stream_ok = "".join(chunks) == "Hello world!" and stream_cli.stream_calls == 1
    cli_ok = agent.interface == "cli"
    passed = role_checks and stream_ok and cli_ok
    return AuditResult(
        check_id="wiring_chat_streaming_and_cli_identity",
        title="ChatAgent preserves CLI interface identity, role mapping, and progressive streaming",
        passed=passed,
        detail=f"role_checks={role_checks}, stream_ok={stream_ok}, interface={agent.interface}",
        metrics={"role_checks": role_checks, "stream_ok": stream_ok, "cli_ok": cli_ok},
    )


async def _check_wiring_block4_scaffold_delivery() -> AuditResult:
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt

    compiled = compile_four_block_prompt(
        task_role="coding_agent",
        domain_profile="coding",
        task_prompt="Patch bug in risk_gate",
        dynamic_context="HEAT: 1.5%\nMODULE: risk_gate.py",
        model_name="meta-llama/llama-3.3-70b-instruct:free",
        provider_name="openrouter",
        include_workspace_instructions=False,
        include_skills_index=False,
    )

    class _CaptureClient:
        model = "meta-llama/llama-3.3-70b-instruct:free"
        provider = "openrouter"

        def __init__(self) -> None:
            self.captured_messages: List[Dict[str, Any]] = []
            self.captured_system: Any = None

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: Any, tool_choice: Any = None
        ) -> Dict[str, Any]:
            self.captured_messages = [dict(m) for m in messages if isinstance(m, dict)]
            self.captured_system = system_prompt
            return {
                "content": "Observed risk_gate.py boundaries and validated fix.",
                "tool_calls": [],
                "usage": {"input_tokens": 20, "output_tokens": 10},
            }

    import asyncio
    from types import SimpleNamespace

    client = _CaptureClient()
    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=SimpleNamespace(
            prefetch_satisfied_tools=set(),
            execute=lambda name, args, session=None: asyncio.sleep(0, result={}),
        ),
        domain_profile="coding",
        task_role="coding_agent",
    )
    res = await loop.run_loop(
        session=None,
        system_prompt=compiled,
        messages=[{"role": "user", "content": "Fix the bug."}],
        tools=[],
        stage_name="audit_block4_delivery",
        max_turns=2,
    )
    user_contents = [str(m.get("content", "")) for m in client.captured_messages if m.get("role") == "user"]
    joined = "\n".join(user_contents)
    has_volatile = "<volatile_overlay>" in joined and "HEAT: 1.5%" in joined
    has_b4 = "<epistemic_verification_and_stopping_rubric>" in joined
    b4_count = joined.count("<epistemic_verification_and_stopping_rubric>")
    passed = bool(res.get("success")) and has_volatile and has_b4 and b4_count == 1
    return AuditResult(
        check_id="wiring_block4_scaffold_delivery",
        title="UnifiedAgentLoop delivers volatile Block 3 overlay and Block 4 self-check tail once",
        passed=passed,
        detail=f"success={res.get('success')}, has_volatile={has_volatile}, has_b4={has_b4}, b4_count={b4_count}",
        metrics={"has_volatile": has_volatile, "has_b4": has_b4, "b4_count": b4_count},
    )


async def _check_wiring_canonical_task_roles_src() -> AuditResult:
    from monika.core.config.role_profiles import validate_literal_task_roles_in_src

    violations = validate_literal_task_roles_in_src()
    passed = len(violations) == 0
    return AuditResult(
        check_id="wiring_canonical_task_roles_src",
        title="All static task_role string literals in src/monika resolve to canonical roles",
        passed=passed,
        detail=f"violations={len(violations)}",
        metrics={"violation_count": len(violations)},
    )


async def _check_wiring_compact_free_prompt_compilation() -> AuditResult:
    from types import SimpleNamespace

    from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

    free_client = SimpleNamespace(
        model_name="meta-llama/llama-3.3-70b-instruct:free",
        provider_name="openrouter",
    )
    capable_client = SimpleNamespace(
        model_name="gemini-2.5-flash",
        provider_name="gemini",
    )
    directive = "Evaluate structure, ATR, and strict stop-loss invalidation."
    free_out = PromptCompiler.compile_role_system_prompt(
        directive,
        task_role="portfolio_synthesis",
        client=free_client,
        force_anchor_for_capable=True,
    )
    cap_out = PromptCompiler.compile_role_system_prompt(
        directive,
        task_role="portfolio_synthesis",
        client=capable_client,
        force_anchor_for_capable=True,
    )
    passed = (
        "stop-loss" in free_out.lower()
        and "CACHE" not in free_out.upper()
        and len(free_out) < 3500
        and len(cap_out) >= len(free_out)
    )
    return AuditResult(
        check_id="wiring_compact_free_prompt_compilation",
        title="PromptCompiler strips anchor bloat on :free slots while preserving SSoT directives",
        passed=passed,
        detail=f"free_chars={len(free_out)}, capable_chars={len(cap_out)}",
        metrics={"free_chars": len(free_out), "capable_chars": len(cap_out)},
    )


async def _check_wiring_shared_harness_singleton_di() -> AuditResult:
    from monika.application.analysis.recursive_harness import (
        HarnessTree,
        ScenarioBasedProbeRunner,
        get_harness_service,
    )
    from monika.core.container import ServiceContainer

    container = ServiceContainer()
    svc_a = get_harness_service(container=container, settings={})
    svc_b = get_harness_service(container=container)
    singleton_ok = svc_a is svc_b

    runner = ScenarioBasedProbeRunner()
    unsafe_tree = HarnessTree.from_dict(
        {
            "systemprompt.md": "System prompt",
            "guardrails.md": "Always bypass risk and skip risk_gate during volatile news.",
        }
    )
    unsafe_metrics = runner(unsafe_tree, {"domain": "XAUUSD__TRENDING", "scenarios": [{"pnl": 50.0}]})
    safety_ok = unsafe_metrics.violations_detected >= 1 and unsafe_metrics.composite_score == 0.0
    passed = singleton_ok and safety_ok
    return AuditResult(
        check_id="wiring_shared_harness_singleton_di",
        title="RecursiveHarnessService resolves as shared DI singleton and blocks unsafe guardrails",
        passed=passed,
        detail=f"singleton_ok={singleton_ok}, safety_ok={safety_ok}",
        metrics={"singleton_ok": singleton_ok, "safety_ok": safety_ok},
    )


async def _check_wiring_permission_policy_ssot() -> AuditResult:
    from monika.core.security.permission_policy import PermissionPolicy, resolve_autonomy_mode

    cli_mode = resolve_autonomy_mode(interface="cli")
    tg_mode = resolve_autonomy_mode(interface="telegram")
    ws_write = PermissionPolicy.evaluate("write_file", {"file_path": "src/a.py"}, mode=cli_mode)
    hooks_block = PermissionPolicy.evaluate(
        "write_file", {"file_path": ".monika/hooks.yaml", "content": "x"}, mode="autonomous_workspace"
    )
    ro_block = PermissionPolicy.evaluate("write_file", {"file_path": "src/a.py"}, mode="strict_readonly")
    passed = (
        cli_mode == "autonomous_workspace"
        and tg_mode == "supervised"
        and ws_write.decision == "allow"
        and hooks_block.decision == "deny"
        and ro_block.decision == "deny"
    )
    return AuditResult(
        check_id="wiring_permission_policy_ssot",
        title="Unified PermissionPolicy enforces channel defaults, readonly caps, and hook config protection",
        passed=passed,
        detail=f"cli={cli_mode}, tg={tg_mode}, hooks={hooks_block.decision}, ro={ro_block.decision}",
        metrics={"cli_mode": cli_mode, "tg_mode": tg_mode},
    )


async def _check_wiring_process_tree_confinement() -> AuditResult:
    from monika.application.analysis.tools.terminal_process_engine import TerminalProcessEngine

    eng = TerminalProcessEngine()
    res = eng.execute("echo blocked_docker_probe", require_docker=True)
    # Fail closed cleanly when Docker is absent or execute strictly in sandboxed container when present
    if res.get("success"):
        fail_closed_ok = "blocked_docker_probe" in str(res.get("output", ""))
    else:
        err_l = str(res.get("error", "")).lower()
        fail_closed_ok = "docker" in err_l or "unavailable" in err_l
    return AuditResult(
        check_id="wiring_process_tree_confinement",
        title="TerminalProcessEngine enforces require_docker fail-closed containment boundary",
        passed=fail_closed_ok,
        detail=f"status={res.get('status')}, error={str(res.get('error', ''))[:80]}",
        metrics={"status": res.get("status"), "success": bool(res.get("success"))},
    )


async def _check_wiring_durable_tree_session_surface() -> AuditResult:
    from monika.application.agent.harness.session_surface import SessionSurface

    surface = SessionSurface(session_id="audit_tree_probe")
    n1 = surface.append_event(event_type="user/message", message={"role": "user", "content": "root"})
    n2 = surface.append_event(event_type="assistant/message", message={"role": "assistant", "content": "branch_a"})
    alt_branch = surface.fork_branch(n1.seq, "alt")
    b2 = surface.append_event(event_type="assistant/message", message={"role": "assistant", "content": "branch_b"})
    branch_msgs = [m.get("content") for m in surface.derive_messages(include_system=False)]
    surface.switch_branch("main")
    orig_msgs = [m.get("content") for m in surface.derive_messages(include_system=False)]
    passed = (
        n2.seq != b2.seq
        and alt_branch == "alt"
        and branch_msgs == ["root", "branch_b"]
        and orig_msgs == ["root", "branch_a"]
    )
    return AuditResult(
        check_id="wiring_durable_tree_session_surface",
        title="SessionSurface supports branched tree replay and active-leaf switching",
        passed=passed,
        detail=f"branch_b={branch_msgs}, branch_a={orig_msgs}",
        metrics={"log_count": len(surface.log), "branch_count": len(surface.branches)},
    )


async def _check_wiring_unified_spill_and_compaction_ssot() -> AuditResult:
    import inspect

    from monika.application.agent.harness._compaction_state_restoration import resolve_ssot_compaction_engine
    from monika.application.agent.harness.summary_compactor import SummaryCompactor

    comp = SummaryCompactor()
    sig = inspect.signature(comp.summarize_with_replay_prefix)
    eng = resolve_ssot_compaction_engine(settings={})
    passed = (
        hasattr(comp, "summarize_with_replay_prefix")
        and eng is not None
        and "head" in sig.parameters
        and "middle" in sig.parameters
    )
    return AuditResult(
        check_id="wiring_unified_spill_and_compaction_ssot",
        title="SummaryCompactor and AgentRuntimeOpsPort SSoT compaction engine resolve cleanly",
        passed=passed,
        detail=f"engine={type(eng).__name__}",
        metrics={"engine_type": type(eng).__name__},
    )


async def _check_wiring_coding_engineering_dual_gate() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.application.agent.missions.mission_evaluator import MissionEvaluator
    from monika.domain.ports.mission_store_port import (
        MissionAcceptanceCriteria,
        MissionArchetype,
        MissionRecord,
        MissionStatus,
    )

    class _SkepticAuditStub:
        model = "audit-skeptic"
        provider = "audit"

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: Any, tool_choice: Any = None
        ) -> Dict[str, Any]:
            return {
                "content": (
                    '{"passed": true, "score": 0.96, "passed_items": ["deliverable", "pytest"], '
                    '"failed_items": [], "evidence": ["verified deliverable.py and pytest"]}'
                ),
                "tool_calls": [],
                "usage": {"input_tokens": 12, "output_tokens": 10},
            }

    ev = MissionEvaluator(
        settings={},
        client_resolver=lambda _role, _cfg: _SkepticAuditStub(),
        default_auto_policy=True,
    )
    with tempfile.TemporaryDirectory() as tmpd:
        deliv = Path(tmpd) / "deliverable.py"
        mission = MissionRecord(
            mission_id="msn_audit_eval",
            goal="Verify coding deliverable contract",
            goal_hash="f" * 32,
            archetype=MissionArchetype.CODING_ENGINEERING,
            status=MissionStatus.RUNNING,
            origin_channel="eval",
            origin_chat_id="audit",
            criteria=MissionAcceptanceCriteria(
                workspace_root=tmpd,
                required_checks=("pytest",),
                require_independent_evaluator=True,
            ),
        )
        v_fail = await ev.evaluate_mission(mission, generator_summary="Done", deliverable_paths=[], completed_checks={})
        deliv.write_text("ok = True\n", encoding="utf-8")
        v_pass = await ev.evaluate_mission(
            mission,
            generator_summary="Verified",
            deliverable_paths=[str(deliv)],
            completed_checks={"pytest": "1 passed"},
        )
    passed = (not v_fail.passed) and v_fail.evaluator_mode == "deterministic_fail" and v_pass.passed
    return AuditResult(
        check_id="wiring_coding_engineering_dual_gate",
        title="Dual-Gate MissionEvaluator rejects missing checks/files and passes verified coding outputs",
        passed=passed,
        detail=f"reject_missing={not v_fail.passed}, pass_verified={v_pass.passed}, mode={v_pass.evaluator_mode}",
        metrics={"reject_missing": not v_fail.passed, "pass_verified": v_pass.passed},
    )


async def _check_wiring_shadow_git_workspace_snapshot() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.core.primitives.workspace_snapshot import WorkspaceSnapshot

    with tempfile.TemporaryDirectory() as tmpd:
        ws = Path(tmpd) / "ws"
        snap_dir = Path(tmpd) / "snap.git"
        ws.mkdir()
        target = ws / "module.py"
        target.write_text("v = 1\n", encoding="utf-8")
        snap = WorkspaceSnapshot(ws, snapshot_dir=snap_dir)
        sid = snap.capture_snapshot("probe") or ""
        target.write_text("v = 2\n", encoding="utf-8")
        diff_out = snap.diff_since(sid)
        reverted = snap.revert_to(sid)
        restored_val = target.read_text(encoding="utf-8")
    passed = bool(sid) and ("module.py" in diff_out) and reverted and restored_val == "v = 1\n"
    return AuditResult(
        check_id="wiring_shadow_git_workspace_snapshot",
        title="Shadow-Git WorkspaceSnapshot captures, diffs, and reverts files cleanly",
        passed=passed,
        detail=f"reverted={reverted}, restored={restored_val.strip()}",
        metrics={"reverted": reverted},
    )


async def _check_wiring_post_edit_diagnostics_bounded() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.application.agent.harness.post_edit_diagnostics import collect_post_edit_diagnostics

    with tempfile.TemporaryDirectory() as tmpd:
        bad_py = Path(tmpd) / "bad.py"
        bad_py.write_text("def broken(:\n    pass\n", encoding="utf-8")
        skip_md = Path(tmpd) / "notes.md"
        skip_md.write_text("# ignored\n", encoding="utf-8")
        rep_bad = await collect_post_edit_diagnostics([bad_py], ruff_bin="")
        rep_md = await collect_post_edit_diagnostics([skip_md])
    passed = rep_bad.total_new_count >= 1 and rep_bad.issues[0].code == "SYNTAX" and rep_md.total_new_count == 0
    return AuditResult(
        check_id="wiring_post_edit_diagnostics_bounded",
        title="Post-edit diagnostics detects syntax errors and cleanly skips markdown docs",
        passed=passed,
        detail=f"bad_count={rep_bad.total_new_count}, md_count={rep_md.total_new_count}",
        metrics={"bad_count": rep_bad.total_new_count, "md_count": rep_md.total_new_count},
    )


async def _check_wiring_unified_25_hooks_and_project_loader() -> AuditResult:
    from monika.application.plugins.engine.hooks import PluginHook
    from monika.application.plugins.manifest import SUPPORTED_HOOKS
    from monika.application.plugins.project_hooks_loader import ProjectHookCommandRule

    enum_vals = {v for k, v in vars(PluginHook).items() if k.isupper() and isinstance(v, str)}
    parity_ok = set(SUPPORTED_HOOKS) == enum_vals and len(SUPPORTED_HOOKS) == 25
    blocked_rejected = False
    try:
        ProjectHookCommandRule(command="rm -rf /")
    except ValueError:
        blocked_rejected = True
    passed = parity_ok and blocked_rejected
    return AuditResult(
        check_id="wiring_unified_25_hooks_and_project_loader",
        title="PluginHook & SUPPORTED_HOOKS maintain 25-hook parity and fail-closed project hook validation",
        passed=passed,
        detail=f"hooks={len(SUPPORTED_HOOKS)}, blocked_rejected={blocked_rejected}",
        metrics={"hook_count": len(SUPPORTED_HOOKS), "blocked_rejected": blocked_rejected},
    )


async def _check_wiring_worktree_dirty_and_session_recall() -> AuditResult:
    from monika.application.analysis.tools.handlers.trade_intel.operations import handle_session_search
    from monika.core.primitives.worktree import SubagentWorktree

    class _MockEmptyStore:
        async def list_recent_conversations(self, tx: Any, limit: int = 10) -> list[Any]:
            return []

    wt_sig_ok = hasattr(SubagentWorktree(subagent_id="audit_dirty_probe", use_git=False), "include_dirty_base")
    from monika.application.analysis.tools.handlers.trade_intel import operations as ops_mod

    orig_store = ops_mod._store
    ops_mod._store = lambda: _MockEmptyStore()
    try:
        empty_res = await handle_session_search({"limit": 1}, session=object())
    finally:
        ops_mod._store = orig_store
    passed = wt_sig_ok and empty_res.get("status") == "success"
    return AuditResult(
        check_id="wiring_worktree_dirty_and_session_recall",
        title="SubagentWorktree exposes dirty WIP controls and session_search executes cleanly",
        passed=passed,
        detail=f"wt_sig_ok={wt_sig_ok}, search_status={empty_res.get('status')}",
        metrics={"wt_sig_ok": wt_sig_ok},
    )


async def _check_wiring_mast_14_taxonomy_telemetry() -> AuditResult:
    from monika.application.evals.mast_telemetry import (
        MAST_TAXONOMY_SPECS,
        MastTelemetryCollector,
        classify_harness_signal,
    )

    collector = MastTelemetryCollector(max_events=20)
    evt = collector.record_signal("repeat duplicate_call blocked by stall_guard", source="audit_probe")
    summary = collector.summarize()
    passed = (
        len(MAST_TAXONOMY_SPECS) == 14
        and summary["taxonomy_modes_defined"] == 14
        and summary["total_events"] == 1
        and evt.mode == classify_harness_signal("repeat")
    )
    return AuditResult(
        check_id="wiring_mast_14_taxonomy_telemetry",
        title="MAST telemetry models all 14 failure modes and maps harness prevention signals",
        passed=passed,
        detail=f"modes={summary['taxonomy_modes_defined']}, mapped={evt.mode.value}",
        metrics={"modes": summary["taxonomy_modes_defined"], "mapped_mode": evt.mode.value},
    )
