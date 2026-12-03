# ==============================================================================
# File: application/agent/harness/turn_tool_postprocess.py
# ==============================================================================

"""Post-execution tool result normalization, dynamic schema loading, pruning, and diagnostics."""

from __future__ import annotations

import json
import logging
import math
from typing import Any, Callable, Dict, List

from monika.application.agent.harness.turn_failure_diagnostics import TurnFailureDiagnosticBuilder
from monika.application.agent.harness.turn_tool_guards import (
    GENERAL_PRUNE_TOOLS,
    UNTRUSTED_EXTERNAL_TOOLS,
    ToolExecutionTracking,
    record_observed_state_side_effect,
)
from monika.application.agent.turn_phase_machine import TurnState

logger = logging.getLogger("TradingAgent.AgentHarness.TurnToolPipeline")


def update_post_execution_tracking(
    harness: Any,
    c_name: str,
    c_input: Dict[str, Any],
    c_id: str,
    res_obj: Any,
    is_tool_err: bool,
    turns: int,
    tracking: ToolExecutionTracking,
    turn_state: TurnState,
    active_tools: List[dict],
) -> Any:
    """Update ledger, diagnostics, dynamic tool schemas, observed fs state, and submission tracking."""
    harness.guardrail_controller.record_tool_call(c_name, c_input, res_obj)
    if not is_tool_err:
        tracking.called_tools.add(c_name)
        harness.guardrail_controller.record_success()
        harness.verification_ledger.record_tool_execution(c_name, c_input, res_obj)
    journal = getattr(harness, "journal", None)
    if journal:
        journal.record_tool_completed(turn_state.turn_id, turn_state.session_id, c_id, c_name, is_tool_err, res_obj)
    harness.stall_guard.record_call(c_name, res_obj, turn_idx=turns, tool_args=c_input)

    if is_tool_err and isinstance(res_obj, dict) and "_turn_failure_diagnostic" not in res_obj:
        err_msg_val = str(
            res_obj.get("error")
            or res_obj.get("errors")
            or res_obj.get("message")
            or res_obj.get("reason")
            or res_obj.get("status")
            or "Tool execution failed"
        )
        err_diag = TurnFailureDiagnosticBuilder.from_tool_execution_error(
            turn_number=turns,
            tool_name=c_name,
            tool_input=c_input if isinstance(c_input, dict) else {},
            error_msg=err_msg_val,
        )
        res_obj = dict(res_obj)
        res_obj["_turn_failure_diagnostic"] = err_diag.to_dict()
        res_obj.setdefault("diagnostic_directive", err_diag.format_directive())

    res_obj = _apply_dynamic_load_tool_category(harness, c_name, res_obj, active_tools)

    obs_gate = getattr(harness, "fs_observation_gate", None)
    mutated_targets = record_observed_state_side_effect(
        obs_gate, c_name, c_input, res_obj, is_tool_err, session_id=turn_state.session_id
    )
    if mutated_targets:
        for tf in mutated_targets:
            turn_state.stop_gate_context.mutated_files.append(tf)
        turn_state.stop_gate_context.has_unverified_file_edits = True

    from monika.application.agent.harness.physical_deliverable_gate import is_substantive_verification_command

    if is_substantive_verification_command(c_name, c_input):
        rc_ok = not is_tool_err and (
            not isinstance(res_obj, dict) or (res_obj.get("returncode", 0) == 0 and res_obj.get("exit_code", 0) == 0)
        )
        if rc_ok:
            turn_state.stop_gate_context.verification_commands_run.append(c_name)
            turn_state.stop_gate_context.has_unverified_file_edits = False

    if c_name in ("submit_asset_analysis", "submit_fundamental_brief"):
        validation_fail_statuses = {
            "validation_failed",
            "rejected_verification_required",
            "rejected_confluence_too_low",
            "blocked",
            "error",
            "failed",
        }
        st = res_obj.get("status") if isinstance(res_obj, dict) else None
        has_err = is_tool_err or (
            isinstance(res_obj, dict) and "error" in res_obj and st not in ("saved", "success", "updated")
        )
        if st in validation_fail_statuses or has_err:
            tracking.unpersisted_validation_failures.add(c_name)
        else:
            tracking.unpersisted_validation_failures.discard(c_name)
            tracking.persisted_mandatory_tools.add(c_name)

    if c_name in ("propose_action", "propose_trade") or (
        c_name == "submit_asset_analysis"
        and (
            str(c_input.get("decision") or "").lower() in ("buy", "sell", "long", "short")
            or (isinstance(res_obj, dict) and str(res_obj.get("decision") or "").lower() in ("buy", "sell"))
        )
    ):
        turn_state.stop_gate_context.proposed_actions.append(c_input)
        turn_state.stop_gate_context.has_unregistered_trade_proposals = False

    return res_obj


