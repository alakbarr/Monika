"""
File: src/monika/application/agent/harness/turn_tool_pipeline.py

Coordinates segmented tool batch execution, safety checks, guardrails, and post-tool processing in AgentHarness.
Handles:
1. Tool argument normalization, repair, and deep schema healing.
2. Pruning superseded duplicate submission calls.
3. Final-turn read tool lockdown (forcing terminal submission).
4. Unified guardrail validation (monotonic risk, read-before-act, turn caps).
5. Progressive anti-oscillation tracking (signature hashes & sliding window).
6. Tool family quota enforcement.
7. Anti-laziness inspection check on Turn 1.
8. Trade proposal verification and verified position sizing auto-recalculation.
9. ESTOP safety abort.
10. Read-only replay caching (excluding real-time financial market quotes/positions).
11. Dynamic execution via ToolExecutor with OpenTelemetry tool_span and plugin hooks.
12. Disk spillover offloading (>16KB) and lossy/lossless micro-pruning.
13. Generation-tracked data fetch deduplication and prompt injection isolation.
14. Parallel-safe vs sequential barrier segment execution via ToolBatchPlanner.
"""

from __future__ import annotations

import asyncio
import collections
import inspect
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from monika.application.agent.estop import is_estop_active
from monika.application.agent.harness.tool_batch_planner import ToolBatchPlanner
from monika.application.agent.harness.tool_scheduler import extract_media_blocks_from_tool_result
from monika.application.agent.harness.tool_repair import (
    coerce_tool_arguments,
    deep_repair_tool_arguments,
    repair_tool_arguments,
    repair_tool_name,
)
from monika.application.agent.harness.turn_failure_diagnostics import TurnFailureDiagnosticBuilder
from monika.application.agent.turn_phase_machine import TurnState
from monika.application.plugins.manager.manager import PluginHook, get_plugin_manager
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.telemetry.tracing.spans import tool_span
from monika.core.validation.tool_response_validator import ToolResponseValidator

logger = logging.getLogger("TradingAgent.AgentHarness.TurnToolPipeline")

REALTIME_FINANCIAL_TOOLS = frozenset(
    {
        "get_market_quote",
        "get_open_positions",
        "get_account_info",
        "get_ticks",
        "get_rate",
        "get_tick",
    }
)

GENERAL_PRUNE_TOOLS = frozenset(
    {
        "run_command",
        "run_terminal_command",
        "execute_code",
        "bash",
        "terminal",
        "read_file",
        "search_files",
        "grep",
        "git_status",
        "git_diff",
        "git_log",
        "web_search",
        "scrape_url",
        "read_url",
        "file_tools",
        "git_tools",
        "list_dir",
        "find_by_name",
        "grep_search",
        "view_file_outline",
        "view_code_item",
        "read_terminal",
        "fetch_web_page",
        "browser_get_text",
        "mcp_call",
    }
)

UNTRUSTED_EXTERNAL_TOOLS = frozenset(
    {
        "get_news_items",
        "get_news_digest",
        "get_retail_sentiment",
        "get_social_sentiment",
        "web_search",
        "get_cot_report",
        "scrape_url",
        "get_forex_sentiment",
        "get_fxssi_sentiment",
        "get_structured_sentiment",
        "read_url",
        "fetch_web_page",
        "browser_get_text",
        "browser_get_markdown",
        "browser_extract_content",
        "get_economic_calendar",
        "mcp_call",
    }
)


@dataclass
class ToolExecutionTracking:
    """Mutable tracking state for tool executions across turn iterations."""

    tool_calls_made: int
    consecutive_tool_sig: Optional[str]
    repeated_tool_count: int
    total_sig_counts: Dict[str, int]
    sliding_window_sigs: collections.deque[str]
    called_tools: Set[str]
    persisted_mandatory_tools: Set[str]
    unpersisted_validation_failures: Set[str]
    direct_calls: List[str] = field(default_factory=list)


@dataclass
class ToolPipelineResult:
    """Outcome of executing a batch of tool use blocks."""

    tool_results: List[dict]
    tool_calls_made: int
    consecutive_tool_sig: Optional[str]
    repeated_tool_count: int


