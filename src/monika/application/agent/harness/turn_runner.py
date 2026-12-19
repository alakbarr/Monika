# ==============================================================================
# Package: monika.application.agent.harness
# File: turn_runner.py
# ==============================================================================

"""
Turn Runner & Macro-Turn / Micro-Step Execution Lifecycle.
Drives bounded in-step LLM retries, TurnResponseGuards recovery, TurnStopAuditor
completion auditing, AntiSlopQualityGate enforcement, liveness watchdogs, and
final AgentExecutionResult assembly.
"""

from __future__ import annotations

import asyncio
import copy

_retry_sleep = asyncio.sleep
from decimal import Decimal
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from monika.application.agent.harness._task_completion_verifier import enrich_step_error_with_thinking_guidance
from monika.application.agent.harness.context_budget_manager import ContextBudgetManager
from monika.application.agent.harness.harness_state import LoopRunState, init_loop_run_state
from monika.application.agent.harness.message_repair import repair_message_history
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.stream_relay import StreamRelay
from monika.application.agent.harness.tool_dispatch_coordinator import ToolDispatchCoordinator
from monika.application.agent.harness.turn_budget import (
    WallClockBudgetManager,
    apply_mandatory_grace_turn,
    apply_sandbox_tool_block_retry_guidance,
    is_billing_llm_error,
    is_transient_llm_error,
    resolve_wrapup_turn_overrides,
)
from monika.application.agent.harness.turn_liveness import (
    TurnLivenessWatchdog,
    cleanup_turn_loop_exit,
    refresh_turn_watchdog_stall,
    start_turn_liveness_watchdog,
)
from monika.application.agent.harness.turn_response_guards import TurnResponseGuards
from monika.application.plugins.engine.hooks import PluginHook
from monika.application.plugins.project_hooks_loader import emit_lifecycle_hook_safe
from monika.application.analysis.tools.session_scope import bind_tool_session_id
from monika.application.plugins.engine.hooks import PluginHook, get_plugin_manager

logger = logging.getLogger("Monika.Application.Agent.TurnRunner")

MAX_IN_STEP_RETRIES: int = 3


