# ==============================================================================
# Package: monika.application.agent.harness
# File: tool_outcome_processor.py
# ==============================================================================

"""
Tool Outcome Processor & Dynamic Tool Registration Helper.
Appends tool/result events to SessionSurface, sanitizes untrusted external outputs,
promotes dynamically loaded tool schemas, and attaches multimodal media blocks.
"""

from __future__ import annotations

from collections import deque
import json
import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from monika.application.agent.harness.tool_scheduler import ToolCallOutcome, ToolCallRecovery
from monika.application.agent.harness.turn_tool_pipeline import UNTRUSTED_EXTERNAL_TOOLS
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

logger = logging.getLogger("Monika.Application.Agent.ToolOutcomeProcessor")


class ToolOutcomeProcessor:
    """Processes executed tool outcomes onto SessionSurface and updates dynamic tool registries."""

    @staticmethod
    def handle_dynamic_tool_load(
        harness: Any,
        outcome: ToolCallOutcome,
        active_surface: Any,
        active_tools: List[Dict[str, Any]],
        active_tool_name_set: Set[str],
        dynamic_tool_schemas: Dict[str, Dict[str, Any]],
        dynamic_promoted_lru: deque[str],
    ) -> None:
        try:
            loaded_payload = json.loads(outcome.content)
            new_schemas = loaded_payload.get("schemas") if isinstance(loaded_payload, dict) else None
            loaded_cat = (
                str(loaded_payload.get("category", "dynamic")) if isinstance(loaded_payload, dict) else "dynamic"
            )
            if isinstance(new_schemas, list):
                allowed_schemas = harness._filter_loaded_tools_for_role(loaded_cat, new_schemas)
                newly_registered: List[Dict[str, Any]] = []
                for s in allowed_schemas:
                    if isinstance(s, dict):
                        s_name = harness._schema_tool_name(s)
                        if s_name and s_name not in active_tool_name_set:
                            dynamic_tool_schemas[s_name] = s
                            newly_registered.append(s)
                if newly_registered:
                    newly_registered.sort(key=lambda item: harness._schema_tool_name(item))
                    native_additions = harness._promote_dynamic_tools_with_lru(
                        active_tools,
                        active_tool_name_set,
                        newly_registered,
                        dynamic_promoted_lru,
                    )
                    promoted_for_prompt = native_additions or newly_registered
                    active_surface.append_event(
                        event_type="user/message",
                        message={
                            "role": "user",
                            "content": (
                                f'<loaded_tool_schemas category="{loaded_cat}">\n'
                                f"{json.dumps(promoted_for_prompt)}\n"
                                "</loaded_tool_schemas>"
                            ),
                        },
                        surface_op="append",
                    )
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    @classmethod
    def process_and_append_tool_outcomes(
        cls,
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
    ) -> Tuple[int, int]:
        """Process tool outcomes, append tool/result events, and forward multimodal image blocks."""
        turn_media_blocks: List[Dict[str, Any]] = []
        turn_media_sources: List[str] = []
        for outcome in outcomes:
            tool_calls_made += 1
            if outcome.is_error:
                escalation_steps += 1
            else:
                called_tools.add(outcome.name)
                if outcome.name in dynamic_promoted_lru:
                    dynamic_promoted_lru.remove(outcome.name)
                    dynamic_promoted_lru.append(outcome.name)
                if outcome.name == mandatory_tool:
                    unpersisted_validation_failures.discard(outcome.name)
                if outcome.name == "load_tool_category":
                    cls.handle_dynamic_tool_load(
                        harness,
                        outcome,
                        active_surface,
                        active_tools,
                        active_tool_name_set,
                        dynamic_tool_schemas,
                        dynamic_promoted_lru,
                    )
            harness.stall_guard.record_call(
                outcome.name,
                outcome.content,
                turn_idx=turns,
                tool_args=call_args_by_id.get(outcome.call_id),
            )
            pruned_content = harness.general_tool_pruner.prune_by_tool_type(
                outcome.name,
                outcome.content,
                max_chars=max_tool_result_chars,
            )
            if outcome.name in UNTRUSTED_EXTERNAL_TOOLS and "<untrusted_external_content" not in pruned_content:
                try:
                    pruned_content = PromptInjectionScanner.sanitize_or_block(pruned_content, source=outcome.name)
                except Exception as ex:
                    logger.warning(f"Prompt injection scanner failed for '{outcome.name}': {ex}. Quarantining content.")
                    pruned_content = (
                        f"[SECURITY WARNING: External content from '{outcome.name}' "
                        "quarantined due to safety scanner exception]"
                    )
                pruned_content = (
                    f'<untrusted_external_content source="{outcome.name}">\n'
                    f"{pruned_content}\n"
                    "</untrusted_external_content>"
                )
            active_surface.append_event(
                event_type="tool/result",
                message={"role": "tool", "tool_call_id": outcome.call_id, "content": pruned_content},
                surface_op="append",
            )
            if outcome.media_blocks:
                turn_media_blocks.extend(outcome.media_blocks)
                turn_media_sources.append(outcome.name)

        if turn_media_blocks:
            sources_label = ", ".join(dict.fromkeys(turn_media_sources))
            active_surface.append_event(
                event_type="user/message",
                message={
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"[Visual tool output attached from {sources_label}]"},
                        *turn_media_blocks,
                    ],
                },
                surface_op="append",
            )
        return tool_calls_made, escalation_steps

    @staticmethod
    def synthesize_recovery_results(active_surface: Any, recovery: ToolCallRecovery, *, aborted: bool) -> None:
        for synth in recovery.synthesize_missing_results(aborted=aborted):
            active_surface.append_event(
                event_type="tool/result",
                message={"role": "tool", "tool_call_id": synth.call_id, "content": synth.content},
                surface_op="append",
            )

    @staticmethod
    def evaluate_stall_and_completion(
        harness: Any,
        ctx: Any,
        outcomes: List[ToolCallOutcome],
        mandatory_tool: Optional[str],
    ) -> Optional[Tuple[str, Optional[str], str, bool]]:
        """Evaluate StallGuard, elastic turns, prefetch turn refund, and mandatory completion.

        Returns `(action, error_msg, termination_reason, loop_completed_cleanly)` if the
        turn should continue/break immediately, or None to proceed with normal turn continuation.
        """
        is_stalled, should_abort, stall_reason = harness.stall_guard.check_stall()
        if should_abort:
            return ("break", f"StallGuard aborted loop: {stall_reason}", "completed", False)
        if is_stalled and ctx.stall_reminders_sent < 3:
            ctx.stall_reminders_sent += 1
            ctx.active_surface.append_event(
                event_type="user/message",
                message={
                    "role": "user",
                    "content": (
                        f"<system-reminder type='repeat-tool-reminder' count='{ctx.stall_reminders_sent}/3'>"
                        f"{stall_reason or 'Repeated tool calls without progress. Change approach or conclude.'}"
                        "</system-reminder>"
                    ),
                },
                surface_op="append",
            )
        elif is_stalled and ctx.stall_reminders_sent >= 3:
            return (
                "break",
                f"StallGuard blocked no-progress loop after 3 reminders: {stall_reason}",
                "completed",
                False,
            )

        ctx.effective_max_turns, ctx.max_total_steps = harness._maybe_extend_elastic_turns(
            is_stalled=is_stalled,
            base_max_turns=ctx.base_max_turns,
            turns=ctx.turns,
            effective_max_turns=ctx.effective_max_turns,
            elastic_max_turns_ceiling=ctx.elastic_max_turns_ceiling,
            max_total_steps=ctx.max_total_steps,
            unpersisted_validation_failures=ctx.unpersisted_validation_failures,
            has_unverified_edits=bool(ctx.turn_state.stop_gate_context.has_unverified_file_edits),
        )

        if ctx.dedup_refunds_used < 2 and any(
            o.name in ctx.prefetch_tools or "already satisfied in prefetch bundle" in (o.content or "")
            for o in outcomes
        ):
            ctx.turns = max(0, ctx.turns - 1)
            ctx.dedup_refunds_used += 1

        if mandatory_tool and any(
            o.name == mandatory_tool
            and not o.is_error
            and any(
                tok in (o.content or "")
                for tok in (
                    '"status": "saved"',
                    '"status": "recorded"',
                    '"status": "submitted"',
                    '"status": "success"',
                )
            )
            for o in outcomes
        ):
            if harness._follow_up_queue:
                if ctx.turns >= ctx.effective_max_turns:
                    ctx.effective_max_turns += 1
                harness._append_follow_up_event(ctx.active_surface, ctx.turns, ctx.total_steps)
                return ("continue", None, "completed", False)
            if harness.todo_state and harness.todo_state.has_items():
                all_done, todo_audit_msg = harness.todo_state.audit_completion()
                if not all_done and ctx.turns < ctx.effective_max_turns:
                    ctx.active_surface.append_event(
                        event_type="user/message",
                        message={
                            "role": "user",
                            "content": (
                                f"[CRITICAL TODO AUDIT]: You have unfinished items in your TODO list:\n"
                                f"{todo_audit_msg}\nPlease complete or resolve them before finalizing."
                            ),
                        },
                        surface_op="append",
                    )
                    ctx.active_surface.append_event(
                        event_type="turn/end",
                        metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "todo_audit"},
                    )
                    return ("continue", None, "completed", False)
            should_retry, ctx.final_text, ctx.slop_retry_done = harness._evaluate_anti_slop_retry(
                active_surface=ctx.active_surface,
                final_text=ctx.final_text,
                stage_name=ctx.stage_name,
                turns=ctx.turns,
                total_steps=ctx.total_steps,
                effective_max_turns=ctx.effective_max_turns,
                slop_retry_done=ctx.slop_retry_done,
                min_chars=160,
            )
            if should_retry:
                return ("continue", None, "completed", False)
            logger.info(
                f"[UnifiedAgentLoop] Mandatory tool '{mandatory_tool}' persisted on turn {ctx.turns}; concluding cleanly."
            )
            ctx.active_surface.append_event(
                event_type="turn/end",
                metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "completed"},
            )
            return ("break", None, "completed", True)
        return None


__all__ = ["ToolOutcomeProcessor"]