MUTATION_FILE_TOOLS = frozenset(
    {
        "patch_source_file",
        "write_source_file",
        "edit_file",
        "apply_file_patch",
        "create_file",
        "write_file",
        "patch",
    }
)


def _extract_mutation_target_paths(
    tool_name: str, tool_args: Dict[str, Any]
) -> Tuple[List[str], Optional[Dict[str, Any]]]:
    """Parse target file paths for mutation tools; returns `(paths, blocked_error_dict)`."""
    if tool_name == "apply_file_patch":
        patch_text = str(tool_args.get("patch_text") or "")
        if not patch_text.strip():
            return [], {
                "error": "Tool 'apply_file_patch' requires a non-empty 'patch_text' parameter.",
                "code": "FS_INVALID_PATCH",
                "status": "blocked",
            }
        from monika.application.analysis.tools.file_patch_engine import V4APatchParser

        try:
            parsed_ops = V4APatchParser.parse(patch_text)
            target_paths = [op.path for op in parsed_ops if op.path]
            if not target_paths:
                return [], {
                    "error": "No valid target file paths found in patch_text.",
                    "code": "FS_INVALID_PATCH",
                    "status": "blocked",
                }
            return target_paths, None
        except Exception as parse_err:
            return [], {
                "error": f"Invalid patch format: {parse_err}",
                "code": "FS_INVALID_PATCH",
                "status": "blocked",
            }

    raw_target = (
        tool_args.get("filepath") or tool_args.get("path") or tool_args.get("filename") or tool_args.get("file")
    )
    if not raw_target or not str(raw_target).strip():
        return [], {
            "error": f"Mechanical Invariant Rejection: Tool '{tool_name}' requires a valid target file path parameter.",
            "code": "FS_INVALID_PATH",
            "status": "blocked",
        }
    return [str(raw_target).strip()], None


