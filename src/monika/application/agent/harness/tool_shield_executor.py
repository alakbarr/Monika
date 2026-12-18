# ==============================================================================
# Package: monika.application.agent.harness
# File: tool_shield_executor.py
# ==============================================================================

"""
Financial-Shielded Tool Executor, Proposal Sizing Auditor, Schema Validator, & Side-Effect Recorder.
Wraps broker-mutating tools in asyncio.shield(), verifies/recalculates position sizing on
submit_asset_analysis, validates/repairs tool schemas, and records guardrail/FS side effects.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from typing import Any, Dict, List, Optional, Set

from monika.application.agent.harness.physical_deliverable_gate import is_substantive_verification_command
from monika.application.agent.harness.tool_repair import coerce_tool_arguments, deep_repair_tool_arguments
from monika.application.agent.harness.tool_scheduler import (
    PlannedToolCall,
    ToolCallOutcome,
    ToolCallRecovery,
    extract_media_blocks_from_tool_result,
)
from monika.application.agent.harness.turn_failure_diagnostics import TurnFailureDiagnosticBuilder
from monika.application.agent.harness.turn_tool_guards import record_observed_state_side_effect
from monika.application.analysis.tools.tool_guardrails import ReadBeforeMutateGuard
from monika.core.security.tool_classification import (
    FILE_WRITE_TOOLS,
    is_broker_write_tool,
    is_tool_error_payload,
    unwrap_deferred_tool_call,
)

logger = logging.getLogger("Monika.Application.Agent.ToolShieldExecutor")


class ToolShieldExecutor:
    """Executes individual tool calls under financial shielding and records success side effects."""

    @staticmethod
    async def recalculate_proposal_sizing_if_needed(
        harness: Any,
        active_exec: Any,
        arguments: Dict[str, Any],
    ) -> None:
        decision_val = str(arguments.get("decision") or "").lower()
        if decision_val not in ("buy", "sell", "long", "short"):
            return
        target_sym = str(arguments.get("symbol") or getattr(active_exec, "symbol", "") or "").upper()
        try:
            prop_entry_f = float(arguments["entry_price"]) if arguments.get("entry_price") is not None else None
            prop_sl_f = float(arguments["stop_loss"]) if arguments.get("stop_loss") is not None else None
            prop_tp_f = float(arguments["take_profit"]) if arguments.get("take_profit") is not None else None
            prop_lot_f = float(arguments["lot_size"]) if arguments.get("lot_size") is not None else None
        except ValueError, TypeError:
            prop_entry_f = prop_sl_f = prop_tp_f = prop_lot_f = None

        is_intact, _ = harness.verification_ledger.verify_proposal_integrity(
            target_sym,
            entry_price=prop_entry_f,
            stop_loss=prop_sl_f,
            take_profit=prop_tp_f,
            lot_size=prop_lot_f,
        )
        if not is_intact and prop_sl_f is not None:
            try:
                from monika.domain.risk.position_sizing import calculate_lot_size

                recalc_session = getattr(active_exec, "session", None)
                recalc_entry = prop_entry_f
                if recalc_entry is None and recalc_session is not None:
                    from monika.core.container import resolve_port
                    from monika.core.primitives.clock import now as get_clock_now
                    from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

                    recalc_entry = await resolve_port(
                        "agent_runtime_store", AgentRuntimeStorePort
                    ).get_latest_close_price(
                        tx=recalc_session,
                        symbol=target_sym,
                        as_of=get_clock_now(),
                    )
                if target_sym and recalc_entry is not None:
                    sizing_res = await calculate_lot_size(
                        symbol=target_sym,
                        entry_price=recalc_entry,
                        stop_loss=float(prop_sl_f),
                        direction=decision_val,
                        session=recalc_session,
                        settings=harness.settings,
                    )
                    rec_lots = (
                        sizing_res.get("recommended_lots") if sizing_res and sizing_res.get("is_valid", True) else None
                    )
                    if rec_lots is not None:
                        harness.verification_ledger.record_tool_execution(
                            "calculate_position_size",
                            {
                                "symbol": target_sym,
                                "entry_price": recalc_entry,
                                "stop_loss": float(prop_sl_f),
                                "take_profit": float(prop_tp_f) if prop_tp_f is not None else None,
                                "lot_size": float(rec_lots),
                            },
                            sizing_res,
                        )
                        is_intact, _ = harness.verification_ledger.verify_proposal_integrity(
                            target_sym,
                            entry_price=recalc_entry,
                            stop_loss=prop_sl_f,
                            take_profit=prop_tp_f,
                            lot_size=float(rec_lots),
                        )
                        if is_intact:
                            arguments["lot_size"] = float(rec_lots)
                            logger.info(
                                f"[UnifiedAgentLoop] Auto-recalculated position sizing for {target_sym} on SL deviation: {rec_lots} lots"
                            )
            except Exception as e:
                logger.warning(f"[UnifiedAgentLoop] Dynamic sizing recalculation failed for {target_sym}: {e}")

        if not is_intact and target_sym:
            logger.warning(
                f"[UnifiedAgentLoop] Proposal for {target_sym} submitted without verified calculate_position_size evidence in ledger."
            )

    @classmethod
    async def execute_tool_with_financial_shield(
        cls,
        harness: Any,
        call_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        session: Optional[Any] = None,
        interrupted_tracker: Optional[List[Dict[str, Any]]] = None,
        loop_executor: Optional[Any] = None,
    ) -> ToolCallOutcome:
        """Execute tool call under asyncio.shield when broker-mutating, returning structured outcome."""
        eff_name, eff_args = unwrap_deferred_tool_call(tool_name, arguments)
        is_protected = is_broker_write_tool(eff_name)
        active_exec = loop_executor if loop_executor is not None else harness.tool_executor
        if active_exec is not None and eff_name in {
            "delegate_task",
            "dispatch_agent_directive",
            "orchestrate_agent_swarm",
            "broadcast_agent_directive",
        }:
            try:
                setattr(active_exec, "_active_harness_ref", harness)
                setattr(active_exec, "_active_surface_ref", getattr(harness, "_active_surface", None))
            except Exception:
                logger.debug("Unable to bind harness refs on executor %s", type(active_exec).__name__)
        if (
            active_exec is not None
            and eff_name in ("enter_plan_mode", "exit_plan_mode")
            and getattr(active_exec, "plan_mode_guard", None) is None
        ):
            plan_guard = getattr(getattr(harness, "guardrail_controller", None), "plan_mode", None)
            if plan_guard is not None:
                try:
                    setattr(active_exec, "plan_mode_guard", plan_guard)
                except Exception:
                    logger.debug("Unable to bind plan_mode_guard on executor %s", type(active_exec).__name__)

        async def _run() -> Any:
            if active_exec is not None:
                if hasattr(active_exec, "execute"):
                    sig = inspect.signature(active_exec.execute)
                    if "session" in sig.parameters:
                        return await active_exec.execute(tool_name, arguments, session=session)
                    return await active_exec.execute(tool_name, arguments)
                if callable(active_exec):
                    res_call = active_exec(tool_name, arguments)
                    return await res_call if inspect.isawaitable(res_call) else res_call
            elif session is not None:
                from monika.application.analysis.tools.tool_executor import ToolExecutor

                return await ToolExecutor(session).execute(tool_name, arguments)
            elif tool_name == "propose_action":
                from monika.application.analysis.tools.handlers.position_mgmt import handle_propose_action

                return await handle_propose_action(arguments if isinstance(arguments, dict) else {}, session=None)
            return {"status": "error", "message": f"Tool executor not available for {tool_name}"}

        try:
            if eff_name == "submit_asset_analysis" and isinstance(eff_args, dict):
                prev_lot = eff_args.get("lot_size")
                await cls.recalculate_proposal_sizing_if_needed(harness, active_exec, eff_args)
                if eff_args.get("lot_size") != prev_lot and isinstance(arguments, dict):
                    if tool_name.strip().lower() == "invoke_deferred_tool" and isinstance(
                        arguments.get("arguments"), dict
                    ):
                        arguments["arguments"]["lot_size"] = eff_args["lot_size"]
                    else:
                        arguments["lot_size"] = eff_args["lot_size"]

            res = await (asyncio.shield(_run()) if is_protected else _run())
            is_err = is_tool_error_payload(res)
            cleaned_res, media_blocks = extract_media_blocks_from_tool_result(res, tool_name=eff_name)
            res_dict = cleaned_res if isinstance(cleaned_res, dict) else {"content": str(cleaned_res)}
            if not is_err:
                harness.verification_ledger.record_tool_execution(
                    eff_name,
                    eff_args,
                    res_dict,
                )
            content_str = json.dumps(cleaned_res) if isinstance(cleaned_res, (dict, list)) else str(cleaned_res)
            return ToolCallOutcome(
                call_id=call_id,
                name=tool_name,
                content=content_str,
                is_error=is_err,
                media_blocks=media_blocks,
            )
        except asyncio.CancelledError:
            logger.warning(
                f"[UnifiedAgentLoop] Financial tool '{tool_name}' ({call_id}) interrupted in-flight by cancellation."
            )
            if interrupted_tracker is not None:
                interrupted_tracker.append({"call_id": call_id, "name": tool_name, "arguments": arguments})
            raise
        except Exception as ex:
            logger.error(f"[UnifiedAgentLoop] Tool '{tool_name}' raised execution exception: {ex}")
            return ToolCallOutcome(
                call_id=call_id,
                name=tool_name,
                content=f"Tool execution failed: {ex}",
                is_error=True,
                error_code="EXECUTION_EXCEPTION",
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
        """Update guardrail tracking, stop-gate context, and duplicate advisories on tool success."""
        call_args = call.arguments if isinstance(call.arguments, dict) else {}
        eff_name, eff_args = unwrap_deferred_tool_call(call.name, call_args)
        harness.guardrail_controller.record_tool_call(eff_name, eff_args)
        harness.guardrail_controller.record_success()
        is_mutating_file_tool = (
            eff_name in FILE_WRITE_TOOLS
            or eff_name in ReadBeforeMutateGuard.MUTATION_TOOLS
            or (
                eff_name == "file_tools"
                and str(eff_args.get("action") or "").lower()
                in ("write", "edit", "patch", "replace", "delete", "append", "mkdir", "move", "rename")
            )
        )
        res_obj: object = None
        if outcome.content:
            try:
                res_obj = json.loads(outcome.content)
            except ValueError, TypeError:
                res_obj = None

        obs_mutated = record_observed_state_side_effect(
            getattr(harness, "fs_observation_gate", None),
            eff_name,
            eff_args,
            res_obj,
            outcome.is_error,
            session_id=getattr(turn_state, "session_id", None),
        )
        if obs_mutated or is_mutating_file_tool:
            mutated_paths = list(obs_mutated)
            for p_extra in harness._extract_target_paths(eff_name, eff_args):
                if p_extra not in mutated_paths:
                    mutated_paths.append(p_extra)
            for mp in mutated_paths:
                if mp not in turn_state.stop_gate_context.mutated_files:
                    turn_state.stop_gate_context.mutated_files.append(mp)
            if mutated_paths:
                turn_state.stop_gate_context.has_unverified_file_edits = True

        if is_substantive_verification_command(eff_name, eff_args):
            rc_ok = not outcome.is_error and (
                not isinstance(res_obj, dict)
                or (
                    res_obj.get("returncode", 0) == 0
                    and res_obj.get("exit_code", 0) == 0
                    and res_obj.get("passed", True) is not False
                    and res_obj.get("success", True) is not False
                    and str(res_obj.get("status") or "").lower() not in ("failed", "error", "blocked")
                )
            )
            if rc_ok:
                turn_state.stop_gate_context.verification_commands_run.append(eff_name)
                turn_state.stop_gate_context.has_unverified_file_edits = False

        if eff_name in ("propose_action", "propose_trade") or (
            eff_name == "submit_asset_analysis"
            and (
                str(eff_args.get("decision") or "").lower() in ("buy", "sell", "long", "short")
                or (
                    isinstance(res_obj, dict)
                    and str(res_obj.get("decision") or "").lower() in ("buy", "sell", "long", "short")
                )
            )
        ):
            turn_state.stop_gate_context.proposed_actions.append(eff_args)
            turn_state.stop_gate_context.has_unregistered_trade_proposals = False

        seen_signatures.add(sig)
        signature_counts[sig] = call_count
        if 2 <= call_count < repeat_suppress_threshold:
            return ToolCallOutcome(
                call_id=outcome.call_id,
                name=outcome.name,
                content=(
                    f"{outcome.content}\n[ADVISORY REMINDER: Tool '{call.name}' was already called with identical "
                    "parameters. Synthesize prior results before retrying.]"
                ),
                is_error=outcome.is_error,
                error_code=outcome.error_code,
            )
        return outcome

    @staticmethod
    async def validate_schema_and_repair(
        harness: Any,
        call: PlannedToolCall,
        args_dict: Dict[str, Any],
        active_exec: Any,
        dynamic_tool_schemas: Optional[Dict[str, Dict[str, Any]]],
        turns: int,
        stage_ctx: str,
        unpersisted_validation_failures: Set[str],
        recovery: ToolCallRecovery,
        assistant_text: str,
        target_symbol: Optional[str],
        deferred_batch_denials: Optional[List[str]] = None,
    ) -> Optional[ToolCallOutcome]:
        schema: Any = None
        if active_exec is not None and hasattr(active_exec, "get_tool_schema"):
            schema = active_exec.get_tool_schema(call.name)
            if inspect.isawaitable(schema):
                schema = await schema
        if not isinstance(schema, dict) and dynamic_tool_schemas:
            schema = dynamic_tool_schemas.get(call.name)
        if not isinstance(schema, dict):
            return None

        raw_inner = schema.get("input_schema")
        if not isinstance(raw_inner, dict):
            fn_block = schema.get("function")
            raw_inner = fn_block.get("parameters") if isinstance(fn_block, dict) else None
        if not isinstance(raw_inner, dict):
            params_block = schema.get("parameters")
            raw_inner = params_block if isinstance(params_block, dict) else None
        input_schema: Dict[str, Any] = raw_inner if isinstance(raw_inner, dict) else schema
        coerce_tool_arguments(args_dict, input_schema, default_symbol=target_symbol)
        schema_err: Optional[str] = None
        try:
            import jsonschema

            jsonschema.validate(instance=args_dict, schema=input_schema)
        except ImportError:
            req = input_schema.get("required") or []
            if isinstance(req, (list, tuple)):
                missing_fields = [k for k in req if k not in args_dict]
                if missing_fields:
                    schema_err = f"Missing required fields: {missing_fields}"
        except Exception as ve:
            schema_err = str(getattr(ve, "message", ve))

        if schema_err and deep_repair_tool_arguments(
            call.name,
            args_dict,
            input_schema,
            schema_err,
            assistant_text=assistant_text,
            default_symbol=target_symbol,
        ):
            schema_err = None

        if not schema_err:
            return None

        diag = TurnFailureDiagnosticBuilder.from_schema_validation_error(
            turn_number=turns,
            tool_name=call.name,
            tool_input=args_dict,
            error_msg=schema_err,
            schema=input_schema,
        )
        recovery.mark_dispatched(call.call_id)
        recovery.mark_completed(call.call_id)
        if harness._is_mandatory_stage_tool(call.name, stage_ctx):
            unpersisted_validation_failures.add(call.name)
        elif deferred_batch_denials is not None:
            deferred_batch_denials.append(call.name)
        else:
            harness.guardrail_controller.record_denial()
        return ToolCallOutcome(
            call_id=call.call_id,
            name=call.name,
            content=json.dumps(
                {
                    "status": "schema_validation_error",
                    "error": f"Invalid arguments for '{call.name}': {schema_err}",
                    "expected_schema": diag.expected_schema_summary,
                    "diagnostic_directive": diag.format_directive(),
                }
            ),
            is_error=True,
            error_code="SCHEMA_VALIDATION_ERROR",
        )


__all__ = ["ToolShieldExecutor"]
