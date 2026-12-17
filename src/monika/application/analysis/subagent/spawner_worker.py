import asyncio
import json
import logging
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from monika.core.config.role_profiles import (
    ROLE_CAPABILITY_PROFILES,
    get_role_capability_profile,
    resolve_canonical_task_role,
)
from monika.core.security.tool_classification import FILE_WRITE_TOOLS, is_broker_write_tool
from monika.domain.ports.runtime_ports import (
    compile_system_prompt_for_capacity,
    estimate_tokens,
    get_cache_breakpoint_manager,
    get_llm_client_for_task as get_client_for_task,
    PromptCapacityTier,
    resolve_prompt_capacity_tier,
    truncate_to_budget,
)

logger = logging.getLogger("TradingAgent.SubagentSpawner")

from monika.application.analysis.subagent.spawner_models import (
    SubagentResult,
    SubagentSpec,
    _extract_tool_name,
)
from monika.application.plugins.engine.hooks import PluginHook
from monika.application.plugins.project_hooks_loader import emit_lifecycle_hook_safe


class SubagentWorker:
    """
    Dedicated worker executing a single specialized subtask in an isolated sandbox.
    Prevents context bleeding and enforces strict token & timeout boundaries.
    """

    def __init__(
        self,
        spec: SubagentSpec,
        client: Optional[Any] = None,
        settings: Optional[dict] = None,
    ):
        self.spec = spec
        self.settings = settings or {}
        self._client = client
        self._active_harness: Optional[Any] = None
        self._pending_steer_notes: List[str] = []

    def steer(self, message: str, *, sender: str = "parent_agent") -> bool:
        """Inject live steering guidance into the running subagent harness or queue it before start."""
        clean = (message or "").strip()
        if not clean:
            return False
        if self._active_harness is not None and hasattr(self._active_harness, "enqueue_steering"):
            self._active_harness.enqueue_steering(clean, sender=sender, mode="immediate")
            return True
        self._pending_steer_notes.append(clean)
        return True

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        tier = str(getattr(self.spec, "model_tier", "auto") or "auto").strip().lower()
        tier_role_map = {"fast": "chat_fast", "balanced": "chat_medium", "deep": "chat_deep"}
        candidates: list[str] = []
        if tier in tier_role_map:
            candidates.append(tier_role_map[tier])
        candidates.append(self.spec.task_role)
        if self.spec.task_role != "deep_research":
            candidates.append("deep_research")
        for role_cand in candidates:
            try:
                cli = get_client_for_task(role_cand, self.settings)
                if cli is not None:
                    return cli
            except Exception as e:
                logger.warning(
                    f"SubagentWorker [{self.spec.worker_id}]: Failed resolving client for role '{role_cand}': {e}."
                )
        return None

    def _resolve_effective_timeout(self, client: Any) -> float:
        """Honor explicit caller timeout_seconds (P20C); apply reasoning headroom only when omitted."""
        effective_timeout = float(self.spec.timeout_seconds or 360.0)
        if not bool(getattr(self.spec, "_timeout_explicit", False)) and effective_timeout >= 10.0:
            thinking_lvl = getattr(client, "thinking_level", None)
            thinking_budget = getattr(client, "thinking_budget", None)
            caps = getattr(client, "capabilities", None)
            supports_native_thinking = getattr(caps, "supports_native_thinking", False) is True
            has_lvl = isinstance(thinking_lvl, str) and thinking_lvl.lower() not in ("none", "off", "")
            has_budget = (
                isinstance(thinking_budget, (int, float))
                and not isinstance(thinking_budget, bool)
                and thinking_budget > 0
            )
            if has_lvl or has_budget or supports_native_thinking:
                return max(effective_timeout, 600.0)
            return max(effective_timeout, 360.0)
        return effective_timeout

    async def run(self) -> SubagentResult:
        """
        Executes the subagent task within an isolated UnifiedAgentLoop sandbox,
        governed by SubagentCoordinator (depth limits, deadlock-free slot handoff, WAL persistence).
        """
        from monika.application.analysis.prompt.prompt_compiler import PromptCompiler, compile_four_block_prompt
        from monika.application.analysis.subagent.isolated_harness import TreeBudgetTracker, _subagent_depth
        from monika.application.analysis.tools.session_scope import bind_workspace_cwd, reset_workspace_cwd
        from monika.core.container import invoke_runtime_hook

        UnifiedAgentLoop = invoke_runtime_hook("get_unified_agent_loop_cls")

        start_t = time.monotonic()
        coordinator = self.spec.coordinator or TreeBudgetTracker.get_instance().coordinator
        current_depth = max(_subagent_depth.get(), int(self.spec.spawn_depth or 0))
        effective_max_depth = int(getattr(coordinator, "max_depth", 3) or 3)
        if current_depth >= effective_max_depth:
            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=False,
                content="",
                elapsed_seconds=0.0,
                error=f"Maximum subagent delegation depth ({effective_max_depth}) exceeded (depth={current_depth})",
            )
        if not self.spec.can_spawn and current_depth > 0:
            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=False,
                content="",
                elapsed_seconds=0.0,
                error="Role is restricted from spawning further subagents",
            )

        client = self._get_client()

        if not client:
            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=False,
                content="",
                elapsed_seconds=0.0,
                error=f"No LLM client available for task role '{self.spec.task_role}'",
            )

        # Strip broker-write tools whenever allow_broker_write is False (non-negotiable subagent safety)
        scoped_tools = list(self.spec.tools or [])
        if not self.spec.allow_broker_write:
            scoped_tools = [t for t in scoped_tools if not is_broker_write_tool(_extract_tool_name(t))]

        canonical_role = resolve_canonical_task_role(self.spec.task_role, warn=False)
        role_profile = (
            get_role_capability_profile(canonical_role) if canonical_role in ROLE_CAPABILITY_PROFILES else None
        )
        resolved_domain = self.spec.domain_profile or (
            role_profile.domain_profile if role_profile is not None else "subagent"
        )

        logger.info(
            f"SubagentWorker [{self.spec.worker_id} - {self.spec.role}] starting "
            f"(domain={resolved_domain}, depth={current_depth + 1}/{effective_max_depth}, "
            f"tools={len(scoped_tools)}, timeout={self.spec.timeout_seconds}s)."
        )

        workspace_cwd_val = (
            (self.spec.metadata or {}).get("workspace_cwd") if isinstance(self.spec.metadata, dict) else None
        )
        # Preserve caller-compiled prompt when already 4-block compiled; otherwise compile cleanly
        raw_sys = str(self.spec.system_prompt or "").strip()
        model_name = UnifiedAgentLoop._get_client_str_attr(client, "model_name", "model")
        provider_name = UnifiedAgentLoop._get_client_str_attr(client, "provider_name", "provider")
        if "=== ROLE DIRECTIVE ===" in raw_sys or "SYSTEM CONSTITUTION" in raw_sys:
            low_mod = model_name.lower()
            low_prov = provider_name.lower()
            slot_tier = resolve_prompt_capacity_tier(
                model_name=model_name,
                provider_name=provider_name,
                settings=self.settings,
            )
            is_compact_target = (
                slot_tier == PromptCapacityTier.COMPACT
                or ":free" in low_mod
                or low_mod in ("openrouter/free", "free")
                or any(p in low_prov for p in ("ollama", "groq", "vllm", "local", "deepseek"))
                or "deepseek" in low_mod
            )
            raw_sys_with_skills = PromptCompiler.append_bound_skills_tier2(
                raw_sys,
                task_role=canonical_role or self.spec.task_role,
                domain_profile=resolved_domain,
                max_skills=3 if slot_tier == PromptCapacityTier.COMPACT else 6,
                max_total_chars=4000 if slot_tier == PromptCapacityTier.COMPACT else 12000,
            )
            raw_sys_for_slot = PromptCompiler.ensure_verification_self_check(
                raw_sys_with_skills,
                task_role=canonical_role,
                domain_profile=resolved_domain,
                settings=self.settings,
            )
            compiled_system_prompt: Any = (
                compile_system_prompt_for_capacity(
                    raw_sys_for_slot,
                    model_name=model_name,
                    provider_name=provider_name,
                    settings=self.settings,
                    tier=slot_tier,
                )
                if is_compact_target
                else raw_sys_for_slot
            )
        else:
            compiled_system_prompt = compile_four_block_prompt(
                task_role=canonical_role or self.spec.task_role or "deep_research",
                domain_profile=resolved_domain,
                role_directive=f"You are {self.spec.role}. Execute the delegated task rigorously.",
                task_prompt=self.spec.query,
                settings=self.settings,
                model_name=model_name,
                provider_name=provider_name,
                include_workspace_instructions=(resolved_domain in ("coding", "devops", "general", "research")),
                workspace_cwd=Path(str(workspace_cwd_val)) if workspace_cwd_val else None,
                inject_cache_anchor=False,
            )

        has_unified_iface = any(
            UnifiedAgentLoop._get_real_client_method(client, m) is not None
            for m in ("run_tool_agent", "generate_with_tools", "generate_content", "generate")
        )

        parent_session_id = (
            self.spec.parent_session_id or str(self.spec.metadata.get("parent_session_id", "")) or "subagent_pool"
        )
        run_id = coordinator.record_run_start(
            parent_session_id=parent_session_id,
            role_name=self.spec.role,
            depth=current_depth + 1,
            run_id=self.spec.worker_id,
        )
        depth_token = _subagent_depth.set(current_depth + 1)
        ws_token = bind_workspace_cwd(workspace_cwd_val) if workspace_cwd_val else None

        await emit_lifecycle_hook_safe(
            PluginHook.SUBAGENT_START,
            worker_id=self.spec.worker_id,
            role=self.spec.role,
            parent_session_id=parent_session_id,
            depth=current_depth + 1,
        )
        try:

            async def _execute_in_slot() -> Dict[str, Any]:
                async with coordinator.llm_slot():
                    if not has_unified_iface:
                        raise RuntimeError(
                            "SubagentWorker client must implement UnifiedAgentLoop interfaces "
                            "(run_tool_agent/generate_with_tools/generate_content/generate)."
                        )

                    raw_meta = self.spec.metadata if isinstance(self.spec.metadata, dict) else {}
                    sub_guard_ctx: Dict[str, Any] = {
                        "allow_broker_write": bool(self.spec.allow_broker_write),
                        "domain_profile": resolved_domain,
                        "subagent_worker_id": self.spec.worker_id,
                        "autonomy_mode": str(raw_meta.get("autonomy_mode") or "autonomous_workspace"),
                    }
                    if workspace_cwd_val:
                        sub_guard_ctx["workspace_cwd"] = str(workspace_cwd_val)

                    harness = UnifiedAgentLoop(
                        llm_client=client,
                        tool_executor=self.spec.tool_executor,
                        settings=self.settings,
                        max_tool_turns=max(1, int(self.spec.max_turns or 15)),
                        domain_profile=resolved_domain,
                        task_role=canonical_role or self.spec.task_role,
                        guard_context=sub_guard_ctx,
                    )
                    self._active_harness = harness
                    while self._pending_steer_notes:
                        harness.enqueue_steering(self._pending_steer_notes.pop(0), sender="parent_agent")
                    forked_prefix: List[Dict[str, Any]] = []
                    if self.spec.fork_parent_context and self.spec.parent_messages:
                        from monika.application.analysis.subagent.isolated_harness import (
                            extract_completed_turn_prefix,
                        )

                        forked_prefix = extract_completed_turn_prefix(list(self.spec.parent_messages))
                    if forked_prefix:
                        sub_messages: List[Dict[str, Any]] = [
                            *forked_prefix,
                            {"role": "user", "content": self.spec.query},
                        ]
                    else:
                        sub_messages = (
                            compiled_system_prompt.apply_to_messages(task_text=self.spec.query)
                            if hasattr(compiled_system_prompt, "apply_to_messages")
                            else [{"role": "user", "content": self.spec.query}]
                        )
                    DynamicToolLoader = invoke_runtime_hook("get_dynamic_tool_loader_cls")

                    prepared_scoped_tools = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
                        list(scoped_tools),
                        client,
                        self.settings,
                    )
                    loop_timeout = self._resolve_effective_timeout(client)
                    try:
                        loop_res = await harness.run_loop(
                            session=None,
                            system_prompt=compiled_system_prompt,
                            messages=sub_messages,
                            tools=prepared_scoped_tools,
                            stage_name=f"subagent_{self.spec.role.lower().replace(' ', '_')}",
                            timeout_seconds=loop_timeout,
                        )
                    finally:
                        self._active_harness = None
                    return {
                        "success": bool(loop_res.get("success", False)),
                        "reply": str(loop_res.get("final_text") or ""),
                        "content": str(loop_res.get("final_text") or ""),
                        "input_tokens": int(loop_res.get("input_tokens", 0) or 0),
                        "output_tokens": int(loop_res.get("output_tokens", 0) or 0),
                        "tool_calls_made": int(loop_res.get("tool_calls_made", 0) or 0),
                        "cost_usd": float(loop_res.get("total_cost_usd", 0.0) or 0.0),
                        "error": loop_res.get("error"),
                        "run_id": run_id,
                    }

            # Honor explicit caller timeout_seconds (P20C); only apply reasoning floor when omitted
            effective_timeout = self._resolve_effective_timeout(client)

            raw_res = await asyncio.wait_for(
                coordinator.wait_subagent(_execute_in_slot()),
                timeout=effective_timeout,
            )

            elapsed = time.monotonic() - start_t

            # Extract content and token metadata
            if isinstance(raw_res, dict):
                content = raw_res.get("reply") or raw_res.get("content") or ""
                in_tok = int(raw_res.get("input_tokens", 0) or 0)
                out_tok = int(raw_res.get("output_tokens", 0) or 0)
                tool_calls = int(raw_res.get("tool_calls_made", 0) or 0)
                cost_usd = float(raw_res.get("cost_usd", raw_res.get("total_cost_usd", 0.0)) or 0.0)
            else:
                content = str(raw_res)
                in_tok = estimate_tokens(self.spec.system_prompt + self.spec.query)
                out_tok = estimate_tokens(content)
                tool_calls = 0
                cost_usd = 0.0

            # Provider-level failures must never be reported as successful delegation.
            failure_reason: Optional[str] = None
            if isinstance(raw_res, dict):
                status = str(raw_res.get("status", "")).strip().lower()
                if raw_res.get("success") is False or raw_res.get("ok") is False:
                    failure_reason = str(raw_res.get("error") or status or "provider reported failure")
                elif raw_res.get("error"):
                    failure_reason = str(raw_res["error"])
                elif status in {"failed", "error", "rejected", "timeout"}:
                    failure_reason = status
            if failure_reason is None and not str(content).strip():
                failure_reason = "empty response"

            if failure_reason is not None:
                coordinator.record_run_finish(
                    run_id=run_id,
                    status="failed",
                    result_summary=str(content)[:500],
                    error=failure_reason,
                )
                return SubagentResult(
                    worker_id=self.spec.worker_id,
                    role=self.spec.role,
                    success=False,
                    content=content,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    tool_calls_made=tool_calls,
                    elapsed_seconds=round(elapsed, 2),
                    cost_usd=cost_usd,
                    error=failure_reason,
                    raw_result=raw_res if isinstance(raw_res, dict) else {"reply": content},
                )

            # Distillation contract enforcement
            content_tok = estimate_tokens(content)
            if content_tok > self.spec.max_distilled_tokens:
                logger.info(
                    f"SubagentWorker [{self.spec.worker_id}] output ({content_tok} tok) "
                    f"exceeded contract ({self.spec.max_distilled_tokens} tok). Distilling."
                )
                content = truncate_to_budget(content, max_tokens=self.spec.max_distilled_tokens)

            from monika.application.agent.harness.anti_slop_gate import AntiSlopQualityGate

            content = AntiSlopQualityGate.sanitize_surface_slop(content)

            coordinator.record_run_finish(
                run_id=run_id,
                status="completed",
                result_summary=str(content)[:500],
            )
            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=True,
                content=content,
                input_tokens=in_tok,
                output_tokens=out_tok,
                tool_calls_made=tool_calls,
                elapsed_seconds=round(elapsed, 2),
                cost_usd=cost_usd,
                raw_result=raw_res if isinstance(raw_res, dict) else {"reply": content},
            )

        except asyncio.TimeoutError:
            elapsed = time.monotonic() - start_t
            coordinator.record_run_finish(
                run_id=run_id,
                status="timed_out",
                error=f"Timeout after {self.spec.timeout_seconds}s",
            )
            logger.warning(
                f"SubagentWorker [{self.spec.worker_id} - {self.spec.role}] "
                f"TIMED OUT after {self.spec.timeout_seconds}s"
            )
            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=False,
                content=f"[Timeout] Analysis by {self.spec.role} exceeded execution timeout ({self.spec.timeout_seconds}s).",
                elapsed_seconds=round(elapsed, 2),
                error=f"Timeout after {self.spec.timeout_seconds}s",
            )
        except Exception as e:
            elapsed = time.monotonic() - start_t
            coordinator.record_run_finish(
                run_id=run_id,
                status="failed",
                error=str(e),
            )
            logger.error(
                f"SubagentWorker [{self.spec.worker_id} - {self.spec.role}] execution failed: {e}",
                exc_info=True,
            )
            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=False,
                content=f"[Error] Analysis by {self.spec.role} encountered an error: {e}",
                elapsed_seconds=round(elapsed, 2),
                error=str(e),
            )
        finally:
            await emit_lifecycle_hook_safe(
                PluginHook.SUBAGENT_STOP,
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                parent_session_id=parent_session_id,
            )
            self._active_harness = None
            if ws_token is not None:
                reset_workspace_cwd(ws_token)
            _subagent_depth.reset(depth_token)