class TurnRunner:
    """Executes the macro-turn / micro-step ReAct loop on behalf of UnifiedAgentLoop."""

    @staticmethod
    def is_transient_error(exc: Exception) -> bool:
        """Determine if an LLM or network error is transient and eligible for in-step retry."""
        return is_transient_llm_error(exc)

    @staticmethod
    def is_billing_error(exc: Optional[Exception]) -> bool:
        """Determine if an error is a non-retryable billing/quota failure."""
        return is_billing_llm_error(exc)

    @staticmethod
    async def execute_llm_turn_with_retries(
        harness: Any,
        active_surface: SessionSurface,
        current_messages: List[Dict[str, Any]],
        active_tools: List[Dict[str, Any]],
        system_prompt: Any,
        turns: int,
        total_steps: int,
        effective_timeout: float,
        stage_name: str,
        phase_latencies: Dict[str, float],
        deadline: Optional[float] = None,
        max_timeout_retries: Optional[int] = None,
    ) -> Tuple[Any, Optional[Exception], int]:
        """Run an LLM step with bounded retries, emergency compaction, and fallback swap."""
        response = None
        in_step_retries = 0
        step_error: Optional[Exception] = None
        msgs_for_step = repair_message_history(list(current_messages))
        plugin_mgr = get_plugin_manager()
        allowed_timeout_retries = (
            (0 if effective_timeout >= 240.0 else 1) if max_timeout_retries is None else max_timeout_retries
        )
        try:
            await plugin_mgr.emit(
                PluginHook.PRE_LLM_CALL,
                stage_name=stage_name,
                turn=turns,
                messages=msgs_for_step,
                tools=active_tools,
            )

            while True:
                total_steps += 1
                active_surface.append_event(
                    event_type="step/start",
                    metadata={"turn": turns, "step": total_steps, "global_step": total_steps},
                )
                step_cap = ContextBudgetManager.clamp_step_timeout(effective_timeout, deadline)
                step_llm_start = time.monotonic()
                try:
                    sys_prompt_for_llm = (
                        harness._surface_node_0 if harness._surface_node_0 is not None else system_prompt
                    )
                    msgs_for_llm = copy.deepcopy(msgs_for_step)
                    async with ContextBudgetManager.acquire_optional_transport_slot(harness.llm_client):
                        step_cap = ContextBudgetManager.clamp_step_timeout(effective_timeout, deadline)
                        async with asyncio.timeout(step_cap):
                            response = await harness._invoke_llm_step(
                                msgs_for_llm,
                                active_tools,
                                sys_prompt_for_llm,
                            )

                    phase_latencies[f"turn_{turns}_step_{total_steps}_llm"] = time.monotonic() - step_llm_start
                    step_error = None
                    break
                except Exception as exc:
                    elapsed_step = time.monotonic() - step_llm_start
                    if ContextBudgetManager.is_timeout_exception(exc):
                        base_to = TimeoutError(f"LLM call timed out after {int(step_cap)}s")
                        step_error = enrich_step_error_with_thinking_guidance(
                            harness, base_to, elapsed_seconds=elapsed_step
                        )
                        has_retry_budget = deadline is None or (deadline - time.monotonic()) >= 60.0
                        if in_step_retries < allowed_timeout_retries and has_retry_budget:
                            in_step_retries += 1
                            logger.warning(
                                f"[UnifiedAgentLoop] Timeout on turn {turns} step {total_steps}; retrying once."
                            )
                            continue
                        logger.error(f"[UnifiedAgentLoop] {step_error}")
                        break
                    step_error = enrich_step_error_with_thinking_guidance(harness, exc, elapsed_seconds=elapsed_step)
                    err_str = str(exc).lower()
                    if (
                        "maximum context length" in err_str
                        or "context_length_exceeded" in err_str
                        or "too many tokens" in err_str
                    ) and in_step_retries < MAX_IN_STEP_RETRIES:
                        in_step_retries += 1
                        logger.warning(
                            f"[UnifiedAgentLoop] Context overflow on turn {turns}; invoking emergency compaction."
                        )
                        msgs_for_step = repair_message_history(
                            harness.compactor.emergency_compact(msgs_for_step, domain_profile=harness.domain_profile)
                        )
                        active_surface.replace_non_system_messages(msgs_for_step, event_type="compaction/summary")
                        continue
                    sandbox_retry = apply_sandbox_tool_block_retry_guidance(msgs_for_step, exc, in_step_retries)
                    if sandbox_retry is True:
                        in_step_retries += 1
                        logger.warning(
                            f"[UnifiedAgentLoop] Sandbox tool block on turn {turns} step {total_steps}: {exc}"
                        )
                        continue
                    if sandbox_retry is False:
                        logger.error(f"[UnifiedAgentLoop] Repeated sandbox tool block on turn {turns}: {exc}")
                        break
                    if harness._is_transient_error(exc) and in_step_retries < MAX_IN_STEP_RETRIES:
                        in_step_retries += 1
                        backoff = min(2.0**in_step_retries, 10.0)
                        logger.warning(
                            f"[UnifiedAgentLoop] Transient error on turn {turns} step {total_steps} "
                            f"({exc}). In-step retry {in_step_retries}/{MAX_IN_STEP_RETRIES} in {backoff:.1f}s."
                        )
                        await _retry_sleep(backoff)
                    else:
                        logger.error(f"[UnifiedAgentLoop] Fatal error on turn {turns}: {exc}")
                        break

            if (step_error is not None or response is None) and not harness._fallback_used:
                if harness._try_fallback_swap(stage_name, step_error, active_tools=active_tools):
                    msgs_for_fb = repair_message_history(active_surface.derive_messages(include_system=False))
                    sys_prompt_for_llm = (
                        harness._surface_node_0 if harness._surface_node_0 is not None else system_prompt
                    )
                    step_error = None
                    fb_cap = ContextBudgetManager.clamp_step_timeout(effective_timeout, deadline)
                    try:
                        async with ContextBudgetManager.acquire_optional_transport_slot(harness.llm_client):
                            fb_cap = ContextBudgetManager.clamp_step_timeout(effective_timeout, deadline)
                            async with asyncio.timeout(fb_cap):
                                response = await harness._invoke_llm_step(
                                    copy.deepcopy(msgs_for_fb),
                                    active_tools,
                                    sys_prompt_for_llm,
                                )
                    except TimeoutError:
                        step_error = TimeoutError(f"Fallback LLM call timed out after {fb_cap:.2f}s")
                        response = None
                    except Exception as fb_exc:
                        step_error = fb_exc
                        response = None

            if step_error is not None or response is None:
                await emit_lifecycle_hook_safe(
                    PluginHook.ON_LLM_ERROR,
                    stage_name=stage_name,
                    turn=turns,
                    error=str(step_error or "empty_response"),
                )
            else:
                await emit_lifecycle_hook_safe(
                    PluginHook.POST_LLM_CALL, stage_name=stage_name, turn=turns, response=response
                )
            return response, step_error, total_steps
        finally:
            harness._next_turn_tool_choice = None

    @staticmethod
    def evaluate_anti_slop_retry(*args: Any, **kwargs: Any) -> Tuple[bool, str, bool]:
        return TurnResponseGuards.evaluate_anti_slop_retry(*args, **kwargs)

    @staticmethod
    async def handle_no_tool_calls_turn(*args: Any, **kwargs: Any) -> Tuple[str, str, Optional[str], int, bool, int]:
        return await TurnResponseGuards.handle_no_tool_calls_turn(*args, **kwargs)

    @staticmethod
    def _try_grant_mandatory_grace_turn(
        harness: Any,
        ctx: LoopRunState,
        stage_name: str,
        deadline: float,
        grace_submission_used: bool,
    ) -> bool:
        return apply_mandatory_grace_turn(
            harness, ctx, stage_name, deadline, grace_submission_used, ContextBudgetManager.prepare_mandatory_grace_turn
        )

    @staticmethod
    def _cleanup_loop_exit(
        harness: Any,
        ctx: LoopRunState,
        liveness_watchdog: TurnLivenessWatchdog,
        touched_thinking_snapshots: Dict[int, Tuple[Any, Dict[str, Any]]],
        tool_session_token: Any,
        state: Optional[Any],
        wd_token: Optional[Any] = None,
    ) -> bool:
        return cleanup_turn_loop_exit(
            harness,
            liveness_watchdog,
            touched_thinking_snapshots,
            tool_session_token,
            state,
            wd_token,
        )

    @classmethod
    async def run_loop(
        cls,
        harness: Any,
        *,
        result_cls: Any,
        session: Optional[Any],
        system_prompt: Any,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_turns: Optional[int] = None,
        max_steps_per_turn: Optional[int] = None,
        stage_name: str = "general",
        timeout_seconds: Optional[float] = None,
        surface: Optional[SessionSurface] = None,
        steering_queue: Optional[Any] = None,
        max_turn_cost_usd: Optional[float] = None,
        max_turn_wall_clock_seconds: Optional[float] = None,
        max_parallel_tool_calls: Optional[int] = None,
        state: Optional[Any] = None,
        cycle_id: Optional[str] = None,
        enforce_mandatory_when_unequipped: bool = False,
        guard_context: Optional[Dict[str, Any]] = None,
        approval_callback: Optional[Callable[[str, str, Dict[str, Any]], Any]] = None,
        require_approval: Optional[bool] = None,
        response_schema: Optional[Dict[str, Any]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        tool_choice: Optional[Any] = None,
        on_text_delta: Optional[Callable[[str], Any]] = None,
        cancel_event: Optional[Any] = None,
    ) -> Any:
        """Execute the unified ReAct loop with decoupled Macro Turns and Micro Steps."""
        effective_timeout = timeout_seconds or harness.per_turn_timeout_seconds
        effective_turn_cost_limit = (
            (None if max_turn_cost_usd <= 0 else float(max_turn_cost_usd))
            if max_turn_cost_usd is not None
            else harness.max_turn_cost_usd
        )
        effective_wall_clock_limit = (
            (None if max_turn_wall_clock_seconds <= 0 else float(max_turn_wall_clock_seconds))
            if max_turn_wall_clock_seconds is not None
            else harness.max_turn_wall_clock_seconds
        )
        start_time = time.monotonic()

        ctx = init_loop_run_state(
            harness,
            session=session,
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            max_turns=max_turns,
            max_steps_per_turn=max_steps_per_turn,
            stage_name=stage_name,
            surface=surface,
            max_parallel_tool_calls=max_parallel_tool_calls,
            cycle_id=cycle_id,
            guard_context=guard_context,
            approval_callback=approval_callback,
            require_approval=require_approval,
            response_schema=response_schema,
            temperature=temperature,
            max_tokens=max_tokens,
            tool_choice=tool_choice,
            on_text_delta=on_text_delta,
            cancel_event=cancel_event,
            steering_queue=steering_queue,
        )
        if not getattr(harness, "_explicit_stall_warning", True) and harness.stall_guard is getattr(
            harness, "_default_stall_guard_ref", None
        ):
            base_warn = int(getattr(harness, "_default_stall_warning_threshold", harness.stall_guard.warning_threshold))
            harness.stall_guard.warning_threshold = min(base_warn, max(3, ctx.effective_max_turns - 2))
        ctx.loop_executor = ToolDispatchCoordinator.resolve_loop_executor(
            harness, session, ctx.prefetch_tools, ctx.target_symbol_ctx
        )
        if getattr(harness, "todo_state", None) is None:
            from monika.application.agent.harness.interactive_todo import TodoListState

            for ex_cand in (ctx.loop_executor, getattr(harness, "tool_executor", None)):
                ex_todos = getattr(ex_cand, "todo_state", None) if ex_cand is not None else None
                if isinstance(ex_todos, TodoListState):
                    harness.todo_state = ex_todos
                    break
        loop_budget = ContextBudgetManager.compute_loop_deadline_budget(
            effective_timeout, effective_wall_clock_limit, ctx.effective_max_turns
        )
        deadline = start_time + loop_budget
        wall_clock_mgr = (
            WallClockBudgetManager(budget_seconds=effective_wall_clock_limit, clock=time.monotonic)
            if effective_wall_clock_limit is not None
            else None
        )
        if wall_clock_mgr is not None:
            wall_clock_mgr.start_time = start_time
        grace_submission_used = False
        tool_session_token = bind_tool_session_id(ctx.raw_sess_id)
        streamed_already = False
        total_input_tokens = total_output_tokens = total_thinking_tokens = total_cached_tokens = 0
        error_msg: Optional[str] = None
        length_truncated = phase2_schema_synthesized = loop_completed_cleanly = False
        termination_reason = "completed"
        turn_cost_dec = Decimal("0.000000")
        turn_cost_usd = 0.0
        empty_attempts = emergency_recovery_turns_used = repetition_strikes = 0
        caller_temperature = temperature
        empty_recovery_temp_override: Optional[float] = None
        empty_recovery_prune_tools = False
        touched_thinking_snapshots: Dict[int, Tuple[Any, Dict[str, Any]]] = {}
        base_thinking_level = StreamRelay.get_client_str_attr(
            harness.llm_client, "thinking_level", default="none"
        ).lower()
        entry_model_id = StreamRelay.get_client_str_attr(harness.llm_client, "model_name", "model", default="")
        entry_prov_name = StreamRelay.get_client_str_attr(harness.llm_client, "provider_name", "provider", default="")
        is_currently_free_tier = ContextBudgetManager.resolve_is_free_tier(harness.llm_client)

        if harness.domain_profile in ("coding", "cua", "general", "chat") or any(
            kw in stage_name.lower() for kw in ("code", "coding", "cua", "general", "chat", "fix", "patch", "build")
        ):
            try:
                await harness.physical_deliverable_gate.capture_git_snapshot_async()
            except Exception as snap_err:
                logger.debug(f"[UnifiedAgentLoop] Async git snapshot capture skipped: {snap_err}")

        if state is not None and hasattr(state, "mark_running"):
            state.mark_running()

        liveness_watchdog, wd_token = start_turn_liveness_watchdog(
            harness,
            turn_id=ctx.raw_sess_id,
            effective_timeout=effective_timeout,
            base_thinking_level=base_thinking_level,
            is_free_tier=is_currently_free_tier,
            provider_name=entry_prov_name,
            cancel_event=cancel_event,
        )

        opened_journal_turn_id: Optional[str] = None
        try:
            await emit_lifecycle_hook_safe(
                PluginHook.ON_SESSION_START, session_id=ctx.raw_sess_id, stage_name=stage_name
            )
            while ctx.turns < ctx.effective_max_turns and ctx.total_steps < ctx.max_total_steps:
                if opened_journal_turn_id is not None and getattr(harness, "journal", None) is not None:
                    harness.journal.record_turn_completed(
                        opened_journal_turn_id, ctx.raw_sess_id, ctx.turns, success=(error_msg is None)
                    )
                    opened_journal_turn_id = None
                liveness_watchdog.record_activity(f"turn_{ctx.turns}_step_{ctx.total_steps}")
                if harness._is_cancel_requested(cancel_event):
                    termination_reason, error_msg = "cancelled", "Execution cancelled by cancel_event."
                    break
                now_mono = time.monotonic()
                ContextBudgetManager.maybe_inject_wall_clock_wrapup(harness, ctx, wall_clock_mgr, stage_name)
                budget_halt = ContextBudgetManager.check_turn_budget_limits(
                    now=now_mono,
                    start_time=start_time,
                    deadline=deadline,
                    effective_timeout=effective_timeout,
                    turns=ctx.turns,
                    effective_turn_cost_limit=effective_turn_cost_limit,
                    is_currently_free_tier=is_currently_free_tier,
                    turn_cost_usd=turn_cost_usd,
                    effective_wall_clock_limit=effective_wall_clock_limit,
                    stage_name=stage_name,
                    loop_budget=loop_budget,
                )
                grace_turn_tools: Optional[List[Dict[str, Any]]] = None
                step_timeout_for_turn = effective_timeout
                step_max_timeout_retries: Optional[int] = None
                if budget_halt is not None:
                    grace_plan = (
                        ContextBudgetManager.prepare_mandatory_grace_turn(harness, ctx, stage_name, deadline, now_mono)
                        if budget_halt[0] == "wall_clock_governor" and not grace_submission_used
                        else None
                    )
                    if grace_plan is None:
                        termination_reason, error_msg = budget_halt
                        break
                    grace_turn_tools, step_timeout_for_turn, _ = grace_plan
                    grace_submission_used = True
                    step_max_timeout_retries = 0

                ctx.turns += 1
                turn_prefix = getattr(ctx, "turn_run_id", "") or ctx.raw_sess_id
                ctx.turn_state.turn_id = f"{turn_prefix}:turn_{ctx.turns}"
                if getattr(harness, "journal", None) is not None:
                    harness.journal.record_turn_started(
                        ctx.turn_state.turn_id,
                        ctx.raw_sess_id,
                        ctx.turns,
                        user_prompt=getattr(ctx.turn_state, "user_prompt", ""),
                    )
                    opened_journal_turn_id = ctx.turn_state.turn_id
                ctx.active_surface.append_event(
                    event_type="turn/start", metadata={"turn": ctx.turns, "stage": stage_name}
                )
                harness._drain_steering_directives(ctx.active_surface, steering_queue)
                current_messages = await ContextBudgetManager.maybe_proactively_compact_surface(
                    harness, ctx, system_prompt
                )

                harness._apply_turn_thinking_budget(
                    turns=ctx.turns,
                    called_tools=ctx.called_tools | ctx.prefetch_tools,
                    base_thinking_level=base_thinking_level,
                    escalation_steps=ctx.escalation_steps,
                    touched_snapshots=touched_thinking_snapshots,
                )
                refresh_turn_watchdog_stall(
                    harness,
                    liveness_watchdog,
                    entry_prov_name=entry_prov_name,
                    base_thinking_level=base_thinking_level,
                    effective_timeout=effective_timeout,
                )
                if grace_turn_tools is None:
                    grace_turn_tools, step_timeout_for_turn = resolve_wrapup_turn_overrides(
                        harness, ctx, wall_clock_mgr, stage_name, step_timeout_for_turn, touched_thinking_snapshots
                    )
                harness._active_temperature = (
                    empty_recovery_temp_override if empty_recovery_temp_override is not None else caller_temperature
                )
                turn_tools = (
                    grace_turn_tools
                    if grace_turn_tools is not None
                    else (
                        harness._prune_tools_for_recovery(ctx.active_tools, stage_name=stage_name)
                        if empty_recovery_prune_tools and ctx.active_tools
                        else ctx.active_tools
                    )
                )
                response, step_error, ctx.total_steps = await harness._execute_llm_turn_with_retries(
                    active_surface=ctx.active_surface,
                    current_messages=current_messages,
                    active_tools=turn_tools,
                    system_prompt=system_prompt,
                    turns=ctx.turns,
                    total_steps=ctx.total_steps,
                    effective_timeout=step_timeout_for_turn,
                    stage_name=stage_name,
                    phase_latencies=ctx.phase_latencies,
                    deadline=deadline,
                    max_timeout_retries=step_max_timeout_retries,
                )
                if step_error is not None or response is None:
                    termination_reason = "step_error"
                    error_msg = f"LLM generation failed on turn {ctx.turns} step {ctx.total_steps}: {step_error}"
                    break

                try:
                    tool_calls, extracted_text, stop_reason, in_tok, out_tok, think_tok, cached_tok = (
                        harness._normalize_llm_response(response)
                    )
                except ValueError as val_err:
                    termination_reason, error_msg = "malformed_response", str(val_err)
                    logger.error(f"[UnifiedAgentLoop] Malformed LLM response on turn {ctx.turns}: {val_err}")
                    break

                total_input_tokens += in_tok
                total_output_tokens += out_tok
                total_thinking_tokens += think_tok
                total_cached_tokens += cached_tok

                if (stop_reason or "").strip().lower() in ("error", "failed", "provider_error"):
                    termination_reason = "provider_error"
                    error_msg = extracted_text or f"Provider returned terminal error stop_reason={stop_reason!r}"
                    logger.error(
                        f"[UnifiedAgentLoop] Failing closed on provider error stop_reason={stop_reason!r}: {error_msg}"
                    )
                    break

                from monika.core.analytics.pricing import is_free_tier

                model_id = StreamRelay.get_client_str_attr(harness.llm_client, "model_name", "model", default="")
                step_prov = StreamRelay.get_client_str_attr(harness.llm_client, "provider_name", "provider", default="")
                resp_is_paid = getattr(response, "is_paid", None)
                if resp_is_paid is True:
                    is_currently_free_tier = False
                elif resp_is_paid is False:
                    is_currently_free_tier = is_free_tier(
                        model_id or entry_model_id,
                        provider=step_prov or entry_prov_name,
                        is_direct_free_tier=True,
                    )

                step_cost_dec = ContextBudgetManager.compute_step_cost_decimal(model_id, in_tok, out_tok, cached_tok)
                if not is_currently_free_tier:
                    turn_cost_dec += step_cost_dec
                    turn_cost_usd = float(turn_cost_dec)

                guard_verdict = TurnResponseGuards.handle_post_response_guards(
                    harness=harness,
                    ctx=ctx,
                    tool_calls=tool_calls,
                    extracted_text=extracted_text,
                    stop_reason=stop_reason,
                    out_tok=out_tok,
                    model_id=model_id,
                    step_cost_dec=step_cost_dec,
                    caller_temperature=caller_temperature,
                    empty_attempts=empty_attempts,
                    empty_recovery_temp_override=empty_recovery_temp_override,
                    empty_recovery_prune_tools=empty_recovery_prune_tools,
                    repetition_strikes=repetition_strikes,
                    length_truncated=length_truncated,
                )
                tool_calls = guard_verdict.tool_calls
                empty_attempts = guard_verdict.empty_attempts
                empty_recovery_temp_override = guard_verdict.empty_recovery_temp_override
                empty_recovery_prune_tools = guard_verdict.empty_recovery_prune_tools
                repetition_strikes = guard_verdict.repetition_strikes
                length_truncated = guard_verdict.length_truncated
                if guard_verdict.action == "break":
                    termination_reason, error_msg = guard_verdict.termination_reason, guard_verdict.error_msg
                    break
                if guard_verdict.action == "continue":
                    continue

                StreamRelay.append_assistant_turn_message(ctx.active_surface, response, extracted_text, tool_calls)

                if not tool_calls:
                    (
                        synth_cont,
                        extracted_text,
                        ctx.final_text,
                        phase2_schema_synthesized,
                        s_in,
                        s_out,
                        s_think,
                        s_cache,
                    ) = await StreamRelay.synthesize_phase2_schema_if_needed(
                        harness=harness,
                        active_surface=ctx.active_surface,
                        active_tools=ctx.active_tools,
                        system_prompt=system_prompt,
                        extracted_text=extracted_text,
                        final_text=ctx.final_text,
                        turns=ctx.turns,
                        total_steps=ctx.total_steps,
                        effective_max_turns=ctx.effective_max_turns,
                        effective_timeout=ContextBudgetManager.clamp_step_timeout(effective_timeout, deadline),
                        phase2_schema_synthesized=phase2_schema_synthesized,
                    )
                    total_input_tokens += s_in
                    total_output_tokens += s_out
                    total_thinking_tokens += s_think
                    total_cached_tokens += s_cache
                    if synth_cont:
                        continue

                    if extracted_text and len(extracted_text.strip()) >= 80:
                        ctx.last_substantive_draft = extracted_text
                    if (
                        wall_clock_mgr is not None
                        and wall_clock_mgr.is_expired
                        and ctx.tool_calls_made > 0
                        and extracted_text
                        and len(extracted_text.strip()) >= 80
                        and harness.get_mandatory_tool_for_stage(stage_name) is None
                    ):
                        logger.info(
                            f"[UnifiedAgentLoop] Turn {ctx.turns}: finalizing substantive response on expired wall-clock budget."
                        )
                        ctx.final_text = extracted_text
                        loop_completed_cleanly = True
                        termination_reason = "completed"
                        ctx.active_surface.append_event(
                            event_type="turn/end",
                            metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "completed_on_budget"},
                        )
                        break

                    (
                        action,
                        ctx.final_text,
                        audit_err,
                        ctx.effective_max_turns,
                        ctx.slop_retry_done,
                        emergency_recovery_turns_used,
                    ) = await harness._handle_no_tool_calls_turn(
                        active_surface=ctx.active_surface,
                        active_tools=ctx.active_tools,
                        stage_name=stage_name,
                        enforce_mandatory_when_unequipped=enforce_mandatory_when_unequipped,
                        extracted_text=extracted_text or "",
                        final_text=ctx.final_text,
                        turns=ctx.turns,
                        total_steps=ctx.total_steps,
                        effective_max_turns=ctx.effective_max_turns,
                        called_tools=ctx.called_tools,
                        unpersisted_validation_failures=ctx.unpersisted_validation_failures,
                        turn_state=ctx.turn_state,
                        tool_calls_made=ctx.tool_calls_made,
                        slop_retry_done=ctx.slop_retry_done,
                        emergency_recovery_turns_used=emergency_recovery_turns_used,
                    )
                    if audit_err is not None:
                        if cls._try_grant_mandatory_grace_turn(
                            harness, ctx, stage_name, deadline, grace_submission_used
                        ):
                            grace_submission_used = True
                            error_msg = None
                            termination_reason = "completed"
                            continue
                        error_msg = audit_err
                        termination_reason = "stop_gate_failed"
                    if action == "continue":
                        continue
                    if audit_err is None:
                        loop_completed_cleanly = True
                        termination_reason = "completed"
                    break

                if length_truncated and tool_calls:
                    for tc in tool_calls:
                        ctx.active_surface.append_event(
                            event_type="tool/result",
                            message={
                                "role": "tool",
                                "tool_call_id": tc["id"],
                                "content": json.dumps(
                                    {
                                        "status": "refused_truncated_response",
                                        "error": "Tool call truncated at max_tokens limit; retry with smaller arguments.",
                                    }
                                ),
                            },
                            surface_op="append",
                        )
                    ctx.active_surface.append_event(
                        event_type="turn/end",
                        metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "truncated_tool_refused"},
                    )
                    await ctx.active_surface.flush_nonfatal(index_in_db=(session is not None))
                    continue

                batch_res = await ToolDispatchCoordinator.dispatch_tool_batch(harness, ctx, tool_calls, extracted_text)
                if batch_res.action == "break":
                    error_msg = batch_res.error_msg
                    termination_reason = batch_res.termination_reason
                    loop_completed_cleanly = batch_res.loop_completed_cleanly
                    break
                TurnResponseGuards.maybe_inject_final_turn_wrapup(harness, ctx)
                if cls._try_grant_mandatory_grace_turn(harness, ctx, stage_name, deadline, grace_submission_used):
                    grace_submission_used = True
                await ctx.active_surface.flush_nonfatal(index_in_db=(session is not None))
                if batch_res.action == "continue":
                    continue

            (
                termination_reason,
                error_msg,
                fs_in,
                fs_out,
                fs_think,
                fs_cache,
            ) = await TurnResponseGuards.finalize_post_loop_response(
                harness=harness,
                ctx=ctx,
                stage_name=stage_name,
                system_prompt=system_prompt,
                effective_timeout=effective_timeout,
                deadline=deadline,
                loop_completed_cleanly=loop_completed_cleanly,
                termination_reason=termination_reason,
                error_msg=error_msg,
            )
            total_input_tokens += fs_in
            total_output_tokens += fs_out
            total_thinking_tokens += fs_think
            total_cached_tokens += fs_cache
            if opened_journal_turn_id is not None and getattr(harness, "journal", None) is not None:
                harness.journal.record_turn_completed(
                    opened_journal_turn_id, ctx.raw_sess_id, ctx.turns, success=(error_msg is None)
                )
                opened_journal_turn_id = None
            await ctx.active_surface.flush_nonfatal(index_in_db=(session is not None))
        except asyncio.CancelledError:
            logger.warning(f"[UnifiedAgentLoop] Turn loop cancelled on turn {ctx.turns}.")
            termination_reason, error_msg = "cancelled", "Execution cancelled."
            if getattr(harness, "journal", None) is not None:
                err_turn_id = opened_journal_turn_id or ctx.turn_state.turn_id
                harness.journal.record_turn_interrupted(err_turn_id, ctx.raw_sess_id, "cancelled")
                if ctx.interrupted_tools:
                    harness.journal.mark_broker_reconciliation_required(
                        ctx.raw_sess_id,
                        f"Cancelled mid-flight with financial tool(s): {[t.get('name') for t in ctx.interrupted_tools]}",
                    )
            raise
        finally:
            await emit_lifecycle_hook_safe(
                PluginHook.ON_SESSION_END,
                session_id=ctx.raw_sess_id,
                stage_name=stage_name,
                termination_reason=termination_reason,
                turns=ctx.turns,
            )
            streamed_already = cls._cleanup_loop_exit(
                harness,
                ctx,
                liveness_watchdog,
                touched_thinking_snapshots,
                tool_session_token,
                state,
                wd_token=wd_token,
            )
            if ctx.interrupted_tools and harness.order_reconciler is not None:
                try:
                    logger.info("[UnifiedAgentLoop] Invoking broker reconciliation following in-flight interruption.")
                    if hasattr(harness.order_reconciler, "reconcile_once"):
                        await harness.order_reconciler.reconcile_once()
                except Exception as rec_err:
                    logger.critical(f"[UnifiedAgentLoop] Emergency broker reconciliation failed: {rec_err}")

        return await TurnResponseGuards.emit_and_build_turn_result(
            result_cls=result_cls,
            harness=harness,
            session=session,
            stage_name=stage_name,
            ctx=ctx,
            state=state,
            total_input_tokens=total_input_tokens,
            total_output_tokens=total_output_tokens,
            total_thinking_tokens=total_thinking_tokens,
            total_cached_tokens=total_cached_tokens,
            turn_cost_usd=turn_cost_usd,
            error_msg=error_msg,
            length_truncated=length_truncated,
            termination_reason=termination_reason,
            streamed_already=streamed_already,
            on_text_delta=on_text_delta,
        )


__all__ = ["MAX_IN_STEP_RETRIES", "TurnRunner", "init_loop_run_state"]
