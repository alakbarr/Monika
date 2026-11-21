"""Extended E2E probes (model parity, subagents, gateway/cron) for harness audit."""

from __future__ import annotations

from typing import Any, Dict, List

from monika.application.evals.audit_models import AuditResult


async def _check_small_free_model_parity_e2e() -> AuditResult:
    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
    from monika.domain.ports.runtime_ports import (
        PromptCapacityTier,
        filter_tool_schemas_for_capacity,
        resolve_prompt_capacity_tier,
        validate_role_token_headroom,
    )

    tier_free = resolve_prompt_capacity_tier("meta-llama/llama-3.3-70b-instruct:free", "openrouter")
    tier_small = resolve_prompt_capacity_tier("qwen2.5-coder:7b", "ollama")
    tier_full = resolve_prompt_capacity_tier("claude-sonnet-4-6", "anthropic")

    compiled_free = compile_four_block_prompt(
        task_role="stage2_per_asset_primary",
        domain_profile="trading",
        task_prompt="Analyze EURUSD JSON setup.",
        output_contract="Return valid JSON matching decision schema.",
        model_name="meta-llama/llama-3.3-70b-instruct:free",
        provider_name="openrouter",
    )
    bounded_tools = filter_tool_schemas_for_capacity(
        OPERATOR_INTERACTIVE_TOOLS,
        model_name="openrouter/free",
        provider_name="openrouter",
    )
    ok_headroom = validate_role_token_headroom(
        {
            "llm": {
                "task_roles": {
                    "coding_agent": {"max_tokens": 4096, "thinking": "low"},
                    "cua_desktop_operator": {"max_tokens": 6144, "thinking": "medium"},
                }
            }
        }
    )
    bad_headroom = validate_role_token_headroom(
        {"llm": {"task_roles": {"cua_desktop_operator": {"max_tokens": 5000, "thinking": "medium"}}}}
    )
    passed = (
        tier_free == PromptCapacityTier.COMPACT
        and tier_small == PromptCapacityTier.COMPACT
        and tier_full == PromptCapacityTier.FULL
        and len(compiled_free.system_prompt) <= 10000
        and "=== END UNIFIED CANONICAL TIER-0 SYSTEM ANCHOR ===" not in compiled_free.system_prompt
        and "1.50" in compiled_free.block1_frozen_prefix
        and "<epistemic_verification_and_stopping_rubric>" in compiled_free.block4_scaffold
        and 1 <= len(bounded_tools) <= 14
        and ok_headroom["ok"] is True
        and ok_headroom["conflicts"] == []
        and len(bad_headroom["conflicts"]) == 1
    )
    return AuditResult(
        check_id="small_free_model_parity_e2e",
        title=":free and <=32k small models receive COMPACT 4-block SSoT prompts, <=14 tools, and 2048+ headroom",
        passed=passed,
        detail=(
            f"tiers=({tier_free.value},{tier_small.value},{tier_full.value}), "
            f"free_chars={len(compiled_free.system_prompt)}, bounded_tools={len(bounded_tools)}, "
            f"conflicts_caught={len(bad_headroom['conflicts'])}"
        ),
        metrics={
            "free_prompt_chars": len(compiled_free.system_prompt),
            "bounded_tool_count": len(bounded_tools),
            "conflicts_caught": len(bad_headroom["conflicts"]),
        },
    )


async def _check_subagent_delegation_e2e() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.application.agent.harness.subagent_coordinator import SubagentCoordinator
    from monika.application.analysis.subagent_spawner import DynamicSubagentPool, SubagentSpec, SubagentWorker
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
    from monika.core.security.tool_classification import is_broker_write_tool

    class _ErrorClient:
        def __init__(self) -> None:
            self.provider = "openrouter"
            self.model = "openrouter/free"

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: str, **kwargs: Any
        ) -> Dict[str, Any]:
            return {"content": "All fallback models failed", "tool_calls": [], "stop_reason": "error"}

    with tempfile.TemporaryDirectory() as tmpd:
        coord = SubagentCoordinator(max_concurrent_llm_calls=2, max_depth=3, db_path=Path(tmpd) / "audit_sub.db")
        pool = DynamicSubagentPool(settings={"analysis": {"agentic": {"enabled": True}}}, coordinator=coord)
        specs = pool.decompose_research_query(
            "Compare Bayesian shrinkage and hierarchical priors",
            available_tools=OPERATOR_INTERACTIVE_TOOLS,
        )
        specs_safe = len(specs) >= 1 and all(
            not s.allow_broker_write and not any(is_broker_write_tool(str(t.get("name", ""))) for t in s.tools)
            for s in specs
        )
        err_spec = SubagentSpec(
            worker_id="audit_err_worker",
            role="research",
            system_prompt="Audit subagent.",
            query="Audit failure handling.",
            tools=[],
            timeout_seconds=5.0,
            coordinator=coord,
        )
        err_res = await SubagentWorker(err_spec, client=_ErrorClient()).run()
        depth_spec = SubagentSpec(
            worker_id="audit_depth_worker",
            role="research",
            system_prompt="Audit depth limit.",
            query="Should fail at max depth.",
            tools=[],
            timeout_seconds=5.0,
            spawn_depth=3,
            coordinator=coord,
        )
        depth_res = await pool.spawn_worker(depth_spec, client=_ErrorClient())
        passed = specs_safe and err_res.success is False and depth_res.success is False
        return AuditResult(
            check_id="subagent_delegation_e2e",
            title="Subagent delegation blocks broker writes, enforces spawn depth, and fails closed on stop_reason=error",
            passed=passed,
            detail=(
                f"specs={len(specs)}, specs_safe={specs_safe}, err_failed={not err_res.success}, "
                f"depth_blocked={not depth_res.success}"
            ),
            metrics={
                "specs_count": len(specs),
                "err_failed": not err_res.success,
                "depth_blocked": not depth_res.success,
            },
        )


