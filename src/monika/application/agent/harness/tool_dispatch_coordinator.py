# ==============================================================================
# Package: monika.application.agent.harness
# File: tool_dispatch_coordinator.py
# ==============================================================================

"""
Tool Dispatch Coordinator, Safety Fortress Integration, & Batch Scheduling.
Coordinates intra-batch read-after-write dependency barriers, SafetyFortress gates,
financial-shielded tool execution via ToolShieldExecutor, outcome projection via
ToolOutcomeProcessor, and OrderedToolScheduler batch dispatch with anti-orphan recovery.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import hashlib
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from monika.application.agent.harness.harness_state import LoopRunState
from monika.application.agent.harness.post_edit_diagnostics import execute_batch_with_post_edit
from monika.application.agent.harness.stream_relay import StreamRelay
from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor
from monika.application.agent.harness.tool_safety_policy import ToolSafetyPolicy
from monika.application.agent.harness.tool_scheduler import (
    OrderedToolScheduler,
    PlannedToolCall,
    ToolCallOutcome,
    ToolCallRecovery,
)
from monika.application.agent.harness.tool_shield_executor import ToolShieldExecutor
from monika.application.agent.harness.turn_tool_guards import (
    check_broker_reconciliation_lock,
    check_observed_state_write,
    emit_pre_tool_call_hook,
    invoke_tool_family_quota_check,
)
from monika.application.analysis.tools.tool_guardrails import TERMINAL_ACTION_TOOLS
from monika.core.security.log_redactor import redact_sensitive_text

logger = logging.getLogger("Monika.Application.Agent.ToolDispatchCoordinator")


def _error_outcome(
    call_id: str,
    tool_name: str,
    payload: Dict[str, Any],
    error_code: str,
) -> ToolCallOutcome:
    return ToolCallOutcome(
        call_id=call_id,
        name=tool_name,
        content=json.dumps(payload),
        is_error=True,
        error_code=error_code,
    )


@dataclass
class ToolBatchDispatchResult:
    """Outcome of dispatching a tool-call batch through OrderedToolScheduler."""

    action: str  # "next" | "continue" | "break"
    error_msg: Optional[str]
    termination_reason: str
    loop_completed_cleanly: bool


class ToolDispatchCoordinator:
    """Coordinates planned tool validation, shielding, batching, and outcome updates."""

    @staticmethod
    def get_mandatory_tool_for_stage(stage_name: str) -> Optional[str]:
        """Return mandatory submission tool for trading analysis stages."""
        s = (stage_name or "").lower()
        if s.startswith("per_asset_") or "stage_2" in s or "stage2" in s:
            return "submit_asset_analysis"
        if "fundamental" in s or "stage_1" in s or "stage1" in s:
            return "submit_fundamental_brief"
        return None

    @classmethod
    def is_mandatory_stage_tool(cls, tool_name: str, stage_name: str) -> bool:
        """Return True if tool_name is the mandatory submission tool for the active stage."""
        from monika.core.primitives.constants import TERMINAL_SUBMISSION_TOOLS

        mandatory = cls.get_mandatory_tool_for_stage(stage_name)
        if mandatory:
            return tool_name == mandatory
        return tool_name in TERMINAL_SUBMISSION_TOOLS

    @staticmethod
    def is_read_only_planned_call(call: PlannedToolCall) -> bool:
        """Classify read-only data calls using canonical DATA_READ_TOOLS and concurrency-safety metadata."""
        from monika.application.analysis.tools.tool_guardrails import DATA_READ_TOOLS

        return bool(call.is_concurrency_safe or call.name in DATA_READ_TOOLS)

    @staticmethod
    def is_tool_concurrency_safe(tool_executor: Any, tool_name: str) -> bool:
        """Determine if a tool call is safe to run concurrently via fail-closed ToolBatchPlanner."""
        from monika.application.agent.harness.tool_batch_planner import ToolBatchPlanner

        if tool_executor is not None:
            reg = getattr(tool_executor, "registry", None) or getattr(tool_executor, "_registry", None)
        else:
            reg = None
        return ToolBatchPlanner(registry=reg).is_parallel_safe(tool_name)

    @staticmethod
    def detect_intra_batch_dependencies(planned_calls: List[PlannedToolCall]) -> List[PlannedToolCall]:
        """Demote read/write calls sharing a mutated resource to sequential barriers."""
        written_resources: Set[str] = set()
        resolved: List[PlannedToolCall] = []
        for call in planned_calls:
            args = call.arguments if isinstance(call.arguments, dict) else {}
            target_res = (
                str(args.get("file_path") or args.get("path") or args.get("symbol") or args.get("ticket") or "")
                .strip()
                .lower()
            )
            is_safe = call.is_concurrency_safe
            if target_res:
                if target_res in written_resources:
                    is_safe = False
                if not call.is_concurrency_safe:
                    written_resources.add(target_res)
            resolved.append(
                PlannedToolCall(
                    call_id=call.call_id,
                    name=call.name,
                    arguments=call.arguments,
                    is_concurrency_safe=is_safe,
                )
            )
        return resolved

    @staticmethod
    def compute_tool_signature(tool_name: str, arguments: Any) -> str:
        """Compute deterministic MD5 signature for a tool call and its arguments."""
        try:
            args_str = json.dumps(arguments or {}, sort_keys=True, default=str)
        except Exception:
            args_str = str(arguments)
        digest = hashlib.md5(f"{tool_name}:{args_str}".encode("utf-8")).hexdigest()
        return f"{tool_name}:{digest}"

    @staticmethod
    def resolve_loop_executor(
        harness: Any,
        session: Optional[Any],
        prefetch_tools: Set[str],
        target_symbol_ctx: Optional[str],
    ) -> Any:
        """Return active tool executor or instantiate a per-run ToolExecutor bound to `session`."""
        loop_executor = harness.tool_executor
        if loop_executor is None and session is not None:
            from monika.application.analysis.tools.tool_executor import ToolExecutor

            model_hint = StreamRelay.get_client_str_attr(harness.llm_client, "model_name", "model", default="") or None
            loop_executor = ToolExecutor(
                session,
                harness.settings,
                model_name=model_hint,
                prefetch_satisfied_tools=set(prefetch_tools) if prefetch_tools else None,
                symbol=target_symbol_ctx,
            )
            if getattr(harness, "verification_ledger", None) is not None:
                loop_executor.verification_ledger = harness.verification_ledger
        return loop_executor

    @staticmethod
    async def check_safety_fortress(
        harness: Any,
        call_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        effective_approval_cb: Optional[Callable[[str, str, Dict[str, Any]], Any]],
        effective_require_approval: Optional[bool],
        session_id: str,
        guard_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[ToolCallOutcome]:
        """Enforce hardline security blocklist, path safety, and fail-closed operator approval."""
        active_surface = getattr(harness, "_active_surface", None)
        surface_msgs = active_surface.derive_messages(include_system=True) if active_surface is not None else []
        eff_guard = dict(
            guard_context if guard_context is not None else (getattr(harness, "guard_context", None) or {})
        )
        if (getattr(harness, "guard_context", None) or {}).get("untrusted_content_ingested") is True or getattr(
            getattr(harness, "tool_executor", None), "untrusted_content_ingested", False
        ) is True:
            eff_guard["untrusted_content_ingested"] = True
        return await ToolSafetyPolicy.evaluate_fortress(
            call_id=call_id,
            tool_name=tool_name,
            arguments=arguments,
            effective_approval_cb=effective_approval_cb,
            effective_require_approval=effective_require_approval,
            session_id=session_id,
            guard_context=eff_guard,
            task_role=harness.task_role,
            domain_profile=harness.domain_profile,
            resolve_tool_category_fn=harness._resolve_registered_tool_category,
            surface_messages=surface_msgs,
        )

    @staticmethod
    async def execute_tool_with_financial_shield(
        harness: Any,
        call_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        session: Optional[Any] = None,
        interrupted_tracker: Optional[List[Dict[str, Any]]] = None,
        loop_executor: Optional[Any] = None,
    ) -> ToolCallOutcome:
        return await ToolShieldExecutor.execute_tool_with_financial_shield(
            harness,
            call_id,
            tool_name,
            arguments,
            session=session,
            interrupted_tracker=interrupted_tracker,
            loop_executor=loop_executor,
        )

    @staticmethod
    def record_tool_success_side_effects(
        harness: Any,
        outcome: ToolCallOutcome,
        call: PlannedToolCall,
        turn_state: Any,
        seen_signatures: Set[str],
        signature_counts: Dict[str, int],
        sig: str,
        call_count: int,
        repeat_suppress_threshold: int,
    ) -> ToolCallOutcome:
        return ToolShieldExecutor.record_tool_success_side_effects(
            harness,
            outcome,
            call,
            turn_state,
            seen_signatures,
            signature_counts,
            sig,
            call_count,
            repeat_suppress_threshold,
        )

    @staticmethod
    def process_and_append_tool_outcomes(
        harness: Any,
        *,
        outcomes: List[ToolCallOutcome],
        active_surface: Any,
        active_tools: List[Dict[str, Any]],
        active_tool_name_set: Set[str],
        dynamic_tool_schemas: Dict[str, Dict[str, Any]],
        dynamic_promoted_lru: deque[str],
        called_tools: Set[str],
        unpersisted_validation_failures: Set[str],
        mandatory_tool: Optional[str],
        turns: int,
        call_args_by_id: Dict[str, Any],
        max_tool_result_chars: int,
        tool_calls_made: int,
        escalation_steps: int,
        turn_state: Optional[Any] = None,
        merged_guard_ctx: Optional[Dict[str, Any]] = None,
        loop_executor: Optional[Any] = None,
    ) -> Tuple[int, int]:
        return ToolOutcomeProcessor.process_and_append_tool_outcomes(
            harness,
            outcomes=outcomes,
            active_surface=active_surface,
            active_tools=active_tools,
            active_tool_name_set=active_tool_name_set,
            dynamic_tool_schemas=dynamic_tool_schemas,
            dynamic_promoted_lru=dynamic_promoted_lru,
            called_tools=called_tools,
            unpersisted_validation_failures=unpersisted_validation_failures,
            mandatory_tool=mandatory_tool,
            turns=turns,
            call_args_by_id=call_args_by_id,
            max_tool_result_chars=max_tool_result_chars,
            tool_calls_made=tool_calls_made,
            escalation_steps=escalation_steps,
            turn_state=turn_state,
            merged_guard_ctx=merged_guard_ctx,
            loop_executor=loop_executor,
        )

    @staticmethod
    def _record_batch_or_immediate_denial(
        harness: Any,
        tool_name: str,
        deferred_batch_denials: Optional[List[str]],
    ) -> None:
        if deferred_batch_denials is not None:
            deferred_batch_denials.append(tool_name)
        else:
            harness.guardrail_controller.record_denial()

    @staticmethod
    async def execute_planned_tool_call(
        harness: Any,
        call: PlannedToolCall,
        recovery: ToolCallRecovery,
        session: Optional[Any],
        turns: int,
        effective_max_turns: int,
        effective_approval_cb: Optional[Callable[[str, str, Dict[str, Any]], Any]],
        effective_require_approval: Optional[bool],
        raw_sess_id: str,
        called_tools: Set[str],
        prefetch_tools: Set[str],
        unpersisted_validation_failures: Set[str],
        merged_guard_ctx: Dict[str, Any],
        seen_signatures: Set[str],
        signature_counts: Dict[str, int],
        repeat_suppress_threshold: int,
        turn_state: Any,
        interrupted_tools: List[Dict[str, Any]],
        dynamic_tool_schemas: Optional[Dict[str, Dict[str, Any]]] = None,
        assistant_text: str = "",
        target_symbol: Optional[str] = None,
        loop_executor: Optional[Any] = None,
        deferred_read_errors: Optional[List[str]] = None,
        deferred_batch_denials: Optional[List[str]] = None,
    ) -> ToolCallOutcome:
        """Validate, safety-check, execute, and record outcomes for a single PlannedToolCall."""
        stage_ctx = str(merged_guard_ctx.get("stage_name", "general"))
        if isinstance(call.arguments, dict) and "__parse_error__" in call.arguments:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            if harness._is_mandatory_stage_tool(call.name, stage_ctx):
                unpersisted_validation_failures.add(call.name)
            else:
                ToolDispatchCoordinator._record_batch_or_immediate_denial(harness, call.name, deferred_batch_denials)
            return _error_outcome(
                call.call_id,
                call.name,
                {
                    "status": "invalid_tool_arguments",
                    "error": f"Malformed JSON arguments for '{call.name}': {call.arguments.get('__parse_error__')}",
                },
                "INVALID_TOOL_ARGS",
            )

        args_dict = call.arguments if isinstance(call.arguments, dict) else {}
        safety_block = await harness._check_safety_fortress(
            call_id=call.call_id,
            tool_name=call.name,
            arguments=args_dict,
            effective_approval_cb=effective_approval_cb,
            effective_require_approval=effective_require_approval,
            session_id=raw_sess_id,
            guard_context=merged_guard_ctx,
        )
        if safety_block is not None:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            ToolDispatchCoordinator._record_batch_or_immediate_denial(harness, call.name, deferred_batch_denials)
            return safety_block

        sig = harness.compute_tool_signature(call.name, call.arguments)
        call_count = signature_counts.get(sig, 0) + 1
        effective_repeat_threshold = (
            max(repeat_suppress_threshold, 4) if call.name in TERMINAL_ACTION_TOOLS else repeat_suppress_threshold
        )
        if call_count >= effective_repeat_threshold and sig in seen_signatures:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content=json.dumps(
                    {
                        "status": "already_executed",
                        "notice": f"Tool '{call.name}' with identical parameters was already executed in this session (anti-oscillation).",
                    }
                ),
                is_error=False,
            )

        rationale_txt = str(args_dict.get("rationale") or args_dict.get("ssvp_rationale") or "").lower()
        has_ssvp = any(kw in rationale_txt for kw in ("cds", "ssvp", "contradiction", "insufficient evidence"))
        if (
            turns == 1
            and call.name == "submit_asset_analysis"
            and str(args_dict.get("decision", "")).lower() == "wait"
            and not called_tools
            and not prefetch_tools
            and not has_ssvp
            and turns < effective_max_turns
        ):
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content=json.dumps(
                    {
                        "status": "anti_laziness_nudge",
                        "notice": "Call at least one analysis/data tool before concluding WAIT.",
                    }
                ),
                is_error=True,
            )

        guard_verdict = harness.guardrail_controller.validate_tool_call(call.name, args_dict, context=merged_guard_ctx)
        if not guard_verdict.allowed:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            if guard_verdict.guard_name == "AntiOscillationGuard":
                return ToolCallOutcome(
                    call_id=call.call_id,
                    name=call.name,
                    content=json.dumps(
                        {
                            "status": "already_executed",
                            "guard": guard_verdict.guard_name,
                            "notice": guard_verdict.reason,
                        }
                    ),
                    is_error=False,
                )
            if guard_verdict.action in ("reject", "nudge"):
                if harness._is_mandatory_stage_tool(call.name, stage_ctx):
                    unpersisted_validation_failures.add(call.name)
                elif guard_verdict.guard_name != "DenialCircuitBreakerGuard":
                    ToolDispatchCoordinator._record_batch_or_immediate_denial(
                        harness, call.name, deferred_batch_denials
                    )
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content=json.dumps(
                    {
                        "status": f"guardrail_{guard_verdict.action}",
                        "guard": guard_verdict.guard_name,
                        "error": guard_verdict.reason,
                        "suggested_fix": guard_verdict.suggested_fix,
                    }
                ),
                is_error=guard_verdict.action in ("reject", "nudge"),
                error_code="GUARDRAIL_BLOCKED",
            )

        if hasattr(harness.compactor, "check_tool_family_quota"):
            try:
                from monika.core.security.tool_classification import format_scoped_tool_call

                scoped_history: List[str] = (
                    turn_state.metadata.setdefault("_scoped_family_calls", list(called_tools))
                    if hasattr(turn_state, "metadata") and isinstance(turn_state.metadata, dict)
                    else list(called_tools)
                )
                allowed_q, quota_warn = invoke_tool_family_quota_check(
                    harness.compactor,
                    call.name,
                    scoped_history,
                    tool_args=args_dict,
                )
                if not allowed_q:
                    recovery.mark_dispatched(call.call_id)
                    recovery.mark_completed(call.call_id)
                    return ToolCallOutcome(
                        call_id=call.call_id,
                        name=call.name,
                        content=json.dumps(
                            {"status": "quota_exceeded", "notice": quota_warn or f"Quota exceeded for {call.name}"}
                        ),
                        is_error=False,
                    )
                scoped_history.append(format_scoped_tool_call(call.name, args_dict))
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        active_exec = loop_executor if loop_executor is not None else harness.tool_executor
        schema_block = await ToolShieldExecutor.validate_schema_and_repair(
            harness,
            call,
            args_dict,
            active_exec,
            dynamic_tool_schemas,
            turns,
            stage_ctx,
            unpersisted_validation_failures,
            recovery,
            assistant_text,
            target_symbol,
            deferred_batch_denials=deferred_batch_denials,
        )
        if schema_block is not None:
            return schema_block

        obs_block = check_observed_state_write(
            getattr(harness, "fs_observation_gate", None),
            call.name,
            args_dict,
            stage_name=stage_ctx,
            session_id=raw_sess_id,
        )
        if obs_block is not None:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            ToolDispatchCoordinator._record_batch_or_immediate_denial(harness, call.name, deferred_batch_denials)
            return _error_outcome(call.call_id, call.name, obs_block, str(obs_block.get("code") or "FS_UNREAD"))

        journal = getattr(harness, "journal", None)
        recon_block = check_broker_reconciliation_lock(journal, call.name, raw_sess_id, stage_name=stage_ctx)
        if recon_block is not None:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            ToolDispatchCoordinator._record_batch_or_immediate_denial(harness, call.name, deferred_batch_denials)
            return _error_outcome(call.call_id, call.name, recon_block, "BROKER_RECONCILIATION_REQUIRED")

        if journal is not None:
            journal.record_tool_dispatched(turn_state.turn_id, raw_sess_id, call.call_id, call.name, args_dict)

        hook_block = await emit_pre_tool_call_hook(call.name, args_dict, stage_name=stage_ctx)
        if hook_block is not None:
            if journal is not None:
                journal.record_tool_completed(
                    turn_state.turn_id, raw_sess_id, call.call_id, call.name, True, hook_block
                )
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            ToolDispatchCoordinator._record_batch_or_immediate_denial(harness, call.name, deferred_batch_denials)
            return _error_outcome(call.call_id, call.name, hook_block, "PRE_TOOL_CALL_ABORT")

        recovery.mark_dispatched(call.call_id)
        outcome = await harness._execute_tool_with_financial_shield(
            call_id=call.call_id,
            tool_name=call.name,
            arguments=args_dict,
            session=session,
            interrupted_tracker=interrupted_tools,
            loop_executor=loop_executor,
        )
        if journal is not None:
            parsed_out: Any = outcome.content
            if outcome.content:
                try:
                    parsed_out = json.loads(outcome.content)
                except ValueError, TypeError:
                    parsed_out = outcome.content
            journal.record_tool_completed(
                turn_state.turn_id, raw_sess_id, call.call_id, call.name, outcome.is_error, parsed_out
            )
        if not outcome.is_error:
            outcome = harness._record_tool_success_side_effects(
                outcome=outcome,
                call=call,
                turn_state=turn_state,
                seen_signatures=seen_signatures,
                signature_counts=signature_counts,
                sig=sig,
                call_count=call_count,
                repeat_suppress_threshold=effective_repeat_threshold,
            )
        else:
            from monika.application.agent.harness._remediation_playbook import is_security_denial_outcome

            if harness._is_mandatory_stage_tool(call.name, stage_ctx):
                unpersisted_validation_failures.add(call.name)
            elif is_security_denial_outcome(outcome.error_code, outcome.content):
                ToolDispatchCoordinator._record_batch_or_immediate_denial(harness, call.name, deferred_batch_denials)
            else:
                if deferred_read_errors is not None and ToolDispatchCoordinator.is_read_only_planned_call(call):
                    deferred_read_errors.append(call.name)
                rec_trans = getattr(harness.guardrail_controller, "record_transient_error", None)
                if callable(rec_trans):
                    raw_tr = rec_trans(call.name, args_dict)
                    hint = raw_tr[1] if isinstance(raw_tr, tuple) and len(raw_tr) == 2 else None
                    if hint and isinstance(hint, str) and hint not in outcome.content:
                        outcome = ToolCallOutcome(
                            call_id=outcome.call_id,
                            name=outcome.name,
                            content=f"{hint}\n{outcome.content}",
                            is_error=outcome.is_error,
                            error_code=outcome.error_code,
                            additional_contexts=outcome.additional_contexts,
                            media_blocks=outcome.media_blocks,
                            presentation_card=outcome.presentation_card,
                        )
                elif deferred_read_errors is None or not ToolDispatchCoordinator.is_read_only_planned_call(call):
                    ToolDispatchCoordinator._record_batch_or_immediate_denial(
                        harness, call.name, deferred_batch_denials
                    )
        recovery.mark_completed(call.call_id)

        if outcome.presentation_card is None:
            try:
                from monika.application.analysis.tools.tool_presentation import (
                    build_presentation_card,
                    wrap_presentation_card,
                )

                card = build_presentation_card(call.name, args_dict, outcome.content)
                if card is not None:
                    outcome = ToolCallOutcome(
                        call_id=outcome.call_id,
                        name=outcome.name,
                        content=outcome.content,
                        is_error=outcome.is_error,
                        error_code=outcome.error_code,
                        additional_contexts=outcome.additional_contexts,
                        media_blocks=outcome.media_blocks,
                        presentation_card=wrap_presentation_card(card),
                    )
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        return outcome

    @classmethod
    async def dispatch_tool_batch(
        cls,
        harness: Any,
        ctx: LoopRunState,
        tool_calls: List[Dict[str, Any]],
        extracted_text: str,
    ) -> ToolBatchDispatchResult:
        """Dispatch a tool batch via OrderedToolScheduler, update guards, and handle mandatory completion."""
        if ctx.session is not None:
            try:
                from monika.application.bootstrap import resolve_port
                from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

                await resolve_port("agent_runtime_store", AgentRuntimeStorePort).emit_trading_event(
                    tx=ctx.session,
                    event_type="agent.turn.pre_execute",
                    payload={"turn_index": ctx.turns, "tool_calls": tool_calls},
                    correlation_id=ctx.cycle_id or "system",
                )
            except Exception as emit_err:
                logger.warning(f"[UnifiedAgentLoop] pre_execute event emit failed: {emit_err}")

        recovery = ToolCallRecovery()
        recovery.register_assistant_tool_calls(tool_calls)

        if harness._is_cancel_requested(ctx.cancel_event):
            ToolOutcomeProcessor.synthesize_recovery_results(ctx.active_surface, recovery, aborted=True)
            return ToolBatchDispatchResult("break", "Execution cancelled by cancel_event.", "cancelled", False)

        tool_start_time = time.monotonic()
        try:
            scheduler = OrderedToolScheduler(max_parallel_tool_calls=ctx.effective_parallel_calls)
            raw_planned = [
                PlannedToolCall(
                    call_id=tc["id"],
                    name=tc["name"],
                    arguments=tc.get("input", {}),
                    is_concurrency_safe=harness._is_tool_concurrency_safe(tc["name"]),
                )
                for tc in tool_calls
            ]
            planned_calls = harness._detect_intra_batch_dependencies(raw_planned)
            deferred_read_errors: List[str] = []
            deferred_batch_denials: List[str] = []

            async def _execute_single_call(call: PlannedToolCall) -> ToolCallOutcome:
                if harness._is_cancel_requested(ctx.cancel_event):
                    return _error_outcome(
                        call.call_id, call.name, {"status": "cancelled", "error": "Execution cancelled."}, "CANCELLED"
                    )
                return await harness._execute_planned_tool_call(
                    call=call,
                    recovery=recovery,
                    session=ctx.session,
                    turns=ctx.turns,
                    effective_max_turns=ctx.effective_max_turns,
                    effective_approval_cb=ctx.effective_approval_cb,
                    effective_require_approval=ctx.effective_require_approval,
                    raw_sess_id=ctx.raw_sess_id,
                    called_tools=ctx.called_tools,
                    prefetch_tools=ctx.prefetch_tools,
                    unpersisted_validation_failures=ctx.unpersisted_validation_failures,
                    merged_guard_ctx=ctx.merged_guard_ctx,
                    seen_signatures=ctx.seen_signatures,
                    signature_counts=ctx.signature_counts,
                    repeat_suppress_threshold=ctx.repeat_suppress_threshold,
                    turn_state=ctx.turn_state,
                    interrupted_tools=ctx.interrupted_tools,
                    dynamic_tool_schemas=ctx.dynamic_tool_schemas,
                    assistant_text=extracted_text or "",
                    target_symbol=ctx.target_symbol_ctx,
                    loop_executor=ctx.loop_executor,
                    deferred_read_errors=deferred_read_errors,
                    deferred_batch_denials=deferred_batch_denials,
                )

            outcomes = await execute_batch_with_post_edit(
                scheduler,
                calls=planned_calls,
                execute_fn=_execute_single_call,
                stage_name=ctx.stage_name,
                guard_context=ctx.merged_guard_ctx,
            )
            if deferred_batch_denials:
                any_advancing_success = any(
                    not o.is_error
                    and '"status": "already_executed"' not in o.content
                    and '"status": "quota_exceeded"' not in o.content
                    for o in outcomes
                )
                if not any_advancing_success:
                    harness.guardrail_controller.record_denial()
            elif deferred_read_errors:
                planned_by_id = {c.call_id: c for c in planned_calls}
                any_read_succeeded = any(
                    not o.is_error and cls.is_read_only_planned_call(planned_by_id[o.call_id])
                    for o in outcomes
                    if o.call_id in planned_by_id
                )
                if not any_read_succeeded:
                    harness.guardrail_controller.record_denial()
            call_args_by_id = {c.call_id: c.arguments for c in raw_planned}
            mandatory_tool = harness.get_mandatory_tool_for_stage(ctx.stage_name)
            ctx.tool_calls_made, ctx.escalation_steps = harness._process_and_append_tool_outcomes(
                outcomes=outcomes,
                active_surface=ctx.active_surface,
                active_tools=ctx.active_tools,
                active_tool_name_set=ctx.active_tool_name_set,
                dynamic_tool_schemas=ctx.dynamic_tool_schemas,
                dynamic_promoted_lru=ctx.dynamic_promoted_lru,
                called_tools=ctx.called_tools,
                unpersisted_validation_failures=ctx.unpersisted_validation_failures,
                mandatory_tool=mandatory_tool,
                turns=ctx.turns,
                call_args_by_id=call_args_by_id,
                max_tool_result_chars=ctx.max_tool_result_chars,
                tool_calls_made=ctx.tool_calls_made,
                escalation_steps=ctx.escalation_steps,
                turn_state=ctx.turn_state,
                merged_guard_ctx=ctx.merged_guard_ctx,
                loop_executor=ctx.loop_executor,
            )
            await ToolOutcomeProcessor.flush_pending_vision_fallback(
                harness, active_surface=ctx.active_surface, user_query=str(getattr(ctx, "task_prompt", "") or "")
            )

            stall_verdict = ToolOutcomeProcessor.evaluate_stall_and_completion(harness, ctx, outcomes, mandatory_tool)
            if stall_verdict is not None:
                return ToolBatchDispatchResult(*stall_verdict)
            if ctx.merged_guard_ctx.get("interactive_chat") is True and cls._outcomes_have_pending_approval(outcomes):
                ctx.phase_latencies[f"turn_{ctx.turns}_tools"] = time.monotonic() - tool_start_time
                ctx.active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "pending_operator_approval"},
                )
                return ToolBatchDispatchResult("break", None, "pending_operator_approval", bool(ctx.final_text))
        except asyncio.CancelledError:
            ToolOutcomeProcessor.synthesize_recovery_results(ctx.active_surface, recovery, aborted=True)
            ctx.active_surface.append_event(
                event_type="turn/end",
                metadata={
                    "turn": ctx.turns,
                    "steps": ctx.total_steps,
                    "status": "cancelled",
                    "interrupted": len(ctx.interrupted_tools),
                },
            )
            raise
        except Exception as tool_ex:
            logger.error(f"[UnifiedAgentLoop] Tool batch failed on turn {ctx.turns} step {ctx.total_steps}: {tool_ex}")
            ToolOutcomeProcessor.synthesize_recovery_results(ctx.active_surface, recovery, aborted=False)

        ctx.phase_latencies[f"turn_{ctx.turns}_tools"] = time.monotonic() - tool_start_time
        ctx.active_surface.append_event(event_type="turn/end", metadata={"turn": ctx.turns, "status": "continue"})
        return ToolBatchDispatchResult("next", None, "completed", False)

    @staticmethod
    def _outcomes_have_pending_approval(outcomes: List[ToolCallOutcome]) -> bool:
        """Return True when any successful tool outcome yielded for interactive operator HITL confirmation."""
        for outcome in outcomes:
            if outcome.is_error:
                continue
            raw = outcome.content
            if not isinstance(raw, str) or "pending_operator_approval" not in raw:
                continue
            try:
                parsed = json.loads(raw)
            except ValueError, TypeError:
                return True
            if isinstance(parsed, dict) and parsed.get("status") == "pending_operator_approval":
                return True
        return False


__all__ = ["ToolBatchDispatchResult", "ToolDispatchCoordinator", "redact_sensitive_text"]
