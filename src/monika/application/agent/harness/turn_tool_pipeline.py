"""
File: src/monika/application/agent/harness/turn_tool_pipeline.py

Coordinates segmented tool batch execution, safety checks, guardrails, and post-tool processing in AgentHarness.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from typing import Any, Dict, List, Optional, Set

from monika.application.agent.estop import is_estop_active
from monika.application.agent.harness.post_edit_diagnostics import (
    EDIT_TOOLS,
    capture_diagnostics_baseline,
    extract_edited_paths,
    run_single_post_edit_for_result,
)
from monika.application.agent.harness.tool_batch_planner import ToolBatchPlanner
from monika.application.agent.harness.tool_repair import (
    coerce_tool_arguments,
    deep_repair_tool_arguments,
    repair_tool_arguments,
    repair_tool_name,
)
from monika.application.agent.harness.tool_scheduler import extract_media_blocks_from_tool_result
from monika.application.agent.harness.turn_failure_diagnostics import TurnFailureDiagnosticBuilder
from monika.application.agent.harness.turn_tool_guards import (
    GENERAL_PRUNE_TOOLS,
    MUTATION_FILE_TOOLS,
    REALTIME_FINANCIAL_TOOLS,
    UNTRUSTED_EXTERNAL_TOOLS,
    ToolExecutionTracking,
    ToolPipelineResult,
    _extract_mutation_target_paths,
    check_broker_reconciliation_lock,
    check_observed_state_write,
    check_submission_safety_gates,
    invoke_tool_family_quota_check,
    emit_pre_tool_call_hook,
    evaluate_guardrail_verdict,
    record_observed_state_side_effect,
)
from monika.application.agent.harness.turn_tool_postprocess import (
    serialize_prune_and_build_entry,
    update_post_execution_tracking,
)
from monika.application.agent.turn_phase_machine import TurnState
from monika.application.plugins.engine.hooks import PluginHook, get_plugin_manager
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.telemetry.tracing.spans import tool_span
from monika.core.validation.tool_response_validator import ToolResponseValidator

logger = logging.getLogger("TradingAgent.AgentHarness.TurnToolPipeline")


def _prepare_and_validate_tool_calls(
    executor: Any,
    tool_use_blocks: List[dict],
    final_text: str,
    stage_name: str,
    stage_symbol: Optional[str],
    turns: int,
    tracking: ToolExecutionTracking,
) -> List[dict]:
    prepared_calls: List[dict] = []
    for block in tool_use_blocks:
        raw_name = str(block.get("name") or "") if isinstance(block, dict) else str(getattr(block, "name", "") or "")
        raw_input = block.get("input") if isinstance(block, dict) else getattr(block, "input", {})
        t_id = block.get("id") if isinstance(block, dict) else getattr(block, "id", "")

        t_name = repair_tool_name(raw_name)
        t_input = repair_tool_arguments(raw_input)
        call_item: Dict[str, Any] = {"id": t_id, "name": t_name, "raw_name": raw_name, "input": t_input}

        tool_schema_fn = getattr(executor, "get_tool_schema", None)
        tool_schema = None
        if callable(tool_schema_fn) and not inspect.iscoroutinefunction(tool_schema_fn):
            res = tool_schema_fn(t_name)
            if isinstance(res, dict):
                tool_schema = res

        if tool_schema and isinstance(tool_schema, dict) and tool_schema.get("input_schema"):
            input_schema = tool_schema["input_schema"]
            raw_sym = stage_symbol or getattr(executor, "symbol", None)
            target_symbol_ctx = (
                raw_sym if isinstance(raw_sym, str) and raw_sym and not raw_sym.startswith("<") else None
            )
            coerce_tool_arguments(t_input, input_schema, default_symbol=target_symbol_ctx)
            schema_err = None

            try:
                import jsonschema

                jsonschema.validate(instance=t_input, schema=input_schema)
            except ImportError:
                req = input_schema.get("required", [])
                missing = [r for r in req if r not in t_input]
                if missing:
                    schema_err = f"missing required fields {missing}"
            except Exception as ve:
                schema_err = getattr(ve, "message", str(ve))

            if schema_err:
                healed = deep_repair_tool_arguments(
                    t_name,
                    t_input,
                    input_schema,
                    schema_err,
                    assistant_text=final_text or "",
                    default_symbol=target_symbol_ctx,
                )
                if healed:
                    logger.info(
                        f"[{stage_name}][AgentHarness] Auto-healed schema validation error for {t_name} "
                        f"(previously: {schema_err})"
                    )
                else:
                    diag = TurnFailureDiagnosticBuilder.from_schema_validation_error(
                        turn_number=turns,
                        tool_name=t_name,
                        tool_input=t_input if isinstance(t_input, dict) else {},
                        error_msg=str(schema_err),
                        schema=input_schema,
                    )
                    logger.warning(f"[{stage_name}] Schema validation failed for {t_name}: {schema_err}")
                    if t_name in ("submit_asset_analysis", "submit_fundamental_brief"):
                        tracking.unpersisted_validation_failures.add(t_name)
                        tracking.persisted_mandatory_tools.discard(t_name)
                    call_item["_schema_error"] = {
                        "type": "tool_result",
                        "tool_use_id": t_id,
                        "name": t_name,
                        "content": json.dumps(
                            {
                                "status": "schema_validation_error",
                                "error": f"Invalid arguments for {t_name}: {schema_err}. Fix and re-call.",
                                "expected_schema": diag.expected_schema_summary,
                                "diagnostic_directive": diag.format_directive(),
                                "_turn_failure_diagnostic": diag.to_dict(),
                            }
                        ),
                        "is_error": True,
                    }
        prepared_calls.append(call_item)

    for sub_tool in ("submit_fundamental_brief", "submit_asset_analysis"):
        sub_calls = [c for c in prepared_calls if c["name"] == sub_tool]
        if len(sub_calls) > 1 and any(len(c.get("input", {})) > 1 for c in sub_calls):
            for c in sub_calls:
                if len(c.get("input", {})) <= 1:
                    c["_superseded"] = True
    return prepared_calls


class TurnToolPipeline:
    """Executes tool calls while strictly adhering to safety invariants and guardrails."""

    @staticmethod
    async def execute_tools(
        harness: Any,
        session: Any,
        executor: Any,
        tool_use_blocks: List[dict],
        final_text: str,
        stage_name: str,
        stage_symbol: Optional[str],
        turns: int,
        effective_max_turns: int,
        tracking: ToolExecutionTracking,
        turn_state: TurnState,
        active_tools: List[dict],
        prefetch_satisfied_tools: Optional[Set[str]],
        kwargs: Dict[str, Any],
    ) -> ToolPipelineResult:
        planner = ToolBatchPlanner(registry=getattr(executor, "registry", None))
        prepared_calls = _prepare_and_validate_tool_calls(
            executor, tool_use_blocks, final_text, stage_name, stage_symbol, turns, tracking
        )

        async def _execute_single_prepared_tool(call_item: dict) -> dict:
            c_name = call_item["name"]
            c_input = call_item["input"]
            c_id = call_item["id"]

            if hasattr(harness, "repeat_tool_guard") and harness.repeat_tool_guard:
                harness.repeat_tool_guard.observe(c_name, c_input)

            if call_item.get("_superseded"):
                return {
                    "type": "tool_result",
                    "tool_use_id": c_id,
                    "name": c_name,
                    "content": json.dumps(
                        {
                            "status": "superseded",
                            "notice": "Duplicate/empty submission call superseded by substantive parallel submission in the same turn.",
                        }
                    ),
                    "is_error": False,
                }

            direct_calls = getattr(tracking, "direct_calls", None)
            if direct_calls is None:
                direct_calls = []
                tracking.direct_calls = direct_calls

            terminal_tool = (
                "submit_fundamental_brief"
                if ("fundamental" in stage_name.lower() or "stage1" in stage_name.lower())
                else (
                    "submit_asset_analysis"
                    if ("asset" in stage_name.lower() or "stage2" in stage_name.lower())
                    else None
                )
            )
            if turns >= effective_max_turns and terminal_tool and c_name != terminal_tool:
                if c_name.startswith(("get_", "read_", "search_", "inspect_", "diff_")):
                    tracking.tool_calls_made += 1
                    direct_calls.append(c_name)
                    logger.warning(
                        f"[{stage_name}][AgentHarness] Final turn read tool lockdown: blocked '{c_name}'. Forcing '{terminal_tool}'."
                    )
                    return {
                        "type": "tool_result",
                        "tool_use_id": c_id,
                        "name": c_name,
                        "content": json.dumps(
                            {
                                "status": "read_tools_disabled",
                                "error": f"Read tools are strictly disabled on final turn {turns}/{effective_max_turns}. You MUST call '{terminal_tool}' immediately with your synthesized analysis.",
                            }
                        ),
                        "is_error": True,
                    }

            mandatory_fn = getattr(harness, "get_mandatory_tool_for_stage", None)
            raw_mandatory = mandatory_fn(stage_name) if callable(mandatory_fn) else None
            mandatory_stage_tool = raw_mandatory if isinstance(raw_mandatory, str) else None

            if call_item.get("_schema_error"):
                tracking.tool_calls_made += 1
                direct_calls.append(c_name)
                if mandatory_stage_tool and c_name == mandatory_stage_tool:
                    tracking.unpersisted_validation_failures.add(c_name)
                    tracking.persisted_mandatory_tools.discard(c_name)
                elif not mandatory_stage_tool and c_name in ("submit_fundamental_brief", "submit_asset_analysis"):
                    tracking.unpersisted_validation_failures.add(c_name)
                    tracking.persisted_mandatory_tools.discard(c_name)
                else:
                    harness.guardrail_controller.record_denial()
                return call_item["_schema_error"]

            guard_err = evaluate_guardrail_verdict(
                harness,
                c_name,
                c_input,
                c_id,
                stage_name,
                turns,
                mandatory_stage_tool,
                tracking,
                direct_calls,
                prefetch_satisfied_tools,
                kwargs,
            )
            if guard_err is not None:
                return guard_err

            suppress_threshold = int(harness.settings.get("repeat_tool_suppress_threshold", 2))
            if c_name in ("calculate_position_size", "calculate_size", "get_optimal_intraday_levels"):
                suppress_threshold = max(suppress_threshold, 4)
            call_sig = harness.compute_tool_signature(c_name, c_input)
            tracking.total_sig_counts[call_sig] = tracking.total_sig_counts.get(call_sig, 0) + 1
            if call_sig == tracking.consecutive_tool_sig:
                tracking.repeated_tool_count += 1
            else:
                tracking.consecutive_tool_sig = call_sig
                tracking.repeated_tool_count = 1
            recent_repeats = tracking.sliding_window_sigs.count(call_sig)

            try:
                canonical_args = json.dumps(c_input, sort_keys=True)
            except Exception:
                canonical_args = str(c_input)

            if (
                tracking.repeated_tool_count >= suppress_threshold
                or recent_repeats >= suppress_threshold
                or tracking.total_sig_counts[call_sig] >= (suppress_threshold + 1)
            ):
                logger.warning(
                    f"[{stage_name}][AgentHarness] Anti-Oscillation: Suppressing repeated call for '{c_name}' "
                    f"(consecutive={tracking.repeated_tool_count}, recent={recent_repeats}, total={tracking.total_sig_counts[call_sig]})"
                )
                tracking.tool_calls_made += 1
                tracking.called_tools.add(c_name)
                direct_calls.append(c_name)
                return {
                    "type": "tool_result",
                    "tool_use_id": c_id,
                    "name": c_name,
                    "content": json.dumps(
                        {
                            "status": "already_executed",
                            "notice": (
                                f"Tool '{c_name}' with identical parameters was already executed {tracking.repeated_tool_count} time(s). "
                                f"Arguments: {canonical_args}. "
                                f"Do not repeat identical calls. Synthesize data already collected and conclude analysis."
                            ),
                        }
                    ),
                }

            needs_repeat_advisory = (
                tracking.repeated_tool_count >= 2 or recent_repeats >= 1 or tracking.total_sig_counts[call_sig] >= 2
            )
            tracking.sliding_window_sigs.append(call_sig)

            from monika.core.security.tool_classification import format_scoped_tool_call

            max_q = (harness.settings.get("family_quotas") or {}).get(c_name)
            allowed, quota_warn = invoke_tool_family_quota_check(
                harness.compactor, c_name, direct_calls, max_quota=max_q, tool_args=c_input
            )
            direct_calls.append(format_scoped_tool_call(c_name, c_input))
            if not allowed:
                logger.warning(f"[{stage_name}][AgentHarness] Tool Family Quota Exceeded for '{c_name}': {quota_warn}")
                tracking.tool_calls_made += 1
                tracking.called_tools.add(c_name)
                return {
                    "type": "tool_result",
                    "tool_use_id": c_id,
                    "name": c_name,
                    "content": json.dumps({"status": "quota_exceeded", "notice": quota_warn}),
                }

            sub_err = check_submission_safety_gates(
                harness, c_name, c_input, c_id, stage_name, stage_symbol, turns, tracking, prefetch_satisfied_tools
            )
            if sub_err is not None:
                return sub_err

            if is_estop_active():
                logger.critical(
                    f"[{stage_name}][AgentHarness] ESTOP detected before executing tool '{c_name}'. Aborting tool execution."
                )
                return {
                    "type": "tool_result",
                    "tool_use_id": c_id,
                    "name": c_name,
                    "content": json.dumps({"error": "ESTOP is active. All tool executions are halted."}),
                    "is_error": True,
                }

            await harness._log_tool_call(session, stage_name, c_name, c_input, {"status": "PENDING_EXECUTION"})
            tracking.tool_calls_made += 1

            is_read_tool = (
                c_name.startswith(("get_", "fetch_", "calc_", "calculate_")) and c_name not in REALTIME_FINANCIAL_TOOLS
            )
            res_obj: Any = None
            if is_read_tool:
                cached_val = harness.replay_cache.get(c_name, c_input)
                if cached_val is not None:
                    logger.info(f"[{stage_name}][AgentHarness] ReadOnlyReplayCache HIT for '{c_name}'")
                    res_obj = cached_val

            if res_obj is None:
                res_obj = check_observed_state_write(
                    getattr(harness, "fs_observation_gate", None),
                    c_name,
                    c_input,
                    stage_name=stage_name,
                    session_id=turn_state.session_id,
                )

            journal = getattr(harness, "journal", None)
            if res_obj is None:
                res_obj = check_broker_reconciliation_lock(
                    journal, c_name, turn_state.session_id, stage_name=stage_name
                )

            if res_obj is None:
                try:
                    if journal:
                        journal.record_tool_dispatched(turn_state.turn_id, turn_state.session_id, c_id, c_name, c_input)
                    hook_block = await emit_pre_tool_call_hook(
                        c_name, c_input, stage_name=stage_name, plugin_mgr_fn=get_plugin_manager
                    )
                    if hook_block is not None:
                        res_obj = hook_block
                    else:
                        edit_baselines = (
                            await capture_diagnostics_baseline(extract_edited_paths(c_name, c_input))
                            if c_name in EDIT_TOOLS
                            else None
                        )
                        with tool_span(c_name, symbol=stage_symbol):
                            res_obj = await executor.execute(c_name, c_input)
                        from monika.application.analysis.tools.composite_tools import COMPOSITE_BUNDLE_SUBTOOLS_MAP

                        if c_name in COMPOSITE_BUNDLE_SUBTOOLS_MAP:
                            tracking.called_tools.update(COMPOSITE_BUNDLE_SUBTOOLS_MAP[c_name])
                        if hasattr(executor, "called_tools"):
                            tracking.called_tools.update(executor.called_tools)

                        res_obj = await run_single_post_edit_for_result(
                            c_name, c_input, res_obj, baselines=edit_baselines, stage_name=stage_name
                        )
                        plugin_mgr = get_plugin_manager()
                        for hook_ev in (PluginHook.POST_TOOL_CALL, PluginHook.ON_TOOL_EXECUTION):
                            await plugin_mgr.emit(
                                hook_ev, tool_name=c_name, args=c_input, result=res_obj, stage_name=stage_name
                            )
                        if is_read_tool and isinstance(res_obj, dict) and "error" not in res_obj:
                            harness.replay_cache.put(c_name, c_input, res_obj)
                except Exception as ex:
                    logger.error(f"[{stage_name}][AgentHarness] Tool execution exception in '{c_name}': {ex}")
                    res_obj = {"error": f"Tool execution failed: {str(ex)}", "tool": c_name}

            from monika.core.security.tool_classification import is_tool_error_payload

            await harness._log_tool_call(session, stage_name, c_name, c_input, res_obj)
            is_tool_err = is_tool_error_payload(res_obj)
            res_obj = update_post_execution_tracking(
                harness, c_name, c_input, c_id, res_obj, is_tool_err, turns, tracking, turn_state, active_tools
            )
            return serialize_prune_and_build_entry(
                harness,
                c_name,
                c_input,
                c_id,
                res_obj,
                is_tool_err,
                stage_name,
                call_sig,
                canonical_args,
                needs_repeat_advisory,
                tracking,
                extract_media_fn=extract_media_blocks_from_tool_result,
                validator_cls=ToolResponseValidator,
                scanner_cls=PromptInjectionScanner,
            )

        tool_results: List[dict] = []
        for seg_type, batch in planner.plan_segments(prepared_calls):
            if seg_type == "parallel" and len(batch) > 1:
                raw_results = await asyncio.gather(
                    *[_execute_single_prepared_tool(tc) for tc in batch], return_exceptions=True
                )
                for idx, res in enumerate(raw_results):
                    if isinstance(res, BaseException):
                        tc = batch[idx]
                        logger.error(f"[{stage_name}][AgentHarness] Parallel tool {tc.get('name')} failed: {res}")
                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tc.get("id", ""),
                                "content": json.dumps({"status": "execution_error", "error": str(res)}),
                                "is_error": True,
                            }
                        )
                    else:
                        tool_results.append(res)
            else:
                for tc in batch:
                    try:
                        tool_results.append(await _execute_single_prepared_tool(tc))
                    except Exception as ex:
                        logger.error(f"[{stage_name}][AgentHarness] Sequential tool {tc.get('name')} failed: {ex}")
                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tc.get("id", ""),
                                "content": json.dumps({"status": "execution_error", "error": str(ex)}),
                                "is_error": True,
                            }
                        )

        return ToolPipelineResult(
            tool_results=tool_results,
            tool_calls_made=tracking.tool_calls_made,
            consecutive_tool_sig=tracking.consecutive_tool_sig,
            repeated_tool_count=tracking.repeated_tool_count,
        )


__all__ = [
    "GENERAL_PRUNE_TOOLS",
    "MUTATION_FILE_TOOLS",
    "REALTIME_FINANCIAL_TOOLS",
    "ToolExecutionTracking",
    "ToolPipelineResult",
    "TurnToolPipeline",
    "UNTRUSTED_EXTERNAL_TOOLS",
    "_extract_mutation_target_paths",
    "check_broker_reconciliation_lock",
    "check_observed_state_write",
    "emit_pre_tool_call_hook",
    "record_observed_state_side_effect",
]