def check_observed_state_write(
    obs_gate: Any,
    tool_name: str,
    tool_args: Dict[str, Any],
    stage_name: str = "general",
    session_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Verify via ObservedStateGate that any existing file being mutated was previously read in full."""
    if tool_name not in MUTATION_FILE_TOOLS:
        return None
    target_paths, parse_block = _extract_mutation_target_paths(tool_name, tool_args)
    if parse_block is not None:
        return parse_block
    if obs_gate and hasattr(obs_gate, "check_write_allowed"):
        for tp in target_paths:
            allowed, err_code, err_msg = obs_gate.check_write_allowed(tp, session_id=session_id)
            if not allowed and err_code == "FS_UNREAD" and session_id:
                allowed_def, err_code_def, err_msg_def = obs_gate.check_write_allowed(tp, session_id=None)
                if allowed_def or (err_code_def and err_code_def != "FS_UNREAD"):
                    allowed, err_code, err_msg = allowed_def, err_code_def, err_msg_def
            if not allowed:
                logger.warning(f"[{stage_name}][AgentHarness] Blocked mutation on '{tp}': {err_code} - {err_msg}")
                return {
                    "error": f"Mechanical Invariant Rejection: {err_msg}",
                    "code": err_code or "FS_UNREAD",
                    "status": "blocked",
                    "recovery_hint": f"You must call 'read_file' on '{tp}' first before attempting modifications.",
                }
    return None


def record_observed_state_side_effect(
    obs_gate: Any,
    tool_name: str,
    tool_args: Dict[str, Any],
    res_obj: Any,
    is_tool_err: bool,
    session_id: Optional[str] = None,
) -> List[str]:
    """Record file writes and reads in ObservedStateGate; returns successfully mutated file paths."""
    mutated: List[str] = []
    if tool_name in MUTATION_FILE_TOOLS and not is_tool_err:
        target_paths, _ = _extract_mutation_target_paths(tool_name, tool_args)
        for tf in target_paths:
            mutated.append(str(tf))
            if obs_gate and hasattr(obs_gate, "record_write"):
                obs_gate.record_write(str(tf), session_id=session_id)
        return mutated

    is_read_file_tool = (
        tool_name in ("read_file", "view_file", "inspect_file", "spill_reader", "read_spill")
        or (tool_name.lower().startswith(("read_", "view_", "inspect_")))
        or (
            tool_name == "file_tools"
            and str((tool_args or {}).get("action") or "").lower() in ("read", "view", "inspect")
        )
    )
    if is_read_file_tool and not is_tool_err and obs_gate and hasattr(obs_gate, "record_read"):
        target_file = (
            tool_args.get("filepath") or tool_args.get("path") or tool_args.get("filename") or tool_args.get("file")
        )
        if target_file:
            is_trunc = False
            if isinstance(res_obj, dict):
                is_trunc = bool(res_obj.get("truncated") or res_obj.get("is_truncated"))
            obs_gate.record_read(str(target_file), truncated=is_trunc, session_id=session_id)
    return mutated


def check_broker_reconciliation_lock(
    journal: Any,
    tool_name: str,
    session_id: str,
    stage_name: str = "general",
) -> Optional[Dict[str, Any]]:
    """Fail-closed block when a financial mutation is attempted while broker reconciliation is pending."""
    from monika.application.agent.harness.turn_journal import FINANCIAL_MUTATION_TOOLS

    if tool_name in FINANCIAL_MUTATION_TOOLS and journal and journal.is_broker_reconciliation_required(session_id):
        logger.critical(
            f"[{stage_name}][AgentHarness] FAIL-CLOSED: Tool '{tool_name}' blocked by active broker reconciliation lock."
        )
        return {
            "error": (
                "Mechanical Invariant Rejection: Financial mutation blocked because a previous session terminated "
                "unexpectedly with unconfirmed financial action. Reconcile broker state before retrying."
            ),
            "code": "BROKER_RECONCILIATION_REQUIRED",
            "status": "blocked",
        }
    return None


async def emit_pre_tool_call_hook(
    tool_name: str,
    tool_args: Dict[str, Any],
    stage_name: str = "general",
) -> Optional[Dict[str, Any]]:
    """Emit PluginHook.PRE_TOOL_CALL and return a fail-closed blocked dict if any plugin aborts."""
    plugin_mgr = get_plugin_manager()
    hook_results = await plugin_mgr.emit(
        PluginHook.PRE_TOOL_CALL, tool_name=tool_name, args=tool_args, stage_name=stage_name
    )
    abort_reason = None
    for hr in hook_results or []:
        if isinstance(hr, dict) and hr.get("abort") is True:
            abort_reason = str(hr.get("reason") or "Blocked by pre_tool_call hook")
            break
        if hr is False:
            abort_reason = "Blocked by pre_tool_call hook"
            break
    if abort_reason is not None:
        logger.warning(f"[{stage_name}][AgentHarness] PRE_TOOL_CALL aborted '{tool_name}': {abort_reason}")
        return {
            "error": abort_reason,
            "status": "blocked",
            "code": "PRE_TOOL_CALL_ABORT",
            "tool": tool_name,
        }
    return None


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

        # 1. Prepare and heal tool calls
        prepared_calls: List[dict] = []
        for block in tool_use_blocks:
            raw_name = (
                str(block.get("name") or "") if isinstance(block, dict) else str(getattr(block, "name", "") or "")
            )
            raw_input = block.get("input") if isinstance(block, dict) else getattr(block, "input", {})
            t_id = block.get("id") if isinstance(block, dict) else getattr(block, "id", "")

            t_name = repair_tool_name(raw_name)
            t_input = repair_tool_arguments(raw_input)
            call_item: Dict[str, Any] = {
                "id": t_id,
                "name": t_name,
                "raw_name": raw_name,
                "input": t_input,
            }

            # ── M5: Tool Schema Validation ──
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
                        schema_err = None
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

        # Prune empty duplicate submission calls if substantive submission exists
        submission_tools = {"submit_fundamental_brief", "submit_asset_analysis"}
        for sub_tool in submission_tools:
            sub_calls = [c for c in prepared_calls if c["name"] == sub_tool]
            if len(sub_calls) > 1:
                has_substantive = any(len(c.get("input", {})) > 1 for c in sub_calls)
                if has_substantive:
                    for c in sub_calls:
                        if len(c.get("input", {})) <= 1:
                            c["_superseded"] = True

        # Helper for single tool execution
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

            # Final Turn Read Tools Lockdown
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
            mandatory_stage_tool = mandatory_fn(stage_name) if callable(mandatory_fn) else None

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

            # Guardrail Controller validation
            guard_ctx = dict(kwargs)
            if prefetch_satisfied_tools:
                guard_ctx["prefetch_satisfied_tools"] = prefetch_satisfied_tools
            guard_verdict = harness.guardrail_controller.validate_tool_call(c_name, c_input, context=guard_ctx)
            if not guard_verdict.allowed:
                logger.warning(
                    f"[{stage_name}][AgentHarness] Guardrail blocked '{c_name}' ({guard_verdict.guard_name}): {guard_verdict.reason}"
                )
                tracking.tool_calls_made += 1
                direct_calls.append(c_name)
                if guard_verdict.action in ("reject", "nudge"):
                    is_mandatory = bool(mandatory_stage_tool and c_name == mandatory_stage_tool) or (
                        not mandatory_stage_tool and c_name in ("submit_fundamental_brief", "submit_asset_analysis")
                    )
                    if not is_mandatory:
                        harness.guardrail_controller.record_denial()
                status_val = (
                    "already_executed"
                    if guard_verdict.guard_name == "AntiOscillationGuard"
                    else f"guardrail_{guard_verdict.action}"
                )
                guard_payload: Dict[str, Any] = {
                    "status": status_val,
                    "guard": guard_verdict.guard_name,
                    "notice" if guard_verdict.action == "suppress" else "error": guard_verdict.reason,
                    "suggested_fix": guard_verdict.suggested_fix,
                }
                if guard_verdict.action in ("reject", "nudge"):
                    guard_diag = TurnFailureDiagnosticBuilder.from_guardrail_verdict(
                        turn_number=turns,
                        tool_name=c_name,
                        guard_name=guard_verdict.guard_name,
                        reason=guard_verdict.reason,
                        suggested_fix=guard_verdict.suggested_fix,
                    )
                    guard_payload["diagnostic_directive"] = guard_diag.format_directive()
                    guard_payload["_turn_failure_diagnostic"] = guard_diag.to_dict()
                return {
                    "type": "tool_result",
                    "tool_use_id": c_id,
                    "name": c_name,
                    "content": json.dumps(guard_payload),
                    "is_error": guard_verdict.action in ("reject", "nudge"),
                }

            # Progressive Anti-Oscillation Loop Guard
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

            is_hard_suppressed = (
                tracking.repeated_tool_count >= suppress_threshold
                or recent_repeats >= suppress_threshold
                or tracking.total_sig_counts[call_sig] >= (suppress_threshold + 1)
            )

            if is_hard_suppressed:
                logger.warning(
                    f"[{stage_name}][AgentHarness] Anti-Oscillation: Suppressing repeated call for '{c_name}' "
                    f"(consecutive={tracking.repeated_tool_count}, recent={recent_repeats}, total={tracking.total_sig_counts[call_sig]})"
                )
                suppressed_result = {
                    "status": "already_executed",
                    "notice": (
                        f"Tool '{c_name}' with identical parameters was already executed {tracking.repeated_tool_count} time(s). "
                        f"Arguments: {canonical_args}. "
                        f"Do not repeat identical calls. Synthesize data already collected and conclude analysis."
                    ),
                }
                tracking.tool_calls_made += 1
                tracking.called_tools.add(c_name)
                direct_calls.append(c_name)
                return {
                    "type": "tool_result",
                    "tool_use_id": c_id,
                    "name": c_name,
                    "content": json.dumps(suppressed_result),
                }

            needs_repeat_advisory = (
                tracking.repeated_tool_count >= 2 or recent_repeats >= 1 or tracking.total_sig_counts[call_sig] >= 2
            )
            tracking.sliding_window_sigs.append(call_sig)

            # Tool Family Quota Enforcement
            max_q = (harness.settings.get("family_quotas") or {}).get(c_name)
            allowed, quota_warn = harness.compactor.check_tool_family_quota(c_name, direct_calls, max_quota=max_q)
            direct_calls.append(c_name)
            if not allowed:
                logger.warning(f"[{stage_name}][AgentHarness] Tool Family Quota Exceeded for '{c_name}': {quota_warn}")
                suppressed_result = {"status": "quota_exceeded", "notice": quota_warn}
                tracking.tool_calls_made += 1
                tracking.called_tools.add(c_name)
                return {
                    "type": "tool_result",
                    "tool_use_id": c_id,
                    "name": c_name,
                    "content": json.dumps(suppressed_result),
                }

            # submit_asset_analysis Anti-Laziness & Risk Verification Checks
            if c_name == "submit_asset_analysis":
                target_sym = c_input.get("symbol") or stage_symbol
                decision = str(c_input.get("decision") or "").upper()

                # Anti-laziness on Turn 1
                if turns == 1 and decision in ("WAIT", "HOLD", "NEUTRAL", "PASS", "NO_TRADE"):
                    inspection_tools = {
                        "get_smc_zones",
                        "get_structure_breaks",
                        "get_price_history",
                        "get_indicator_snapshot",
                        "get_mt5_bars",
                        "get_atr",
                        "get_swing_points",
                        "get_market_context",
                        "get_price_data",
                        "get_technical_analysis",
                    }

                    def _normalize_inspection_name(t_name: str) -> str:
                        name = re.sub(r"_(?:M15|M30|H1|H4|D1|W1|MN|recent)$", "", str(t_name))
                        if name.startswith("price_history"):
                            return "get_price_history"
                        if name.startswith("smc_zones"):
                            return "get_smc_zones"
                        if name.startswith("structure_breaks"):
                            return "get_structure_breaks"
                        if name.startswith("indicator_snapshot") or name.startswith("technical_indicators"):
                            return "get_indicator_snapshot"
                        if name.startswith("swing_points"):
                            return "get_swing_points"
                        if name.startswith("atr"):
                            return "get_atr"
                        if name.startswith("mt5_bars") or name.startswith("multi_timeframe_candles"):
                            return "get_mt5_bars"
                        if not name.startswith("get_") and f"get_{name}" in inspection_tools:
                            return f"get_{name}"
                        return name

                    raw_inspected = set(tracking.called_tools) | set(prefetch_satisfied_tools or [])
                    all_inspected_tools = {_normalize_inspection_name(t) for t in raw_inspected} | raw_inspected
                    rationale_l = str(
                        c_input.get("rationale")
                        or c_input.get("reason")
                        or c_input.get("reasoning")
                        or c_input.get("analysis")
                        or ""
                    ).lower()
                    has_ssvp_wait_rationale = any(
                        m in rationale_l
                        for m in (
                            "contradiction unresolved",
                            "ssvp",
                            "high cds",
                            "context merge",
                            "unresolvable",
                            "risk of hallucination",
                            "macro conflict",
                            "regime conflict",
                        )
                    )
                    if not any(t in all_inspected_tools for t in inspection_tools) and not has_ssvp_wait_rationale:
                        logger.warning(
                            f"[{stage_name}][AgentHarness] Anti-laziness: blocked premature WAIT on turn 1 without technical inspection."
                        )
                        tracking.tool_calls_made += 1
                        return {
                            "type": "tool_result",
                            "tool_use_id": c_id,
                            "content": json.dumps(
                                {
                                    "status": "anti_laziness_nudge",
                                    "error": (
                                        "Cannot conclude WAIT on turn 1 without inspecting technical structure or price action. "
                                        "You must call get_smc_zones, get_structure_breaks, or get_price_history first."
                                    ),
                                }
                            ),
                            "is_error": True,
                        }

                # Risk Verification Evidence Check for BUY/SELL (fail closed: no inline SL bypass)
                if decision in ("BUY", "SELL", "LONG", "SHORT"):
                    has_evidence = harness.verification_ledger.has_passed_evidence(target_sym)
                    if not has_evidence:
                        logger.warning(
                            f"[{stage_name}][AgentHarness] submit_asset_analysis ({decision} {target_sym}) "
                            f"BLOCKED: No passing verification evidence in ledger and no stop_loss provided."
                        )
                        tracking.unpersisted_validation_failures.add(c_name)
                        tracking.persisted_mandatory_tools.discard(c_name)
                        tracking.tool_calls_made += 1
                        return {
                            "type": "tool_result",
                            "tool_use_id": c_id,
                            "content": json.dumps(
                                {
                                    "status": "blocked_by_stop_gate",
                                    "error": (
                                        f"Trade proposal ({decision} {target_sym}) blocked by TradeStopGate: "
                                        f"No passing calculate_position_size or validate_risk_limits evidence recorded in ledger. "
                                        f"You MUST call calculate_position_size with exact stop_loss and take_profit parameters first."
                                    ),
                                }
                            ),
                            "is_error": True,
                        }

                    if has_evidence:
                        prop_sl = None
                        prop_entry = None
                        prop_tp = None
                        prop_lot = None
                        try:
                            if "stop_loss" in c_input:
                                prop_sl = float(c_input["stop_loss"])
                            if "take_profit" in c_input:
                                prop_tp = float(c_input["take_profit"])
                            if "entry" in c_input or "entry_price" in c_input:
                                prop_entry = float(c_input.get("entry") or c_input.get("entry_price"))
                            entry_cond = c_input.get("entry_condition")
                            if (
                                prop_entry is None
                                and isinstance(entry_cond, dict)
                                and entry_cond.get("price") is not None
                            ):
                                prop_entry = float(entry_cond["price"])
                            raw_lot = c_input.get("lot_size") or c_input.get("lots") or c_input.get("volume")
                            if raw_lot is not None:
                                prop_lot = float(raw_lot)
                        except ValueError, TypeError:
                            pass

                        is_intact, integrity_err = harness.verification_ledger.verify_proposal_integrity(
                            target_sym,
                            entry_price=prop_entry,
                            stop_loss=prop_sl,
                            take_profit=prop_tp,
                            lot_size=prop_lot,
                        )
                        if not is_intact and prop_sl is not None:
                            try:
                                from monika.domain.risk.position_sizing import calculate_lot_size

                                recalc_session = session or getattr(executor, "session", None)
                                recalc_entry = prop_entry
                                if recalc_entry is None and recalc_session is not None:
                                    from sqlalchemy import select
                                    from monika.core.primitives.clock import now as get_clock_now
                                    from monika.infrastructure.database.models import PriceOHLCV

                                    last_bar = (
                                        await recalc_session.execute(
                                            select(PriceOHLCV)
                                            .where(PriceOHLCV.symbol == target_sym)
                                            .where(PriceOHLCV.timestamp <= get_clock_now())
                                            .order_by(PriceOHLCV.timestamp.desc())
                                            .limit(1)
                                        )
                                    ).scalar_one_or_none()
                                    if last_bar:
                                        recalc_entry = float(last_bar.close)

                                if target_sym and recalc_entry is not None:
                                    sizing_res = await calculate_lot_size(
                                        symbol=target_sym,
                                        entry_price=recalc_entry,
                                        stop_loss=float(prop_sl),
                                        take_profit=float(prop_tp) if prop_tp is not None else None,
                                        direction=decision,
                                        session=recalc_session,
                                        settings=harness.settings,
                                    )
                                    if sizing_res and sizing_res.get("is_valid", True):
                                        rec_lots = sizing_res.get("recommended_lots")
                                        harness.verification_ledger.record_tool_execution(
                                            "calculate_position_size",
                                            {
                                                "symbol": target_sym,
                                                "entry_price": recalc_entry,
                                                "stop_loss": float(prop_sl),
                                                "take_profit": float(prop_tp) if prop_tp is not None else None,
                                                "lot_size": rec_lots,
                                            },
                                            sizing_res,
                                        )
                                        is_intact, integrity_err = (
                                            harness.verification_ledger.verify_proposal_integrity(
                                                target_sym,
                                                entry_price=recalc_entry,
                                                stop_loss=prop_sl,
                                                take_profit=prop_tp,
                                                lot_size=rec_lots,
                                            )
                                        )
                                        if is_intact:
                                            c_input["lot_size"] = rec_lots
                                            logger.info(
                                                f"[{stage_name}][AgentHarness] Auto-recalculated verified position sizing on-the-fly for {decision} {target_sym}: "
                                                f"SL={prop_sl}, Lots={rec_lots}, Risk=${sizing_res.get('risk_amount_usd')}"
                                            )
                            except Exception as recalc_err:
                                logger.warning(
                                    f"[{stage_name}][AgentHarness] Auto-recalculating sizing on parameter deviation failed: {recalc_err}"
                                )

                        if not is_intact:
                            logger.warning(
                                f"[{stage_name}][AgentHarness] submit_asset_analysis ({decision} {target_sym}) "
                                f"BLOCKED: Parameter integrity check failed: {integrity_err}"
                            )
                            tracking.unpersisted_validation_failures.add(c_name)
                            tracking.persisted_mandatory_tools.discard(c_name)
                            tracking.tool_calls_made += 1
                            return {
                                "type": "tool_result",
                                "tool_use_id": c_id,
                                "name": c_name,
                                "content": json.dumps(
                                    {
                                        "status": "blocked_by_parameter_integrity",
                                        "error": f"Trade proposal blocked: {integrity_err}",
                                    }
                                ),
                                "is_error": True,
                            }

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
                        journal.record_tool_dispatched(
                            turn_state.turn_id,
                            turn_state.session_id,
                            c_id,
                            c_name,
                            c_input,
                        )

                    hook_block = await emit_pre_tool_call_hook(c_name, c_input, stage_name=stage_name)
                    if hook_block is not None:
                        res_obj = hook_block
                    else:
                        with tool_span(c_name, symbol=stage_symbol):
                            res_obj = await executor.execute(c_name, c_input)

                        from monika.application.analysis.tools.composite_tools import COMPOSITE_BUNDLE_SUBTOOLS_MAP

                        if c_name in COMPOSITE_BUNDLE_SUBTOOLS_MAP:
                            tracking.called_tools.update(COMPOSITE_BUNDLE_SUBTOOLS_MAP[c_name])
                        if hasattr(executor, "called_tools"):
                            tracking.called_tools.update(executor.called_tools)

                        await get_plugin_manager().emit(
                            PluginHook.POST_TOOL_CALL,
                            tool_name=c_name,
                            args=c_input,
                            result=res_obj,
                            stage_name=stage_name,
                        )
                        if is_read_tool and isinstance(res_obj, dict) and "error" not in res_obj:
                            harness.replay_cache.put(c_name, c_input, res_obj)
                except Exception as ex:
                    logger.error(f"[{stage_name}][AgentHarness] Tool execution exception in '{c_name}': {ex}")
                    res_obj = {"error": f"Tool execution failed: {str(ex)}", "tool": c_name}

            from monika.core.security.tool_classification import is_tool_error_payload

            await harness._log_tool_call(session, stage_name, c_name, c_input, res_obj)
            harness.guardrail_controller.record_tool_call(c_name, c_input, res_obj)
            is_tool_err = is_tool_error_payload(res_obj)
            if not is_tool_err:
                tracking.called_tools.add(c_name)
                harness.guardrail_controller.record_success()
                harness.verification_ledger.record_tool_execution(c_name, c_input, res_obj)
            if journal:
                journal.record_tool_completed(
                    turn_state.turn_id,
                    turn_state.session_id,
                    c_id,
                    c_name,
                    is_tool_err,
                    res_obj,
                )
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

            if c_name == "load_tool_category":
                if isinstance(res_obj, str):
                    try:
                        res_obj = json.loads(res_obj)
                    except ValueError, TypeError:
                        res_obj = None
            if c_name == "load_tool_category" and isinstance(res_obj, dict):
                new_schemas = res_obj.get("schemas", [])
                if isinstance(new_schemas, list):
                    existing_names = {str(t.get("name", "")) for t in active_tools}
                    harness_cfg = (harness.settings or {}).get("harness", {})
                    preserve_prefix = bool(
                        harness_cfg.get("preserve_tool_prefix", True)
                        and harness_cfg.get("preserve_tool_prefix_order", True)
                    )
                    if preserve_prefix:
                        newly_added = []
                        for sch in new_schemas:
                            if isinstance(sch, dict) and str(sch.get("name", "")) not in existing_names:
                                sch_copy = dict(sch)
                                sch_copy.setdefault("defer_loading", True)
                                newly_added.append(sch_copy)
                                existing_names.add(str(sch_copy.get("name", "")))
                        newly_added.sort(key=lambda t: str(t.get("name", "")))
                        active_tools.extend(newly_added)
                    else:
                        for sch in new_schemas:
                            if isinstance(sch, dict) and str(sch.get("name", "")) not in existing_names:
                                active_tools.append(dict(sch))
                                existing_names.add(str(sch.get("name", "")))
                        active_tools.sort(key=lambda t: str(t.get("name", "")))

            obs_gate = getattr(harness, "fs_observation_gate", None)
            mutated_targets = record_observed_state_side_effect(
                obs_gate,
                c_name,
                c_input,
                res_obj,
                is_tool_err,
                session_id=turn_state.session_id,
            )
            if mutated_targets:
                for tf in mutated_targets:
                    turn_state.stop_gate_context.mutated_files.append(tf)
                turn_state.stop_gate_context.has_unverified_file_edits = True

            from monika.application.agent.harness.physical_deliverable_gate import is_substantive_verification_command

            if is_substantive_verification_command(c_name, c_input):
                rc_ok = not is_tool_err and (
                    not isinstance(res_obj, dict)
                    or (res_obj.get("returncode", 0) == 0 and res_obj.get("exit_code", 0) == 0)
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

            # Extract multimodal image blocks before spillover/pruning so vision payloads survive intact
            res_obj, extracted_media_blocks = extract_media_blocks_from_tool_result(res_obj, tool_name=c_name)

            # Disk spillover check
            try:
                from monika.application.analysis.tools.tool_result_storage import get_tool_result_storage

                res_obj, was_spilled = get_tool_result_storage().maybe_persist(c_name, c_input, res_obj)
            except Exception as e:
                logger.debug(f"[AgentHarness] Tool result spillover check error: {e}")

            # Format tool result block
            try:
                if isinstance(res_obj, dict):
                    sanitized_result, is_valid, warning = ToolResponseValidator.validate_and_sanitize(c_name, res_obj)
                else:
                    sanitized_result, is_valid, warning = res_obj, True, ""
                if not is_valid:
                    error_context = ToolResponseValidator.build_error_context(c_name, warning)
                    tool_res_content = (
                        json.dumps(sanitized_result, default=str)
                        if not isinstance(sanitized_result, str)
                        else sanitized_result
                    ) + error_context
                else:
                    tool_res_content = (
                        json.dumps(sanitized_result, ensure_ascii=False, default=str)
                        if not isinstance(sanitized_result, str)
                        else sanitized_result
                    )
            except Exception as ser_err:
                try:
                    tool_res_content = json.dumps(res_obj, default=str) if not isinstance(res_obj, str) else res_obj
                except Exception as fallback_err:
                    logger.error(
                        f"[{stage_name}][AgentHarness] Failed to serialize tool result for '{c_name}': {fallback_err}"
                    )
                    tool_res_content = json.dumps(
                        {"status": "serialization_error", "error": f"Tool response serialization error: {fallback_err}"}
                    )

            tool_res_content = harness.compactor.micro_prune(tool_res_content, tool_name=c_name)

            # Zero-Cost Lossless Structural Tool Output Pruning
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
            elif len(tool_res_content) > 16000:
                if isinstance(res_obj, (dict, list)):
                    tool_res_content = harness.general_tool_pruner.prune_json(
                        res_obj, max_chars=16000, tool_name=c_name
                    )
                else:
                    tool_res_content = harness.general_tool_pruner.prune_text(
                        tool_res_content, max_chars=16000, tool_name=c_name
                    )

            if len(tool_res_content) > 8192:
                from monika.application.agent.harness.context_compressor import prune_tool_result_content

                tool_res_content = prune_tool_result_content(
                    tool_res_content,
                    threshold_chars=8192,
                    head_chars=4096,
                    tail_chars=1024,
                )

            dedup_notice = harness.data_dedup.check_and_record(c_name, c_input, tool_res_content)
            if dedup_notice:
                tool_res_content = dedup_notice

            if c_name in UNTRUSTED_EXTERNAL_TOOLS:
                try:
                    tool_res_content = PromptInjectionScanner.sanitize_or_block(tool_res_content, source=c_name)
                except Exception as ex:
                    logger.warning(f"Prompt injection scanner failed for '{c_name}': {ex}. Quarantining content.")
                    tool_res_content = f"[SECURITY WARNING: External content from '{c_name}' quarantined due to safety scanner exception]"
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

        # 2. Plan segments into [Parallel Safe] -> [Barrier] -> [Parallel Safe]
        tool_results: List[dict] = []
        segments = planner.plan_segments(prepared_calls)
        for seg_type, batch in segments:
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
                        res = await _execute_single_prepared_tool(tc)
                        tool_results.append(res)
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
