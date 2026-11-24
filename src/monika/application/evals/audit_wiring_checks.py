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
        ChatAgent.resolve_domain_task_role("trading") == "chat_interactive_balanced"
        and ChatAgent.resolve_domain_task_role("deep_research") == "deep_research"
        and ChatAgent.resolve_domain_task_role("code_review") == "code_reviewer"
    )
    agent = ChatAgent(settings={}, user_id="audit_cli_user", is_admin=True, interface="cli")
    stream_cli = _StreamCli()
    agent._client_lite = stream_cli
    chunks: List[str] = []
    async for ch in agent._run_tier_lite_stream(
        "System", [], "Hi", domain_profile="trading", task_role="chat_interactive_fast"
    ):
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
        task_role="risk_gate_aggressive",
        client=free_client,
        force_anchor_for_capable=True,
    )
    cap_out = PromptCompiler.compile_role_system_prompt(
        directive,
        task_role="risk_gate_aggressive",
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