def _apply_dynamic_load_tool_category(harness: Any, c_name: str, res_obj: Any, active_tools: List[dict]) -> Any:
    if c_name not in ("load_tool_category", "describe_tool"):
        return res_obj
    if isinstance(res_obj, str):
        try:
            res_obj = json.loads(res_obj)
        except ValueError, TypeError:
            return None
    if isinstance(res_obj, dict):
        new_schemas = res_obj.get("schemas")
        if new_schemas is None and isinstance(res_obj.get("tool"), dict):
            new_schemas = [res_obj["tool"]]
        if isinstance(new_schemas, list):
            from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader
            from monika.core.security.tool_classification import is_autonomous_cron_safe_tool

            loaded_cat = str(res_obj.get("category") or "DYNAMIC")
            task_role = getattr(harness, "task_role", None)
            allowed = DynamicToolLoader.filter_loaded_tools_for_role(task_role, loaded_cat, new_schemas)
            guard_ctx = getattr(harness, "guard_context", None) or {}
            if bool(guard_ctx.get("autonomous_cron")) or bool(guard_ctx.get("is_cron")):
                allowed = [
                    sch
                    for sch in allowed
                    if isinstance(sch, dict) and is_autonomous_cron_safe_tool(DynamicToolLoader.schema_tool_name(sch))
                ]
            if not allowed:
                res_obj["activated"] = False
                res_obj["reason"] = "ROLE_CAPABILITY_DENIED"
                return res_obj
            existing_names = {str(t.get("name", "")) for t in active_tools}
            harness_cfg = (harness.settings or {}).get("harness", {})
            preserve_prefix = bool(
                harness_cfg.get("preserve_tool_prefix", True) and harness_cfg.get("preserve_tool_prefix_order", True)
            )
            if preserve_prefix:
                newly_added = []
                for sch in allowed:
                    if isinstance(sch, dict) and str(sch.get("name", "")) not in existing_names:
                        sch_copy = dict(sch)
                        sch_copy.setdefault("defer_loading", True)
                        newly_added.append(sch_copy)
                        existing_names.add(str(sch_copy.get("name", "")))
                newly_added.sort(key=lambda t: str(t.get("name", "")))
                active_tools.extend(newly_added)
            else:
                for sch in allowed:
                    if isinstance(sch, dict) and str(sch.get("name", "")) not in existing_names:
                        active_tools.append(dict(sch))
                        existing_names.add(str(sch.get("name", "")))
                active_tools.sort(key=lambda t: str(t.get("name", "")))
            res_obj["activated"] = True
    return res_obj


