# ==============================================================================
# Package: monika.application.agent.harness
# File: turn_response_guards.py
# ==============================================================================

"""
Post-Response Recovery Guards for TurnRunner.
Handles pseudo-tool extraction, RepetitionGuard loop halting/recovery,
EmptyResponseGuard retry ladder escalation, and max_tokens length continuation.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from monika.application.agent.harness.anti_slop_gate import AntiSlopQualityGate
from monika.application.agent.harness.context_budget_manager import ContextBudgetManager
from monika.application.agent.harness.harness_state import LoopRunState
from monika.application.agent.harness.pseudo_tool_parser import extract_pseudo_tool_calls
from monika.application.agent.harness.repetition_guard import detect_text_repetition
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.stream_relay import StreamRelay
from monika.application.agent.harness.tool_repair import repair_tool_name
from monika.application.agent.harness.turn_budget import resolve_domain_quality_policy
from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor

logger = logging.getLogger("Monika.Application.Agent.TurnResponseGuards")


@dataclass
class PostResponseGuardVerdict:
    """Outcome of evaluating pseudo-tools, repetition, empty responses, and length truncation."""

    action: str  # "next" | "continue" | "break"
    tool_calls: List[Dict[str, Any]]
    error_msg: Optional[str]
    termination_reason: str
    empty_attempts: int
    empty_recovery_temp_override: Optional[float]
    empty_recovery_prune_tools: bool
    repetition_strikes: int
    length_truncated: bool


class TurnResponseGuards:
    """Evaluates post-LLM response recovery guards cleanly outside TurnRunner."""

    @staticmethod
    def _record_mast(mode_name: str, detail: str, *, prevented: bool, **meta: Any) -> None:
        from monika.application.agent.harness._mast_runtime_hooks import record_mast_event

        record_mast_event(mode_name, source="TurnResponseGuards", detail=detail, prevented=prevented, metadata=meta)

    @staticmethod
    def handle_post_response_guards(
        *,
        harness: Any,
        ctx: LoopRunState,
        tool_calls: List[Dict[str, Any]],
        extracted_text: str,
        stop_reason: Optional[str],
        out_tok: int,
        model_id: str,
        step_cost_dec: Decimal,
        caller_temperature: Optional[float],
        empty_attempts: int,
        empty_recovery_temp_override: Optional[float],
        empty_recovery_prune_tools: bool,
        repetition_strikes: int,
        length_truncated: bool,
    ) -> PostResponseGuardVerdict:
        """Run pseudo-tool parsing, repetition guard, empty-response ladder, and length continuation."""
        if not tool_calls and extracted_text:
            mandatory_tool = harness.get_mandatory_tool_for_stage(ctx.stage_name)
            avail_pseudo_names = ctx.active_tool_name_set | set(ctx.dynamic_tool_schemas.keys())
            pseudo_calls = extract_pseudo_tool_calls(
                extracted_text,
                available_tool_names=avail_pseudo_names or None,
                mandatory_tool=mandatory_tool,
            )
            if pseudo_calls:
                tool_calls = [
                    {
                        "id": str(pc.get("id") or f"call_pseudo_{idx}"),
                        "name": repair_tool_name(str(pc.get("name") or "")),
                        "input": pc.get("input", {}) if isinstance(pc.get("input"), dict) else {},
                    }
                    for idx, pc in enumerate(pseudo_calls)
                ]

        prov_name = StreamRelay.get_client_str_attr(harness.llm_client, "provider_name", "provider", default="unknown")
        model_str = model_id or "unknown"
        if not tool_calls and extracted_text:
            is_rep, rep_snippet = detect_text_repetition(extracted_text)
            if is_rep:
                repetition_strikes += 1
                ctx.escalation_steps += 1
                TurnResponseGuards._record_mast(
                    "FM_1_3",
                    f"Degenerate repetition strike {repetition_strikes}: {rep_snippet}",
                    prevented=(repetition_strikes < 3 and ctx.turns < ctx.effective_max_turns),
                    strikes=repetition_strikes,
                )
                logger.warning(
                    f"[UnifiedAgentLoop] Degenerate repetition detected on turn {ctx.turns} "
                    f"(strike {repetition_strikes}, snippet={rep_snippet!r})."
                )
                ctx.active_surface.append_event(
                    event_type="assistant/message",
                    message={"role": "assistant", "content": "[Repetitive narrative truncated by RepetitionGuard.]"},
                    surface_op="append",
                )
                if repetition_strikes >= 2:
                    harness._try_fallback_swap(
                        ctx.stage_name,
                        RuntimeError(f"Repetition loop: {rep_snippet}"),
                        active_tools=ctx.active_tools,
                    )
                if repetition_strikes >= 3 or ctx.turns >= ctx.effective_max_turns:
                    return PostResponseGuardVerdict(
                        action="break",
                        tool_calls=tool_calls,
                        error_msg=f"RepetitionGuard halted repeated generation loop ({rep_snippet})",
                        termination_reason="repetition_guard",
                        empty_attempts=empty_attempts,
                        empty_recovery_temp_override=empty_recovery_temp_override,
                        empty_recovery_prune_tools=empty_recovery_prune_tools,
                        repetition_strikes=repetition_strikes,
                        length_truncated=length_truncated,
                    )
                ctx.active_surface.append_event(
                    event_type="user/message",
                    message={
                        "role": "user",
                        "content": (
                            "<system-reminder type='repetition-guard'>"
                            "Degenerate repetition loop detected and pruned. Stop repeating text. "
                            "Use your existing observations and either call a required tool or return a concise final answer now."
                            "</system-reminder>"
                        ),
                    },
                    surface_op="append",
                )
                ctx.active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "repetition_recovery"},
                )
                return PostResponseGuardVerdict(
                    action="continue",
                    tool_calls=tool_calls,
                    error_msg=None,
                    termination_reason="completed",
                    empty_attempts=empty_attempts,
                    empty_recovery_temp_override=empty_recovery_temp_override,
                    empty_recovery_prune_tools=empty_recovery_prune_tools,
                    repetition_strikes=repetition_strikes,
                    length_truncated=length_truncated,
                )

        if not tool_calls and harness.empty_response_guard.is_empty_response(extracted_text, out_tok):
            harness.empty_response_guard.record_empty_response(prov_name, model_str, stop_reason or "empty")
            empty_attempts += 1
            ctx.escalation_steps += 1
            if empty_attempts >= 2 or ctx.turns >= ctx.effective_max_turns:
                TurnResponseGuards._record_mast(
                    "FM_1_5",
                    f"Empty response attempt {empty_attempts} ({stop_reason or 'empty'})",
                    prevented=(ctx.turns < ctx.effective_max_turns),
                    attempts=empty_attempts,
                )
            eligible, retry_reason = harness.empty_response_guard.evaluate_retry_eligibility(
                provider=prov_name,
                model=model_str,
                finish_reason=stop_reason or "empty",
                current_attempt=empty_attempts - 1,
                estimated_input_cost_usd=float(step_cost_dec),
            )
            ladder_action = harness.empty_response_guard.get_recovery_ladder_action(
                provider=prov_name,
                model=model_str,
                attempt=empty_attempts,
                raw_response=extracted_text,
                task_role=harness.task_role or ctx.stage_name,
            )
            if not eligible or ladder_action.step >= 6:
                harness._try_fallback_swap(ctx.stage_name, RuntimeError(retry_reason), active_tools=ctx.active_tools)
            if ctx.turns < ctx.effective_max_turns:
                if ladder_action.temperature_override is not None:
                    empty_recovery_temp_override = float(ladder_action.temperature_override)
                if ladder_action.prune_tools:
                    empty_recovery_prune_tools = True
                logger.warning(
                    f"[UnifiedAgentLoop] Empty response recovery step {ladder_action.step} "
                    f"({ladder_action.action_type}) on turn {ctx.turns}: {retry_reason}"
                )
                ctx.active_surface.append_event(
                    event_type="user/message",
                    message={
                        "role": "user",
                        "content": f"<system-reminder type='empty-recovery'>{ladder_action.instruction}</system-reminder>",
                    },
                    surface_op="append",
                )
                ctx.active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "empty_recovery"},
                )
                return PostResponseGuardVerdict(
                    action="continue",
                    tool_calls=tool_calls,
                    error_msg=None,
                    termination_reason="completed",
                    empty_attempts=empty_attempts,
                    empty_recovery_temp_override=empty_recovery_temp_override,
                    empty_recovery_prune_tools=empty_recovery_prune_tools,
                    repetition_strikes=repetition_strikes,
                    length_truncated=length_truncated,
                )
        elif extracted_text or tool_calls:
            harness.empty_response_guard.record_successful_response(prov_name, model_str)
            empty_recovery_temp_override = None
            empty_recovery_prune_tools = False
            harness._active_temperature = caller_temperature

        if extracted_text:
            recent_tail = ctx.active_surface.derive_messages(include_system=False)[-2:]
            prev_was_length_cont = (
                length_truncated
                and not tool_calls
                and bool(ctx.final_text)
                and any(
                    isinstance(m, dict) and "truncated by max_tokens" in str(m.get("content", "")) for m in recent_tail
                )
            )
            if prev_was_length_cont and not ctx.final_text.endswith(extracted_text):
                ctx.final_text = f"{ctx.final_text.rstrip()}\n{extracted_text.lstrip()}"
            else:
                ctx.final_text = extracted_text

        if stop_reason in ("length", "max_tokens"):
            length_truncated = True
            if not tool_calls and ctx.turns < ctx.effective_max_turns:
                if extracted_text:
                    ctx.active_surface.append_event(
                        event_type="assistant/message",
                        message={"role": "assistant", "content": extracted_text},
                        surface_op="append",
                    )
                ctx.active_surface.append_event(
                    event_type="user/message",
                    message={
                        "role": "user",
                        "content": "Your previous response was truncated by max_tokens. Please continue directly from where you left off.",
                    },
                    surface_op="append",
                )
                ctx.active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "length_continuation"},
                )
                return PostResponseGuardVerdict(
                    action="continue",
                    tool_calls=tool_calls,
                    error_msg=None,
                    termination_reason="completed",
                    empty_attempts=empty_attempts,
                    empty_recovery_temp_override=empty_recovery_temp_override,
                    empty_recovery_prune_tools=empty_recovery_prune_tools,
                    repetition_strikes=repetition_strikes,
                    length_truncated=length_truncated,
                )

        return PostResponseGuardVerdict(
            action="next",
            tool_calls=tool_calls,
            error_msg=None,
            termination_reason="completed",
            empty_attempts=empty_attempts,
            empty_recovery_temp_override=empty_recovery_temp_override,
            empty_recovery_prune_tools=empty_recovery_prune_tools,
            repetition_strikes=repetition_strikes,
            length_truncated=length_truncated,
        )

    @staticmethod
    def evaluate_anti_slop_retry(
        harness: Any,
        active_surface: SessionSurface,
        final_text: str,
        stage_name: str,
        turns: int,
        total_steps: int,
        effective_max_turns: int,
        slop_retry_done: bool,
        min_chars: int = 0,
        tool_calls_made: Optional[int] = None,
    ) -> Tuple[bool, str, bool]:
        """Run AntiSlopQualityGate once and either request a retry or sanitize the final text."""
        meets_len = bool(final_text) and len(final_text.strip()) >= min_chars
        if meets_len and not slop_retry_done and turns < effective_max_turns:
            has_schema = getattr(harness, "_active_response_schema", None) is not None
            domain_profile = str(getattr(harness, "domain_profile", "") or "general").lower()
            quality_policy = resolve_domain_quality_policy(getattr(harness, "settings", None), domain_profile)
            slop_verdict = AntiSlopQualityGate.evaluate(
                final_text,
                stage_name=stage_name,
                require_quantitative_grounding=(
                    bool(quality_policy["require_quantitative_grounding"]) and not has_schema
                ),
                forbid_emojis=(domain_profile in ("trading", "coding")),
                tool_calls_made=tool_calls_made,
            )
            if not slop_verdict.passed:
                TurnResponseGuards._record_mast(
                    "FM_3_2",
                    f"AntiSlopQualityGate rejected: {'; '.join(slop_verdict.violations)}",
                    prevented=True,
                )
                active_surface.append_event(
                    event_type="user/message",
                    message={
                        "role": "user",
                        "content": (
                            "<system-reminder type='quality-gate'>"
                            f"Output rejected by AntiSlopQualityGate ({'; '.join(slop_verdict.violations)}). "
                            "Provide a grounded, concise, complete answer without placeholders or filler."
                            "</system-reminder>"
                        ),
                    },
                    surface_op="append",
                )
                active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": turns, "steps": total_steps, "status": "quality_retry"},
                )
                return True, final_text, True
        sanitized = (
            AntiSlopQualityGate.sanitize_surface_slop(final_text) if (min_chars == 0 or meets_len) else final_text
        )
        return False, sanitized, slop_retry_done

    @staticmethod
    async def handle_no_tool_calls_turn(
        harness: Any,
        active_surface: SessionSurface,
        active_tools: List[Dict[str, Any]],
        stage_name: str,
        enforce_mandatory_when_unequipped: bool,
        extracted_text: str,
        final_text: str,
        turns: int,
        total_steps: int,
        effective_max_turns: int,
        called_tools: Set[str],
        unpersisted_validation_failures: Set[str],
        turn_state: Any,
        tool_calls_made: int,
        slop_retry_done: bool,
        emergency_recovery_turns_used: int = 0,
    ) -> Tuple[str, str, Optional[str], int, bool, int]:
        """Audit completion via TurnStopAuditor, follow-up queue, and AntiSlopQualityGate."""
        derived_msgs = active_surface.derive_messages(include_system=True)
        pre_audit_len = len(derived_msgs)
        active_tool_names = {
            str(t.get("name") or (t.get("function") or {}).get("name") or "")
            for t in active_tools
            if isinstance(t, dict)
        }
        mandatory_for_stage = harness.get_mandatory_tool_for_stage(stage_name)
        audit_stage_name = (
            stage_name
            if (
                not mandatory_for_stage or mandatory_for_stage in active_tool_names or enforce_mandatory_when_unequipped
            )
            else f"unequipped_{stage_name}"
        )
        stop_verdict = await TurnStopAuditor.audit_completion_async(
            harness=harness,
            current_messages=derived_msgs,
            final_text=extracted_text or "",
            stage_name=audit_stage_name,
            stage_symbol=None,
            turns=turns,
            effective_max_turns=effective_max_turns,
            called_tools=called_tools,
            unpersisted_validation_failures=unpersisted_validation_failures,
            turn_state=turn_state,
            tool_calls_made=tool_calls_made,
            emergency_recovery_turns_used=emergency_recovery_turns_used,
            max_emergency_recovery_turns=min(3, max(1, effective_max_turns - emergency_recovery_turns_used)),
            slop_retry_done=slop_retry_done,
        )
        new_slop_done = slop_retry_done or bool(getattr(stop_verdict, "slop_retried", False))
        added_recovery = int(getattr(stop_verdict, "emergency_recovery_turns_added", 0) or 0)
        new_recovery_used = emergency_recovery_turns_used + added_recovery
        if not stop_verdict.can_break:
            new_audit_msgs = derived_msgs[pre_audit_len:]
            if added_recovery > 0:
                effective_max_turns += added_recovery
            elif any("FOLLOW-UP" in str(m.get("content", "")) for m in new_audit_msgs) and turns >= effective_max_turns:
                effective_max_turns += 1
        if not stop_verdict.can_break and turns < effective_max_turns:
            for new_msg in derived_msgs[pre_audit_len:]:
                role = new_msg.get("role", "user")
                evt_type = "user/message" if role == "user" else "assistant/message"
                active_surface.append_event(event_type=evt_type, message=new_msg, surface_op="append")
            active_surface.append_event(
                event_type="turn/end",
                metadata={"turn": turns, "steps": total_steps, "status": "stop_gate_nudge"},
            )
            return "continue", final_text, None, effective_max_turns, new_slop_done, new_recovery_used

        updated_final = stop_verdict.final_text or final_text
        if (
            mandatory_for_stage
            and audit_stage_name == stage_name
            and mandatory_for_stage not in called_tools
            and turns >= effective_max_turns
        ):
            err = (
                stop_verdict.unverified_stop_gate_error
                or f"Mandatory submission tool '{mandatory_for_stage}' was never called before max turns ({effective_max_turns})."
            )
            active_surface.append_event(
                event_type="turn/end",
                metadata={"turn": turns, "steps": total_steps, "status": "mandatory_tool_missing"},
            )
            return "break", updated_final, err, effective_max_turns, new_slop_done, new_recovery_used

        if stop_verdict.unverified_stop_gate_error and (
            turns >= effective_max_turns or bool(getattr(stop_verdict, "stop_gate_retry_exhausted", False))
        ):
            active_surface.append_event(
                event_type="turn/end",
                metadata={"turn": turns, "steps": total_steps, "status": "stop_gate_failed"},
            )
            return (
                "break",
                updated_final,
                stop_verdict.unverified_stop_gate_error,
                effective_max_turns,
                new_slop_done,
                new_recovery_used,
            )

        if harness._follow_up_queue:
            if turns >= effective_max_turns:
                effective_max_turns += 1
            harness._append_follow_up_event(active_surface, turns, total_steps)
            return "continue", updated_final, None, effective_max_turns, new_slop_done, new_recovery_used

        active_surface.append_event(
            event_type="turn/end",
            metadata={"turn": turns, "steps": total_steps, "status": "completed"},
        )
        return "break", updated_final, None, effective_max_turns, new_slop_done, new_recovery_used

    @staticmethod
    def finalize_unfinished_reason(
        harness: Any,
        ctx: LoopRunState,
        loop_completed_cleanly: bool,
        termination_reason: str,
        error_msg: Optional[str],
    ) -> Tuple[str, Optional[str]]:
        if ctx.total_steps >= ctx.max_total_steps:
            if termination_reason == "completed":
                termination_reason = "max_total_steps"
            ctx.active_surface.append_event(
                event_type="turn/end",
                metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "max_steps"},
            )
        elif ctx.turns >= ctx.effective_max_turns and not loop_completed_cleanly:
            if termination_reason == "completed":
                termination_reason = "max_turns"
            ctx.active_surface.append_event(
                event_type="turn/end",
                metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "max_turns"},
            )

        if not loop_completed_cleanly and error_msg is None:
            if termination_reason == "pending_operator_approval":
                return termination_reason, error_msg
            if harness.domain_profile == "trading":
                mandatory_final = harness.get_mandatory_tool_for_stage(ctx.stage_name)
                if mandatory_final and mandatory_final not in ctx.called_tools:
                    termination_reason = "mandatory_tool_missing"
                    error_msg = (
                        f"Mandatory submission tool '{mandatory_final}' was never called before max turns "
                        f"({ctx.effective_max_turns})."
                    )
                    TurnResponseGuards._record_mast("FM_1_5", error_msg, prevented=False)
            if error_msg is None and ctx.turn_state.stop_gate_context.has_unverified_file_edits:
                if termination_reason == "completed":
                    termination_reason = "unverified_file_edits"
                error_msg = (
                    f"Task reached turn/step limit ({ctx.turns}/{ctx.effective_max_turns}) with unverified file edits "
                    "pending verification."
                )
                TurnResponseGuards._record_mast("FM_3_2", error_msg, prevented=False)
            if (
                error_msg is None
                and harness.todo_state is not None
                and harness.todo_state.has_items()
                and not harness.todo_state.audit_completion()[0]
            ):
                if termination_reason == "completed":
                    termination_reason = "unfinished_todos"
                error_msg = (
                    f"Task reached turn/step limit ({ctx.turns}/{ctx.effective_max_turns}) with unfinished TODO items."
                )
                TurnResponseGuards._record_mast("FM_3_1", error_msg, prevented=False)
            if error_msg is None and (ctx.turns >= ctx.effective_max_turns or ctx.total_steps >= ctx.max_total_steps):
                error_msg = (
                    f"Agent loop exhausted max turns/steps ({ctx.turns}/{ctx.effective_max_turns}, "
                    f"steps={ctx.total_steps}/{ctx.max_total_steps}) without completing cleanly."
                )
        return termination_reason, error_msg

    @staticmethod
    def maybe_inject_final_turn_wrapup(harness: Any, ctx: LoopRunState) -> bool:
        """Inject a final-turn wrap-up or mandatory-submission reminder on the penultimate turn."""
        if ctx.turns != ctx.effective_max_turns - 1:
            return False
        is_interactive = ctx.merged_guard_ctx.get("interactive_chat") is True
        mandatory_tool = harness.get_mandatory_tool_for_stage(ctx.stage_name)
        if not is_interactive and mandatory_tool is not None and mandatory_tool in ctx.active_tool_name_set:
            is_unpersisted = (
                mandatory_tool not in ctx.called_tools or mandatory_tool in ctx.unpersisted_validation_failures
            )
            if not is_unpersisted:
                return False
            ctx.active_surface.append_event(
                event_type="user/message",
                message={
                    "role": "user",
                    "content": (
                        '<system-reminder type="mandatory-submission-final">'
                        f"Turn berikutnya adalah turn TERAKHIR sebelum batas max_turns ({ctx.effective_max_turns}). "
                        f"Semua read tool akan dinonaktifkan pada turn berikutnya. Anda WAJIB langsung memanggil "
                        f"`{mandatory_tool}` sekarang menggunakan seluruh data terverifikasi yang sudah terkumpul."
                        "</system-reminder>"
                    ),
                },
                surface_op="append",
            )
            return True
        if not is_interactive or mandatory_tool is not None:
            return False
        ctx.active_surface.append_event(
            event_type="user/message",
            message={
                "role": "user",
                "content": (
                    '<system-reminder type="turn-budget-final">'
                    "Turn berikutnya adalah turn TERAKHIR sebelum batas max_turns tercapai. "
                    "STOP memanggil tool baru yang tidak perlu. Langsung sintesis jawaban final yang akurat "
                    "hanya berdasarkan hasil tool terverifikasi di atas (atau jelaskan data apa yang belum tersedia)."
                    "</system-reminder>"
                ),
            },
            surface_op="append",
        )
        return True

    @staticmethod
    async def try_interactive_final_synthesis(
        harness: Any,
        ctx: LoopRunState,
        system_prompt: Any,
        effective_timeout: float,
        deadline: float,
        loop_completed_cleanly: bool,
        termination_reason: str,
        error_msg: Optional[str],
    ) -> Tuple[bool, str, int, int, int, int]:
        """Run one tool-less synthesis turn when an interactive loop hits max turns or yields for HITL approval."""
        is_interactive = ctx.merged_guard_ctx.get("interactive_chat") is True
        has_mandatory = harness.get_mandatory_tool_for_stage(ctx.stage_name) is not None
        is_pending_hitl = termination_reason == "pending_operator_approval"
        allow_wall_clock_synth = (
            termination_reason == "wall_clock_governor"
            and ctx.tool_calls_made > 0
            and (deadline - time.monotonic()) >= 3.0
        )
        if (
            loop_completed_cleanly
            or (error_msg is not None and not allow_wall_clock_synth)
            or ctx.final_text
            or not is_interactive
            or has_mandatory
            or (
                not is_pending_hitl
                and not allow_wall_clock_synth
                and ctx.turns < ctx.effective_max_turns
                and ctx.total_steps < ctx.max_total_steps
            )
        ):
            return False, termination_reason, 0, 0, 0, 0

        prompt_msg = (
            (
                "[SYSTEM HITL APPROVAL REQUIRED]: Eksekusi aksi terproteksi dihentikan sementara oleh Safety Fortress "
                "untuk menunggu konfirmasi operator melalui tombol persetujuan. JANGAN mengulang panggilan tool atau "
                "mengarang hasil eksekusi yang belum disetujui. Sampaikan secara ringkas dan jelas kepada user aksi apa "
                "yang diusulkan serta ID proposal (#action_id) agar user dapat menekan tombol Setujui/Tolak."
            )
            if is_pending_hitl
            else (
                "[SYSTEM FINAL SYNTHESIS]: Batas maksimum turn telah tercapai tanpa jawaban final. "
                "JANGAN mengarang angka, waktu, atau fakta apa pun. Sintesis jawaban ringkas "
                "dalam bahasa user HANYA berdasarkan hasil tool yang sudah ada di atas, atau nyatakan "
                "secara jujur data mana yang belum berhasil diambil / gagal karena error."
            )
        )
        ctx.active_surface.append_event(
            event_type="user/message",
            message={"role": "user", "content": prompt_msg},
            surface_op="append",
        )
        synth_msgs = ctx.active_surface.derive_messages(include_system=False)
        step_timeout = ContextBudgetManager.clamp_step_timeout(effective_timeout, deadline)
        try:
            async with asyncio.timeout(step_timeout):
                synth_resp = await harness._invoke_llm_step(synth_msgs, [], system_prompt)
            _, synth_text, _, s_in, s_out, s_think, s_cache = harness._normalize_llm_response(synth_resp)
        except Exception as synth_err:
            logger.warning(f"[UnifiedAgentLoop] Interactive final synthesis failed: {synth_err}")
            return False, termination_reason, 0, 0, 0, 0

        clean_text = (synth_text or "").strip()
        if not clean_text:
            return False, termination_reason, s_in, s_out, s_think, s_cache

        next_reason = "pending_operator_approval" if is_pending_hitl else "completed_via_final_synthesis"
        ctx.final_text = clean_text
        ctx.active_surface.append_event(
            event_type="assistant/message",
            message={"role": "assistant", "content": clean_text},
            surface_op="append",
        )
        ctx.active_surface.append_event(
            event_type="turn/end",
            metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": next_reason},
        )
        return True, next_reason, s_in, s_out, s_think, s_cache

    @classmethod
    async def finalize_post_loop_response(
        cls,
        *,
        harness: Any,
        ctx: LoopRunState,
        stage_name: str,
        system_prompt: Any,
        effective_timeout: float,
        deadline: float,
        loop_completed_cleanly: bool,
        termination_reason: str,
        error_msg: Optional[str],
    ) -> Tuple[str, Optional[str], int, int, int, int]:
        """Recover preserved substantive drafts, attempt final synthesis, and classify termination."""
        if (
            not loop_completed_cleanly
            and termination_reason in ("completed", "wall_clock_governor", "max_turns", "max_total_steps")
            and (error_msg is None or termination_reason == "wall_clock_governor")
            and not ctx.final_text
            and ctx.last_substantive_draft.strip()
            and harness.get_mandatory_tool_for_stage(stage_name) is None
        ):
            logger.warning(
                f"[UnifiedAgentLoop] Recovering preserved substantive draft ({len(ctx.last_substantive_draft)} chars) "
                f"after '{termination_reason}' interruption."
            )
            ctx.final_text = ctx.last_substantive_draft
            loop_completed_cleanly = True
            termination_reason = "completed"
            error_msg = None

        (
            synth_ok,
            termination_reason,
            fs_in,
            fs_out,
            fs_think,
            fs_cache,
        ) = await cls.try_interactive_final_synthesis(
            harness,
            ctx,
            system_prompt,
            effective_timeout,
            deadline,
            loop_completed_cleanly,
            termination_reason,
            error_msg,
        )
        if synth_ok:
            loop_completed_cleanly = True
            error_msg = None

        termination_reason, error_msg = cls.finalize_unfinished_reason(
            harness, ctx, loop_completed_cleanly, termination_reason, error_msg
        )
        return termination_reason, error_msg, fs_in, fs_out, fs_think, fs_cache

    @staticmethod
    async def emit_and_build_turn_result(
        *,
        result_cls: Any,
        harness: Any,
        session: Optional[Any],
        stage_name: str,
        ctx: LoopRunState,
        state: Optional[Any],
        total_input_tokens: int,
        total_output_tokens: int,
        total_thinking_tokens: int,
        total_cached_tokens: int,
        turn_cost_usd: float,
        error_msg: Optional[str],
        length_truncated: bool,
        termination_reason: str,
        streamed_already: bool,
        on_text_delta: Optional[Callable[[str], Any]],
    ) -> Any:
        """Persist token usage, relay final text delta, extract evidence, and construct result."""
        await StreamRelay.save_token_usage(
            harness=harness,
            session=session,
            stage_name=stage_name,
            total_input_tokens=total_input_tokens,
            total_output_tokens=total_output_tokens,
            total_thinking_tokens=total_thinking_tokens,
            total_cached_tokens=total_cached_tokens,
        )
        if state is not None:
            state.step_count = ctx.total_steps
            state.turn_cost_usd = turn_cost_usd
        final_context = StreamRelay.serialize_final_context(ctx.active_surface)
        err_lower = (error_msg or "").lower()
        is_billing_error = any(
            k in err_lower for k in ("402", "billing", "insufficient credits", "credit balance", "quota exceeded")
        )
        streamed_already = streamed_already or bool(getattr(harness, "_active_streamed_deltas", False))
        harness._active_on_text_delta = None
        harness._active_streamed_deltas = False
        await StreamRelay.emit_final_text_delta(on_text_delta, ctx.final_text, streamed_already)

        from monika.application.agent.harness._grounding_provenance import extract_tool_evidence

        tool_evidence = extract_tool_evidence(final_context)
        return result_cls(
            success=error_msg is None,
            final_text=ctx.final_text,
            tool_calls_made=ctx.tool_calls_made,
            turns=ctx.turns,
            steps=ctx.total_steps,
            input_tokens=total_input_tokens,
            output_tokens=total_output_tokens,
            thinking_tokens=total_thinking_tokens,
            cached_tokens=total_cached_tokens,
            total_cost_usd=round(turn_cost_usd, 6),
            context_messages=final_context,
            error=error_msg,
            is_billing_error=is_billing_error,
            length_truncated=length_truncated,
            phase_latencies=ctx.phase_latencies,
            interrupted_tools=ctx.interrupted_tools,
            proposed_actions=list(ctx.turn_state.stop_gate_context.proposed_actions),
            tool_evidence=tool_evidence,
            surface=ctx.active_surface,
            termination_reason=termination_reason,
        )


__all__ = ["PostResponseGuardVerdict", "TurnResponseGuards"]