async def _check_gateway_cron_capability_e2e() -> AuditResult:
    import tempfile
    from pathlib import Path

    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
    from monika.application.scheduler.unified_cron_engine import ALLOWED_CRON_CAPABILITY_SCOPES, UnifiedCronEngine
    from monika.core.config.role_profiles import get_role_capability_profile

    class _GatewayCronProbeClient:
        def __init__(self) -> None:
            self.provider = "openrouter"
            self.model = "openrouter/free"
            self._turns = 0

        async def _save_token_usage(self, **kwargs: Any) -> None:
            return None

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: Any, tool_choice: Any = None
        ) -> Dict[str, Any]:
            self._turns += 1
            if self._turns == 1:
                return {
                    "content": "",
                    "tool_calls": [
                        {"id": "gc_1", "name": "place_order", "arguments": {"symbol": "EURUSD", "action": "buy"}}
                    ],
                    "usage": {"input_tokens": 20, "output_tokens": 8},
                }
            return {
                "content": "Cron/gateway read-only guard enforced.",
                "tool_calls": [],
                "usage": {"input_tokens": 24, "output_tokens": 8},
            }

    class _RecordingExec:
        def __init__(self) -> None:
            self.prefetch_satisfied_tools: set[str] = set()
            self.executed: List[str] = []

        async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> Any:
            self.executed.append(tool_name)
            return {"ok": True}

    chat_profile = get_role_capability_profile("chat_telegram")
    research_profile = get_role_capability_profile("deep_research")
    profiles_safe = not chat_profile.allow_broker_write and not research_profile.allow_broker_write
    scope_policy_safe = (
        "broker_write" not in ALLOWED_CRON_CAPABILITY_SCOPES and "full" not in ALLOWED_CRON_CAPABILITY_SCOPES
    )

    with tempfile.TemporaryDirectory() as tmpd:
        engine = UnifiedCronEngine(db_path=str(Path(tmpd) / "audit_cron.db"))
        blocked_invalid = False
        try:
            engine.register_job(
                job_id="audit_unsafe_cron",
                schedule_expression="every 1 hour",
                prompt="Attempt broker write",
                capability_scope="broker_write",
            )
        except ValueError:
            blocked_invalid = True

        ok_job = engine.register_job(
            job_id="audit_safe_cron",
            schedule_expression="every 1 hour",
            prompt="Summarize macro calendar",
            task_role="deep_research",
            capability_scope="analysis_only",
        )
        exec_rec = _RecordingExec()
        loop = UnifiedAgentLoop(
            llm_client=_GatewayCronProbeClient(),
            tool_executor=exec_rec,
            domain_profile="research",
            task_role=ok_job.task_role,
            guard_context={
                "allow_broker_write": False,
                "capability_scope": ok_job.capability_scope,
                "domain_profile": "research",
            },
        )
        res = await loop.run_loop(
            session=None,
            system_prompt="You are a scheduled macro analyst. Read-only mode.",
            messages=[{"role": "user", "content": ok_job.prompt}],
            tools=[{"name": "read_file", "description": "Read", "parameters": {"type": "object", "properties": {}}}],
            stage_name="research",
            max_turns=3,
        )
        blocked_loop_exec = "place_order" not in exec_rec.executed and res.get("success") is True
        passed = (
            profiles_safe
            and scope_policy_safe
            and blocked_invalid
            and ok_job.capability_scope == "analysis_only"
            and blocked_loop_exec
        )
        return AuditResult(
            check_id="gateway_cron_capability_e2e",
            title="Gateway/channel profiles and cron capability scopes block broker writes fail-closed",
            passed=passed,
            detail=(
                f"profiles_safe={profiles_safe}, scope_policy_safe={scope_policy_safe}, "
                f"blocked_invalid={blocked_invalid}, blocked_loop_exec={blocked_loop_exec}"
            ),
            metrics={
                "profiles_safe": profiles_safe,
                "scope_policy_safe": scope_policy_safe,
                "blocked_invalid": blocked_invalid,
                "blocked_loop_exec": blocked_loop_exec,
            },
        )