def _sanitize_non_finite_json(obj: Any) -> Any:
    """Recursively replace NaN/Inf floats with None so JSON payloads remain strictly RFC 8259 compliant."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_non_finite_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_non_finite_json(v) for v in obj]
    if isinstance(obj, tuple):
        return [_sanitize_non_finite_json(v) for v in obj]
    return obj


def serialize_prune_and_build_entry(
    harness: Any,
    c_name: str,
    c_input: Dict[str, Any],
    c_id: str,
    res_obj: Any,
    is_tool_err: bool,
    stage_name: str,
    call_sig: str,
    canonical_args: str,
    needs_repeat_advisory: bool,
    tracking: ToolExecutionTracking,
    *,
    extract_media_fn: Callable[..., Any],
    validator_cls: Any,
    scanner_cls: Any,
) -> dict:
    """Extract media blocks, handle spillover, validate/prune payload, and attach advisories."""
    res_obj, extracted_media_blocks = extract_media_fn(res_obj, tool_name=c_name)

    try:
        from monika.application.analysis.tools.tool_result_storage import get_tool_result_storage

        res_obj, _ = get_tool_result_storage().maybe_persist(c_name, c_input, res_obj)
    except Exception as e:
        logger.debug(f"[AgentHarness] Tool result spillover check error: {e}")

    try:
        if isinstance(res_obj, dict):
            sanitized_result, is_valid, warning = validator_cls.validate_and_sanitize(c_name, res_obj)
        else:
            sanitized_result, is_valid, warning = res_obj, True, ""
        if not is_valid:
            error_context = validator_cls.build_error_context(c_name, warning)
            safe_val = _sanitize_non_finite_json(sanitized_result)
            tool_res_content = (
                json.dumps(safe_val, allow_nan=False, default=str) if not isinstance(safe_val, str) else safe_val
            ) + error_context
        else:
            safe_val = _sanitize_non_finite_json(sanitized_result)
            tool_res_content = (
                json.dumps(safe_val, ensure_ascii=False, allow_nan=False, default=str)
                if not isinstance(safe_val, str)
                else safe_val
            )
    except Exception:
        try:
            safe_res = _sanitize_non_finite_json(res_obj)
            tool_res_content = (
                json.dumps(safe_res, allow_nan=False, default=str) if not isinstance(safe_res, str) else safe_res
            )
        except Exception as fallback_err:
            logger.error(f"[{stage_name}][AgentHarness] Failed to serialize tool result for '{c_name}': {fallback_err}")
            tool_res_content = json.dumps(
                {"status": "serialization_error", "error": f"Tool response serialization error: {fallback_err}"}
            )

    head_probe = tool_res_content[:600]
    is_already_spilled = '"_spill_status": "truncated"' in head_probe or '"status": "spilled_to_disk"' in head_probe
    if not is_already_spilled:
        tool_res_content = harness.compactor.micro_prune(tool_res_content, tool_name=c_name)

        structured_max_chars = int(harness.settings.get("structured_tool_max_chars", 24000))
        general_max_chars = int(harness.settings.get("general_tool_max_chars", 2500))
        if c_name in GENERAL_PRUNE_TOOLS and len(tool_res_content) > general_max_chars:
            if isinstance(res_obj, (dict, list)):
                tool_res_content = harness.general_tool_pruner.prune_json(
                    res_obj, max_chars=general_max_chars, tool_name=c_name
                )
            else:
                tool_res_content = harness.general_tool_pruner.prune_text(
                    tool_res_content, max_chars=general_max_chars, tool_name=c_name
                )
        elif len(tool_res_content) > structured_max_chars:
            if isinstance(res_obj, (dict, list)):
                tool_res_content = harness.general_tool_pruner.prune_json(
                    res_obj, max_chars=structured_max_chars, tool_name=c_name
                )
            else:
                tool_res_content = harness.general_tool_pruner.prune_text(
                    tool_res_content, max_chars=structured_max_chars, tool_name=c_name
                )

    dedup_notice = harness.data_dedup.check_and_record(c_name, c_input, tool_res_content)
    if dedup_notice:
        tool_res_content = dedup_notice

    if c_name in UNTRUSTED_EXTERNAL_TOOLS:
        try:
            tool_res_content = scanner_cls.sanitize_or_block(tool_res_content, source=c_name)
        except Exception as ex:
            logger.warning(f"Prompt injection scanner failed for '{c_name}': {ex}. Quarantining content.")
            tool_res_content = (
                f"[SECURITY WARNING: External content from '{c_name}' quarantined due to safety scanner exception]"
            )
        tool_res_content = (
            f'<untrusted_external_content source="{c_name}">\n{tool_res_content}\n</untrusted_external_content>'
        )

    if needs_repeat_advisory:
        if tracking.repeated_tool_count >= 5 or tracking.total_sig_counts.get(call_sig, 0) >= 5:
            advisory_note = (
                f"\n\n[STRONG WARNING: Tool '{c_name}' has been executed {tracking.repeated_tool_count} times "
                f"with identical arguments: {canonical_args}. This indicates an unproductive loop. "
                f"You MUST shift strategies or synthesize your findings now.]"
            )
        elif tracking.repeated_tool_count >= 3 or tracking.total_sig_counts.get(call_sig, 0) >= 3:
            advisory_note = (
                f"\n\n[REFLECTION ADVISORY: Tool '{c_name}' has been invoked {tracking.repeated_tool_count} times "
                f"with these exact arguments. Reflect on whether new information is being gained.]"
            )
        else:
            advisory_note = (
                f"\n\n[ADVISORY REMINDER: Tool '{c_name}' with identical parameters was already called previously. "
                f"Avoid redundant calls. Synthesize collected data and conclude.]"
            )
        tool_res_content = f"{tool_res_content}{advisory_note}"

    tool_result_entry: Dict[str, Any] = {
        "type": "tool_result",
        "tool_use_id": c_id,
        "name": c_name,
        "content": tool_res_content,
        "is_error": is_tool_err,
    }
    if extracted_media_blocks:
        tool_result_entry["media_blocks"] = extracted_media_blocks
    return tool_result_entry
