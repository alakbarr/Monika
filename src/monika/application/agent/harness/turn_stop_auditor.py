"""
File: src/monika/application/agent/harness/turn_stop_auditor.py

Audits claimed turn completion and evaluates stop gates within AgentHarness.
Handles:
1. Mandatory tool invocation and persistence verification.
2. Trade proposal verification stop gate (TradeStopGate).
3. Modular risk and code verification stop gates (apply_stop_gates).
4. Physical deliverable audit (Anti-Hallucination & file integrity).
5. Interactive TODO list completion audit.
6. Anti-Slop quality gate enforcement.
7. Dual-queue follow-up task draining.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, List, Optional, Set, Tuple

from monika.application.agent.harness.anti_slop_gate import AntiSlopQualityGate
from monika.application.agent.harness.trade_stop_gates import TradeStopGate
from monika.application.agent.harness.turn_budget import resolve_domain_quality_policy
from monika.application.agent.harness.turn_failure_diagnostics import TurnFailureDiagnosticBuilder
from monika.application.agent.turn_phase_machine import TurnPhase, TurnState
from monika.application.agent.turn_stop_gates import apply_stop_gates

logger = logging.getLogger("TradingAgent.AgentHarness.TurnStopAuditor")


@dataclass
class StopAuditVerdict:
    """Verdict on whether agent is allowed to finalize and exit or must be nudged."""

    can_break: bool
    final_text: str
    unverified_stop_gate_error: Optional[str] = None
    emergency_recovery_turns_added: int = 0
    slop_retried: bool = False


class TurnStopAuditor:
    """Audits completion claims when LLM provides text without tool calls."""

    _UNVERIFIED_EXEC_CLAIM_RE = re.compile(
        r"\b(?:all\s+tests\s+pass(?:ed)?|pytest\s+passed|tests?\s+passed|exit\s+code\s+0|"
        r"verified\s+with\s+(?:pytest|ruff|pyright|cargo)|(?:ruff|pyright|lint)\s+passed)\b",
        re.IGNORECASE,
    )
    _UNVERIFIED_EXTERNAL_CLAIM_RE = re.compile(
        r"(?:\b(?:fetched\s+(?:from|live)|queried\s+(?:the\s+)?live|according\s+to\s+(?:web_search|live\s+feed))\b|https?://)",
        re.IGNORECASE,
    )
    _EXEC_VERIFICATION_TOOL_NAMES = frozenset(
        {
            "run_verification_gate",
            "verify_syntax",
            "execute_code",
            "execute_analysis_code",
            "terminal",
            "run_terminal_command",
            "run_pytest",
            "run_tests",
            "pytest",
        }
    )

    @classmethod
    def _evaluate_compact_verification_guard(
        cls,
        harness: Any,
        final_text: str,
        current_messages: List[dict],
        called_tools: Set[str],
        tool_calls_made: int,
        stop_gate_context: Any,
    ) -> Optional[str]:
        """Enforce empirical grounding on COMPACT models when claiming test/tool outcomes."""
        if not final_text or getattr(harness, "_compact_verify_retried", False):
            return None

        llm_client = getattr(harness, "llm_client", None)
        raw_model = getattr(llm_client, "model", None) or getattr(llm_client, "model_name", None)
        raw_prov = getattr(llm_client, "provider", None) or getattr(llm_client, "provider_name", None)
        model_name = raw_model if isinstance(raw_model, str) else ""
        provider_name = raw_prov if isinstance(raw_prov, str) else ""
        if not model_name and not provider_name:
            return None

        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort
        from monika.domain.ports.runtime_ports import PromptCapacityTier

        harness_settings = getattr(harness, "settings", None)
        tier = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).resolve_prompt_capacity_tier(
            model_name=model_name,
            provider_name=provider_name,
            settings=harness_settings if isinstance(harness_settings, dict) else None,
        )
        if tier != PromptCapacityTier.COMPACT:
            return None

        verif_cmds = list(getattr(stop_gate_context, "verification_commands_run", []) or [])
        ledger = getattr(harness, "verification_ledger", None)
        has_ledger_evidence = bool(
            ledger is not None and callable(getattr(ledger, "has_evidence", None)) and ledger.has_evidence()
        )
        ran_exec_tool = bool(verif_cmds or has_ledger_evidence or (called_tools & cls._EXEC_VERIFICATION_TOOL_NAMES))

        if cls._UNVERIFIED_EXEC_CLAIM_RE.search(final_text) and not ran_exec_tool:
            return (
                "[COMPACT SELF-VERIFICATION GUARD]: You claimed tests or checks passed, "
                "but no verification command or execution tool was run in this turn. "
                "Run an actual verification tool now or state explicitly what was NOT verified."
            )

        domain_profile = str(getattr(harness, "domain_profile", "") or "").lower()
        active_tools = getattr(harness, "_active_tools_ref", None)
        if (
            tool_calls_made == 0
            and isinstance(active_tools, list)
            and active_tools
            and domain_profile in ("trading", "research")
            and cls._UNVERIFIED_EXTERNAL_CLAIM_RE.search(final_text)
        ):
            user_text_blob = "\n".join(
                str(m.get("content", "")) for m in current_messages if isinstance(m, dict) and m.get("role") == "user"
            )
            url_match = re.search(r"https?://\S+", final_text)
            if url_match is None or url_match.group(0).rstrip(".,);") not in user_text_blob:
                return (
                    "[COMPACT SELF-VERIFICATION GUARD]: You cited live/external sources or URLs "
                    "without calling any search or data tool. Call an actual tool to verify live facts "
                    "or remove unverified external claims."
                )
        return None

    @classmethod
    def _evaluate_interactive_grounding_guard(
        cls,
        harness: Any,
        final_text: str,
        current_messages: List[dict],
        tool_calls_made: int,
        stop_gate_context: Any = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Run provider/tier-agnostic grounding & symbol-coverage guard on interactive/cron turns.

        Returns `(retry_directive, fail_closed_replacement)`.
        """
        guard_ctx = getattr(harness, "guard_context", None) or {}
        if not (guard_ctx.get("interactive_chat") or guard_ctx.get("autonomous_cron")):
            return None, None
        domain_profile = str(guard_ctx.get("domain_profile") or "").strip().lower()
        if domain_profile in ("coding", "devops", "cua"):
            return None, None
        active_tools = getattr(harness, "_active_tools_ref", None)
        if not isinstance(active_tools, list) or not active_tools:
            return None, None

        from monika.application.agent.harness._grounding_provenance import (
            audit_grounding_and_coverage,
            extract_tool_evidence,
            is_synthetic_harness_user_message,
            strip_internal_prompt_wrappers,
        )

        user_msgs = [
            m
            for m in current_messages
            if isinstance(m, dict)
            and str(m.get("role", "")).lower() == "user"
            and isinstance(m.get("content"), str)
            and not is_synthetic_harness_user_message(str(m.get("content", "")))
        ]
        if not user_msgs:
            return None, None
        raw_latest_user_text = str(user_msgs[-1].get("content", ""))
        latest_user_text = strip_internal_prompt_wrappers(
            str(guard_ctx.get("original_user_query") or raw_latest_user_text)
        )
        if re.search(
            r"```(?:python|py|ts|tsx|js|rust|sql|mql5)?\b|\b(?:review\s+kode|unit\s+test|pytest|tuliskan\s+contoh\s+unit\s+test)\b",
            latest_user_text,
            re.IGNORECASE,
        ):
            return None, None
        prior_msgs = [
            m
            for m in current_messages[:-1]
            if isinstance(m, dict) and str(m.get("role", "")).lower() in ("user", "assistant", "tool")
        ]
        settings_dict = getattr(harness, "settings", None)
        trading_cfg = settings_dict.get("trading") if isinstance(settings_dict, dict) else None
        cfg_syms = trading_cfg.get("symbols", []) if isinstance(trading_cfg, dict) else []
        tool_evidence = extract_tool_evidence(current_messages)
        pre_calls = int(guard_ctx.get("pre_verified_tool_calls", 0) or 0)
        pre_evidence = guard_ctx.get("pre_verified_evidence")
        if isinstance(pre_evidence, list) and pre_evidence:
            tool_evidence = [*tool_evidence, *pre_evidence]
        has_proposed = bool(getattr(stop_gate_context, "proposed_actions", None))

        verdict = audit_grounding_and_coverage(
            user_query=latest_user_text,
            reply_text=final_text,
            tool_calls_made=tool_calls_made + pre_calls,
            tool_evidence=tool_evidence,
            prior_messages=prior_msgs,
            extra_symbols=cfg_syms if isinstance(cfg_syms, (list, tuple, set)) else None,
            has_proposed_action=has_proposed,
            raw_user_context=raw_latest_user_text,
        )
        if verdict.passed:
            return None, None

        if not getattr(harness, "_grounding_verify_retried", False):
            return verdict.directive, None

        if tool_calls_made > 0 and tool_evidence and verdict.reason.startswith("numeric_provenance_mismatch"):
            logger.info(
                f"[TurnStopAuditor] Allowing response with grounded tool_evidence after retry ({verdict.reason})."
            )
            return None, None

        if verdict.missing_symbols:
            sym_list = ", ".join(verdict.missing_symbols)
            return None, (
                f"Live verified market data for {sym_list} is currently unavailable; "
                "refusing to fabricate unverified prices or analysis."
            )
        return None, (
            "Live verified market data is currently unavailable; "
            "refusing to fabricate unverified prices or account metrics."
        )

    @staticmethod
    def _harness_has_fallback(harness: Any) -> bool:
        """Return True when harness holds an explicit fallback_client or FallbackClientWrapper slots."""
        if getattr(harness, "fallback_client", None) is not None:
            return True
        llm_client = getattr(harness, "llm_client", None)
        fallbacks = getattr(llm_client, "fallbacks", None)
        return (
            isinstance(fallbacks, (list, tuple))
            and len(fallbacks) > 0
            and callable(getattr(llm_client, "_get_client", None))
        )

    @staticmethod
    def _audit_pre_deliverable(
        harness: Any,
        current_messages: List[dict],
        final_text: str,
        stage_name: str,
        stage_symbol: Optional[str],
        turns: int,
        effective_max_turns: int,
        called_tools: Set[str],
        unpersisted_validation_failures: Set[str],
        turn_state: TurnState,
        tool_calls_made: int,
        emergency_recovery_turns_used: int,
        max_emergency_recovery_turns: int,
        current_unverified_error: Optional[str] = None,
    ) -> Tuple[Optional[StopAuditVerdict], str, Optional[str], int, bool]:
        """Run stop gates 1-3 prior to the PhysicalDeliverableGate check."""
        unverified_stop_gate_error = current_unverified_error
        turns_added = 0

        # 1. Mandatory Tool Enforcement
        mandatory_tool = harness.get_mandatory_tool_for_stage(stage_name)
        is_mandatory_unpersisted = mandatory_tool in unpersisted_validation_failures
        if (
            mandatory_tool
            and (mandatory_tool not in called_tools or is_mandatory_unpersisted)
            and turns < effective_max_turns
        ):
            target_sym = stage_symbol or "this asset"
            if is_mandatory_unpersisted and mandatory_tool in called_tools:
                nudge_text = (
                    f"CRITICAL MANDATORY INSTRUCTION: Your previous attempt to invoke '{mandatory_tool}' "
                    f"failed validation and was NOT saved to the database. "
                    f"You MUST call '{mandatory_tool}' again NOW with corrected parameters or change decision to 'wait' for {target_sym}. "
                    f"Plain text conclusions cannot be accepted while mandatory submission is unpersisted."
                )
            else:
                nudge_text = (
                    f"CRITICAL MANDATORY INSTRUCTION: You concluded your turn without invoking '{mandatory_tool}'. "
                    f"You MUST call '{mandatory_tool}' now with your final structured analysis and decision for {target_sym}. "
                    f"Plain text conclusions without invoking '{mandatory_tool}' cannot be processed."
                )
            logger.info(
                f"[{stage_name}][AgentHarness] Mandatory tool '{mandatory_tool}' "
                f"{'unpersisted/validation_failed' if is_mandatory_unpersisted else 'missing'} "
                f"on turn {turns}/{effective_max_turns}. Nudging agent..."
            )
            harness._next_turn_tool_choice = {"type": "function", "function": {"name": mandatory_tool}}
            if (
                turns >= 2
                and tool_calls_made == 0
                and TurnStopAuditor._harness_has_fallback(harness)
                and hasattr(harness, "_try_fallback_swap")
            ):
                logger.warning(
                    f"[{stage_name}][AgentHarness] Proactive failover: Model produced 0 tool calls after {turns} turns "
                    f"despite mandatory tool '{mandatory_tool}' requirement. Swapping to fallback client."
                )
                harness._try_fallback_swap(
                    stage_name,
                    RuntimeError(
                        f"Model produced 0 tool calls after {turns} turns; refusing mandatory tool '{mandatory_tool}'."
                    ),
                )
            current_messages.append({"role": "user", "content": nudge_text})
            return (
                StopAuditVerdict(
                    can_break=False,
                    final_text=final_text,
                    unverified_stop_gate_error=unverified_stop_gate_error,
                ),
                final_text,
                unverified_stop_gate_error,
                turns_added,
                False,
            )
        elif mandatory_tool and (mandatory_tool not in called_tools or is_mandatory_unpersisted):
            logger.warning(
                f"[{stage_name}][AgentHarness] Reached max turns ({effective_max_turns}) "
                f"without {'persisting' if is_mandatory_unpersisted else 'calling'} mandatory tool '{mandatory_tool}'."
            )

        turn_state.current_phase = TurnPhase.FINALIZE
        turn_state.stop_gate_context.pending_response = final_text

        # ── 2. Trade Proposal Verification Stop Gate ──
        trade_verdict = TradeStopGate.evaluate(
            final_text,
            harness.verification_ledger,
            stage_name=stage_name,
            stage_symbol=stage_symbol,
        )
        if not trade_verdict.should_stop:
            if turns < effective_max_turns:
                logger.info(
                    f"[{stage_name}][AgentHarness] Trade Stop Gate triggered for {trade_verdict.detected_symbol}. "
                    f"Nudging agent for risk/sizing verification..."
                )
                current_messages.append({"role": "user", "content": trade_verdict.nudge_text})
                return (
                    StopAuditVerdict(
                        can_break=False,
                        final_text=final_text,
                        unverified_stop_gate_error=unverified_stop_gate_error,
                    ),
                    final_text,
                    unverified_stop_gate_error,
                    turns_added,
                    False,
                )
            else:
                logger.warning(
                    f"[{stage_name}][AgentHarness] Reached max turns ({effective_max_turns}) without "
                    f"verified risk sizing. Candidate Preservation: safely downgrading decision to WAIT."
                )
                final_text = json.dumps(
                    {
                        "decision": "WAIT",
                        "confidence": 0.0,
                        "rationale": f"Downgraded to defensive WAIT: {trade_verdict.rejection_reason or 'Risk/sizing unverified before turn limit'}",
                        "downgraded_by_stop_gate": True,
                    }
                )

        # ── 3. Modular Financial & Verification Stop Gates (TradingRiskStopGate + CodeVerifyStopGate) ──
        can_stop_modular, modular_nudge = apply_stop_gates(final_text, turn_state.stop_gate_context)
        if not can_stop_modular and modular_nudge:
            unverified_stop_gate_error = modular_nudge
            current_effective_max = effective_max_turns
            if (
                turns >= current_effective_max
                and (emergency_recovery_turns_used + turns_added) < max_emergency_recovery_turns
            ):
                turns_added += 1
                current_effective_max += 1
            if turns < current_effective_max:
                diag = TurnFailureDiagnosticBuilder.from_stop_gate_rejection(
                    turn_number=turns,
                    gate_name="ModularStopGate",
                    reason=modular_nudge,
                    remaining_turns=max(1, current_effective_max - turns),
                )
                logger.info(f"[{stage_name}][AgentHarness] Modular Stop Gate intercepted: {modular_nudge}")
                current_messages.append({"role": "user", "content": f"{modular_nudge}\n\n{diag.format_directive()}"})
                return (
                    StopAuditVerdict(
                        can_break=False,
                        final_text=final_text,
                        unverified_stop_gate_error=unverified_stop_gate_error,
                        emergency_recovery_turns_added=turns_added,
                    ),
                    final_text,
                    unverified_stop_gate_error,
                    turns_added,
                    can_stop_modular,
                )

        return None, final_text, unverified_stop_gate_error, turns_added, can_stop_modular

    @staticmethod
    def _audit_post_deliverable(
        harness: Any,
        current_messages: List[dict],
        final_text: str,
        stage_name: str,
        turns: int,
        effective_max_turns: int,
        called_tools: Set[str],
        tool_calls_made: int,
        emergency_recovery_turns_used: int,
        max_emergency_recovery_turns: int,
        unverified_stop_gate_error: Optional[str],
        turns_added: int,
        can_stop_modular: bool,
        deliverable_verdict: Any,
        slop_retry_done: bool = False,
        stop_gate_context: Any = None,
    ) -> StopAuditVerdict:
        """Evaluate deliverable verdict and stop gates 5-7."""
        if not deliverable_verdict.is_valid and deliverable_verdict.message:
            unverified_stop_gate_error = deliverable_verdict.message
            current_effective_max = effective_max_turns + turns_added
            if (
                turns >= current_effective_max
                and (emergency_recovery_turns_used + turns_added) < max_emergency_recovery_turns
            ):
                turns_added += 1
                current_effective_max += 1
            if turns < current_effective_max:
                diag = TurnFailureDiagnosticBuilder.from_stop_gate_rejection(
                    turn_number=turns,
                    gate_name="PhysicalDeliverableGate",
                    reason=deliverable_verdict.message,
                    remaining_turns=max(1, current_effective_max - turns),
                )
                logger.info(
                    f"[{stage_name}][AgentHarness] Physical deliverable stop gate intercepted: "
                    f"{deliverable_verdict.message}"
                )
                current_messages.append(
                    {"role": "user", "content": f"{deliverable_verdict.message}\n\n{diag.format_directive()}"}
                )
                return StopAuditVerdict(
                    can_break=False,
                    final_text=final_text,
                    unverified_stop_gate_error=unverified_stop_gate_error,
                    emergency_recovery_turns_added=turns_added,
                )

        # ── 5. Interactive TODO List Audit (Ensure no unfinished tasks before exit) ──
        if hasattr(harness, "todo_state") and harness.todo_state and harness.todo_state.has_items():
            all_done, todo_audit_msg = harness.todo_state.audit_completion()
            if not all_done:
                unverified_stop_gate_error = f"Unfinished TODO items: {todo_audit_msg}"
                current_effective_max = effective_max_turns + turns_added
                if (
                    turns >= current_effective_max
                    and (emergency_recovery_turns_used + turns_added) < max_emergency_recovery_turns
                ):
                    turns_added += 1
                    current_effective_max += 1
                if turns < current_effective_max:
                    diag = TurnFailureDiagnosticBuilder.from_stop_gate_rejection(
                        turn_number=turns,
                        gate_name="InteractiveTodoAudit",
                        reason=todo_audit_msg,
                        remaining_turns=max(1, current_effective_max - turns),
                    )
                    logger.info(
                        f"[{stage_name}][AgentHarness] Active TODOs incomplete: {todo_audit_msg}. "
                        f"Nudging agent on turn {turns}/{current_effective_max}..."
                    )
                    current_messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"[CRITICAL TODO AUDIT]: You have unfinished items in your TODO list:\n"
                                f"{todo_audit_msg}\n"
                                f"Please finish the in-progress tasks or mark them completed/cancelled using 'todo_write' / 'manage_todo'.\n\n"
                                f"{diag.format_directive()}"
                            ),
                        }
                    )
                    return StopAuditVerdict(
                        can_break=False,
                        final_text=final_text,
                        unverified_stop_gate_error=unverified_stop_gate_error,
                        emergency_recovery_turns_added=turns_added,
                    )

        # ── 5b. COMPACT Model Pre-Final Self-Verification Guard ──
        if final_text and turns < effective_max_turns + turns_added:
            compact_guard_msg = TurnStopAuditor._evaluate_compact_verification_guard(
                harness=harness,
                final_text=final_text,
                current_messages=current_messages,
                called_tools=called_tools,
                tool_calls_made=tool_calls_made,
                stop_gate_context=stop_gate_context,
            )
            if compact_guard_msg:
                harness._compact_verify_retried = True
                logger.info(f"[{stage_name}][AgentHarness] {compact_guard_msg}")
                current_messages.append({"role": "user", "content": compact_guard_msg})
                return StopAuditVerdict(
                    can_break=False,
                    final_text=final_text,
                    unverified_stop_gate_error=compact_guard_msg,
                    emergency_recovery_turns_added=turns_added,
                )

        # ── 5c. Interactive / Cron Grounding, Provenance & Symbol-Coverage Guard ──
        if final_text:
            grounding_directive, fail_closed_text = TurnStopAuditor._evaluate_interactive_grounding_guard(
                harness=harness,
                final_text=final_text,
                current_messages=current_messages,
                tool_calls_made=tool_calls_made,
                stop_gate_context=stop_gate_context,
            )
            if grounding_directive and turns < effective_max_turns + turns_added:
                harness._grounding_verify_retried = True
                logger.info(f"[{stage_name}][AgentHarness] {grounding_directive}")
                current_messages.append({"role": "user", "content": grounding_directive})
                return StopAuditVerdict(
                    can_break=False,
                    final_text=final_text,
                    unverified_stop_gate_error=grounding_directive,
                    emergency_recovery_turns_added=turns_added,
                )
            if fail_closed_text:
                logger.warning(f"[{stage_name}][AgentHarness] Grounding guard failing closed after retry.")
                final_text = fail_closed_text

        # ── 5d. Post-Action Verification Gate ──
        if final_text and turns < effective_max_turns + turns_added:
            from monika.application.agent.harness._task_completion_verifier import verify_turn_completion_effects

            effect_msg = verify_turn_completion_effects(stop_gate_context, final_text)
            if effect_msg:
                logger.info(f"[{stage_name}][AgentHarness] {effect_msg}")
                current_messages.append({"role": "user", "content": effect_msg})
                return StopAuditVerdict(
                    can_break=False,
                    final_text=final_text,
                    unverified_stop_gate_error=effect_msg,
                    emergency_recovery_turns_added=turns_added,
                )

        # ── 6. Anti-Slop Quality Gate (Enforce Professional Zero-Slop Output) ──
        if final_text:
            from monika.application.agent.harness._grounding_provenance import (
                is_synthetic_harness_user_message,
                strip_internal_prompt_wrappers,
            )

            guard_ctx_slop = getattr(harness, "guard_context", None) or {}
            slop_user_q = str(guard_ctx_slop.get("original_user_query") or "")
            if not slop_user_q:
                real_u_msgs = [
                    str(m.get("content", ""))
                    for m in current_messages
                    if isinstance(m, dict)
                    and str(m.get("role", "")).lower() == "user"
                    and isinstance(m.get("content"), str)
                    and not is_synthetic_harness_user_message(str(m.get("content", "")))
                ]
                if real_u_msgs:
                    slop_user_q = strip_internal_prompt_wrappers(real_u_msgs[-1])

            has_schema = getattr(harness, "_active_response_schema", None) is not None
            domain_profile = str(getattr(harness, "domain_profile", "") or "").lower()
            quality_policy = resolve_domain_quality_policy(
                getattr(harness, "settings", None),
                domain_profile or "general",
            )
            slop_verdict = AntiSlopQualityGate.evaluate(
                final_text,
                stage_name=stage_name,
                require_quantitative_grounding=(
                    (bool(quality_policy["require_quantitative_grounding"]) or domain_profile == "subagent")
                    and not has_schema
                ),
                forbid_emojis=(domain_profile in ("trading", "coding")),
                tool_calls_made=tool_calls_made,
                user_query=slop_user_q,
            )
            if not slop_verdict.passed:
                if not slop_retry_done and turns < effective_max_turns + turns_added:
                    diag = TurnFailureDiagnosticBuilder.from_slop_rejection(
                        turn_number=turns,
                        violations=slop_verdict.violations,
                        stage_name=stage_name,
                    )
                    logger.info(
                        f"[{stage_name}][AgentHarness] AntiSlopQualityGate intercepted final response on turn {turns}: "
                        f"{slop_verdict.violations}"
                    )
                    current_messages.append({"role": "user", "content": diag.format_directive()})
                    return StopAuditVerdict(
                        can_break=False,
                        final_text=final_text,
                        unverified_stop_gate_error=unverified_stop_gate_error,
                        emergency_recovery_turns_added=turns_added,
                        slop_retried=True,
                    )
                final_text = AntiSlopQualityGate.sanitize_surface_slop(final_text)
            else:
                final_text = AntiSlopQualityGate.sanitize_surface_slop(final_text)

        if (
            can_stop_modular
            and deliverable_verdict.is_valid
            and (
                not hasattr(harness, "todo_state")
                or not harness.todo_state
                or not harness.todo_state.has_items()
                or harness.todo_state.audit_completion()[0]
            )
            and ((final_text or "").strip() or called_tools)
        ):
            unverified_stop_gate_error = None

        logger.info(
            f"[{stage_name}][AgentHarness] Agent completed in {turns} turns with {tool_calls_made} tool executions."
        )

        # ── 7. Dual-Queue Follow-Up Processing ──
        if harness._follow_up_queue:
            f_msg = harness._follow_up_queue.popleft()
            f_sender = f_msg.get("sender") if isinstance(f_msg, dict) else getattr(f_msg, "sender", None)
            f_content = (
                f_msg.get("content", str(f_msg)) if isinstance(f_msg, dict) else getattr(f_msg, "content", str(f_msg))
            )
            sender_label = str(f_sender).upper() if f_sender else "OPERATOR"
            logger.info(f"[{stage_name}][AgentHarness] Draining follow-up directive from '{f_sender or 'operator'}'.")
            current_messages.append({"role": "user", "content": f"[{sender_label} FOLLOW-UP TASK]: {f_content}"})
            return StopAuditVerdict(
                can_break=False,
                final_text=final_text,
                unverified_stop_gate_error=unverified_stop_gate_error,
                emergency_recovery_turns_added=1 if turns >= (effective_max_turns + turns_added) else turns_added,
            )

        return StopAuditVerdict(
            can_break=True,
            final_text=final_text,
            unverified_stop_gate_error=unverified_stop_gate_error,
            emergency_recovery_turns_added=turns_added,
        )

    @staticmethod
    def audit_completion(
        harness: Any,
        current_messages: List[dict],
        final_text: str,
        stage_name: str,
        stage_symbol: Optional[str],
        turns: int,
        effective_max_turns: int,
        called_tools: Set[str],
        unpersisted_validation_failures: Set[str],
        turn_state: TurnState,
        tool_calls_made: int,
        emergency_recovery_turns_used: int,
        max_emergency_recovery_turns: int,
        current_unverified_error: Optional[str] = None,
        slop_retry_done: bool = False,
    ) -> StopAuditVerdict:
        early, upd_text, upd_err, turns_added, can_stop_modular = TurnStopAuditor._audit_pre_deliverable(
            harness=harness,
            current_messages=current_messages,
            final_text=final_text,
            stage_name=stage_name,
            stage_symbol=stage_symbol,
            turns=turns,
            effective_max_turns=effective_max_turns,
            called_tools=called_tools,
            unpersisted_validation_failures=unpersisted_validation_failures,
            turn_state=turn_state,
            tool_calls_made=tool_calls_made,
            emergency_recovery_turns_used=emergency_recovery_turns_used,
            max_emergency_recovery_turns=max_emergency_recovery_turns,
            current_unverified_error=current_unverified_error,
        )
        if early is not None:
            return early

        deliverable_verdict = harness.physical_deliverable_gate.audit_claimed_completion(
            upd_text,
            touched_files=turn_state.stop_gate_context.mutated_files,
            ledger=harness.verification_ledger,
        )
        return TurnStopAuditor._audit_post_deliverable(
            harness=harness,
            current_messages=current_messages,
            final_text=upd_text,
            stage_name=stage_name,
            turns=turns,
            effective_max_turns=effective_max_turns,
            called_tools=called_tools,
            tool_calls_made=tool_calls_made,
            emergency_recovery_turns_used=emergency_recovery_turns_used,
            max_emergency_recovery_turns=max_emergency_recovery_turns,
            unverified_stop_gate_error=upd_err,
            turns_added=turns_added,
            can_stop_modular=can_stop_modular,
            deliverable_verdict=deliverable_verdict,
            slop_retry_done=slop_retry_done,
            stop_gate_context=turn_state.stop_gate_context,
        )

    @staticmethod
    async def audit_completion_async(
        harness: Any,
        current_messages: List[dict],
        final_text: str,
        stage_name: str,
        stage_symbol: Optional[str],
        turns: int,
        effective_max_turns: int,
        called_tools: Set[str],
        unpersisted_validation_failures: Set[str],
        turn_state: TurnState,
        tool_calls_made: int,
        emergency_recovery_turns_used: int,
        max_emergency_recovery_turns: int,
        current_unverified_error: Optional[str] = None,
        slop_retry_done: bool = False,
    ) -> StopAuditVerdict:
        """Async variant executing PhysicalDeliverableGate off the event loop."""
        early, upd_text, upd_err, turns_added, can_stop_modular = TurnStopAuditor._audit_pre_deliverable(
            harness=harness,
            current_messages=current_messages,
            final_text=final_text,
            stage_name=stage_name,
            stage_symbol=stage_symbol,
            turns=turns,
            effective_max_turns=effective_max_turns,
            called_tools=called_tools,
            unpersisted_validation_failures=unpersisted_validation_failures,
            turn_state=turn_state,
            tool_calls_made=tool_calls_made,
            emergency_recovery_turns_used=emergency_recovery_turns_used,
            max_emergency_recovery_turns=max_emergency_recovery_turns,
            current_unverified_error=current_unverified_error,
        )
        if early is not None:
            return early

        gate = harness.physical_deliverable_gate
        if hasattr(gate, "audit_claimed_completion_async"):
            deliverable_verdict = await gate.audit_claimed_completion_async(
                upd_text,
                touched_files=turn_state.stop_gate_context.mutated_files,
                ledger=harness.verification_ledger,
            )
        else:
            deliverable_verdict = gate.audit_claimed_completion(
                upd_text,
                touched_files=turn_state.stop_gate_context.mutated_files,
                ledger=harness.verification_ledger,
            )
        return TurnStopAuditor._audit_post_deliverable(
            harness=harness,
            current_messages=current_messages,
            final_text=upd_text,
            stage_name=stage_name,
            turns=turns,
            effective_max_turns=effective_max_turns,
            called_tools=called_tools,
            tool_calls_made=tool_calls_made,
            emergency_recovery_turns_used=emergency_recovery_turns_used,
            max_emergency_recovery_turns=max_emergency_recovery_turns,
            unverified_stop_gate_error=upd_err,
            turns_added=turns_added,
            can_stop_modular=can_stop_modular,
            deliverable_verdict=deliverable_verdict,
            slop_retry_done=slop_retry_done,
            stop_gate_context=turn_state.stop_gate_context,
        )
