# ==============================================================================
# File: application/agent/harness/turn_tool_guards.py
# ==============================================================================

"""Safety invariants, observation/reconciliation locks, and submission guards for TurnToolPipeline."""

from __future__ import annotations

import collections
import inspect
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from monika.application.agent.harness._mast_runtime_hooks import record_mast_event
from monika.application.agent.harness.turn_failure_diagnostics import TurnFailureDiagnosticBuilder
from monika.application.plugins.engine.hooks import PluginHook, get_plugin_manager
from monika.core.security.tool_classification import unwrap_deferred_tool_call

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
        "browser_session_navigate",
        "browser_session_snapshot",
        "browser_session_click",
        "get_economic_calendar",
        "read_system_logs",
        "mcp_call",
    }
)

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


def normalize_resource_key(raw_path: str) -> str:
    """Normalize relative, slash, backslash, and case differences for batch resource keys."""
    cleaned = raw_path.strip().replace("\\", "/")
    return os.path.normcase(os.path.normpath(cleaned))


def extract_batch_resource_keys(tool_name: str, arguments: Any) -> List[str]:
    """Extract normalized resource keys (paths, V4A patch targets, symbol/ticket) for batch barrier planning."""
    eff_name, eff_args = unwrap_deferred_tool_call(tool_name, arguments)
    if not eff_args:
        return []
    resources: List[str] = []
    if eff_name == "apply_file_patch" or eff_args.get("patch_text"):
        patch_text = str(eff_args.get("patch_text") or "")
        if patch_text.strip():
            from monika.application.analysis.tools.file_patch_engine import V4APatchParser

            for op in V4APatchParser.parse(patch_text):
                resources.append(normalize_resource_key(str(op.path)))
                if op.new_path:
                    resources.append(normalize_resource_key(str(op.new_path)))
    for pkey in ("file_path", "filepath", "path", "target_path", "filename"):
        pval = eff_args.get(pkey)
        if isinstance(pval, str) and pval.strip():
            norm_p = normalize_resource_key(pval)
            if norm_p not in resources:
                resources.append(norm_p)
    if not resources:
        fallback = str(eff_args.get("symbol") or eff_args.get("ticket") or "").strip().lower()
        if fallback:
            resources.append(fallback)
    return resources


def sync_plan_and_todo_state(
    *,
    harness: Any,
    tool_name: str,
    payload: str,
    merged_guard_ctx: Optional[Dict[str, Any]] = None,
    loop_executor: Optional[Any] = None,
) -> None:
    """Synchronize PlanModeGuard and TodoListState onto harness/guard_context after tool execution."""
    if tool_name in ("enter_plan_mode", "exit_plan_mode"):
        parsed: Any = None
        try:
            parsed = json.loads(payload)
        except ValueError, TypeError:
            parsed = None
        if tool_name == "enter_plan_mode":
            active_pm = bool(parsed.get("is_plan_mode", True)) if isinstance(parsed, dict) else True
        elif isinstance(parsed, dict) and parsed.get("success") is True and parsed.get("is_plan_mode") is False:
            active_pm = False
        else:
            return
        plan_guard = getattr(getattr(harness, "guardrail_controller", None), "plan_mode", None)
        if plan_guard is not None and hasattr(plan_guard, "is_plan_mode"):
            plan_guard.is_plan_mode = active_pm
        for ctx_dict in (getattr(harness, "guard_context", None), merged_guard_ctx):
            if isinstance(ctx_dict, dict):
                ctx_dict["is_plan_mode"] = active_pm
                ctx_dict["plan_mode"] = active_pm
        return

    if tool_name in ("todo_write", "manage_todo"):
        from monika.application.agent.harness.interactive_todo import TodoListState

        for ex_cand in (loop_executor, getattr(harness, "tool_executor", None)):
            ex_todos = getattr(ex_cand, "todo_state", None) if ex_cand is not None else None
            if isinstance(ex_todos, TodoListState):
                harness.todo_state = ex_todos
                return
        try:
            parsed_todo = json.loads(payload)
        except ValueError, TypeError:
            parsed_todo = None
        if isinstance(parsed_todo, dict) and isinstance(parsed_todo.get("todos"), list):
            state = getattr(harness, "todo_state", None) or TodoListState()
            state.update_todos(parsed_todo["todos"])
            harness.todo_state = state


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
        tool_args.get("file_path")
        or tool_args.get("filepath")
        or tool_args.get("path")
        or tool_args.get("filename")
        or tool_args.get("file")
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
    eff_name, eff_args = unwrap_deferred_tool_call(tool_name, tool_args)
    if eff_name not in MUTATION_FILE_TOOLS:
        return None
    target_paths, parse_block = _extract_mutation_target_paths(eff_name, eff_args)
    if parse_block is not None:
        return parse_block
    if not target_paths:
        return None
    if obs_gate and hasattr(obs_gate, "check_write_allowed"):
        for tp in target_paths:
            allowed, err_code, err_msg = obs_gate.check_write_allowed(tp, session_id=session_id)
            if not allowed and err_code == "FS_UNREAD" and session_id:
                allowed_def, err_code_def, err_msg_def = obs_gate.check_write_allowed(tp, session_id=None)
                if allowed_def or (err_code_def and err_code_def != "FS_UNREAD"):
                    allowed, err_code, err_msg = allowed_def, err_code_def, err_msg_def
            if not allowed:
                logger.warning(f"[{stage_name}][AgentHarness] Blocked mutation on '{tp}': {err_code} - {err_msg}")
                record_mast_event(
                    "FM_1_2",
                    source="ToolDispatchCoordinator",
                    detail=f"Blocked '{tp}': {err_code}",
                    prevented=True,
                    metadata={"tool": eff_name},
                )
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
    eff_name, eff_args = unwrap_deferred_tool_call(tool_name, tool_args)
    mutated: List[str] = []
    if eff_name in MUTATION_FILE_TOOLS and not is_tool_err:
        target_paths, _ = _extract_mutation_target_paths(eff_name, eff_args)
        for tf in target_paths:
            mutated.append(str(tf))
            if obs_gate and hasattr(obs_gate, "record_write"):
                obs_gate.record_write(str(tf), session_id=session_id)
        return mutated

    is_read_file_tool = (
        eff_name in ("read_file", "view_file", "inspect_file", "spill_reader", "read_spill")
        or eff_name.lower().startswith(("read_", "view_", "inspect_"))
        or (eff_name == "file_tools" and str(eff_args.get("action") or "").lower() in ("read", "view", "inspect"))
    )
    if is_read_file_tool and not is_tool_err and obs_gate and hasattr(obs_gate, "record_read"):
        target_file = (
            eff_args.get("file_path")
            or eff_args.get("filepath")
            or eff_args.get("path")
            or eff_args.get("filename")
            or eff_args.get("file")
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
    tool_args: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Fail-closed block when a financial mutation is attempted while broker reconciliation is pending."""
    from monika.application.agent.harness.turn_journal import FINANCIAL_MUTATION_TOOLS

    eff_name, _ = unwrap_deferred_tool_call(tool_name, tool_args)
    if eff_name in FINANCIAL_MUTATION_TOOLS and journal and journal.is_broker_reconciliation_required(session_id):
        logger.critical(
            f"[{stage_name}][AgentHarness] FAIL-CLOSED: Tool '{eff_name}' blocked by active broker reconciliation lock."
        )
        record_mast_event(
            "FM_1_2",
            source="ToolDispatchCoordinator",
            detail=f"Broker lock blocked '{eff_name}'",
            prevented=True,
            metadata={"tool": eff_name},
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
    *,
    plugin_mgr_fn: Callable[[], Any] = get_plugin_manager,
    additional_context_out: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Emit PluginHook.PRE_TOOL_CALL and apply structured decisions, input rewrites, or fail-closed blocks."""
    hook_results = await plugin_mgr_fn().emit(
        PluginHook.PRE_TOOL_CALL, tool_name=tool_name, args=tool_args, stage_name=stage_name
    )
    abort_reason = None
    ask_reason = None
    for hr in hook_results or []:
        if isinstance(hr, dict):
            upd = hr.get("updated_input")
            if isinstance(upd, dict):
                tool_args.update(upd)
            add_ctx = hr.get("additional_context")
            if add_ctx and additional_context_out is not None:
                additional_context_out.append(str(add_ctx))
            dec = str(hr.get("decision") or "").strip().lower()
            if hr.get("abort") is True or dec in ("deny", "block"):
                abort_reason = str(hr.get("reason") or "Blocked by pre_tool_call hook")
                break
            if str(hr.get("permission_decision") or "").strip().lower() == "ask":
                ask_reason = str(hr.get("reason") or "Hook requested operator confirmation")
        elif hr is False:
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
    if ask_reason is not None:
        return {
            "error": ask_reason,
            "status": "blocked",
            "code": "PRE_TOOL_CALL_ASK",
            "require_approval": True,
            "tool": tool_name,
        }
    return None


def evaluate_guardrail_verdict(
    harness: Any,
    c_name: str,
    c_input: Dict[str, Any],
    c_id: str,
    stage_name: str,
    turns: int,
    mandatory_stage_tool: Optional[str],
    tracking: ToolExecutionTracking,
    direct_calls: List[str],
    prefetch_satisfied_tools: Optional[Set[str]],
    kwargs: Dict[str, Any],
) -> Optional[dict]:
    """Validate call against GuardrailController; returns error tool_result dict or None."""
    guard_ctx = dict(kwargs)
    if prefetch_satisfied_tools:
        guard_ctx["prefetch_satisfied_tools"] = prefetch_satisfied_tools
    guard_verdict = harness.guardrail_controller.validate_tool_call(c_name, c_input, context=guard_ctx)
    if guard_verdict.allowed:
        return None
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


def invoke_tool_family_quota_check(
    compactor: Any,
    tool_name: str,
    scoped_calls: List[str],
    *,
    max_quota: Optional[int] = None,
    tool_args: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, Optional[str]]:
    """Invoke compactor.check_tool_family_quota safely across real engines and 2-arg test lambdas."""
    fn = getattr(compactor, "check_tool_family_quota", None)
    if fn is None:
        return True, None
    try:
        params = inspect.signature(fn).parameters
    except TypeError, ValueError:
        params = {}
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if "tool_args" in params or accepts_var_kw:
        return fn(tool_name, list(scoped_calls), max_quota=max_quota, tool_args=tool_args)
    plain_calls = [str(c).split("::", 1)[0] for c in scoped_calls]
    if "max_quota" in params:
        return fn(tool_name, plain_calls, max_quota=max_quota)
    return fn(tool_name, plain_calls)


def check_submission_safety_gates(
    harness: Any,
    c_name: str,
    c_input: Dict[str, Any],
    c_id: str,
    stage_name: str,
    stage_symbol: Optional[str],
    turns: int,
    tracking: ToolExecutionTracking,
    prefetch_satisfied_tools: Optional[Set[str]],
) -> Optional[dict]:
    """Enforce Turn-1 technical inspection and verification ledger checks on submit_asset_analysis."""
    if c_name != "submit_asset_analysis":
        return None
    target_sym = c_input.get("symbol") or stage_symbol
    decision = str(c_input.get("decision") or "").upper()

    if turns == 1 and decision in ("WAIT", "HOLD", "NEUTRAL", "PASS", "NO_TRADE"):
        blocked = _check_turn1_anti_laziness(c_input, c_id, stage_name, tracking, prefetch_satisfied_tools)
        if blocked is not None:
            return blocked

    if decision not in ("BUY", "SELL", "LONG", "SHORT"):
        return None

    if not harness.verification_ledger.has_passed_evidence(target_sym):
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

    prop_sl = prop_entry = prop_tp = prop_lot = raw_lot = None
    try:
        if "stop_loss" in c_input:
            prop_sl = float(c_input["stop_loss"])
        if "take_profit" in c_input:
            prop_tp = float(c_input["take_profit"])
        raw_entry = c_input.get("entry") if c_input.get("entry") is not None else c_input.get("entry_price")
        if raw_entry is not None:
            prop_entry = float(raw_entry)
        entry_cond = c_input.get("entry_condition")
        if prop_entry is None and isinstance(entry_cond, dict) and entry_cond.get("price") is not None:
            prop_entry = float(entry_cond["price"])
        raw_lot = c_input.get("lot_size") or c_input.get("lots") or c_input.get("volume")
        if raw_lot is not None:
            prop_lot = float(raw_lot)
    except (ValueError, TypeError) as exc:
        logger.debug("Ignoring invalid proposed lot size %r: %s", raw_lot, exc)

    is_intact, integrity_err = harness.verification_ledger.verify_proposal_integrity(
        target_sym, entry_price=prop_entry, stop_loss=prop_sl, take_profit=prop_tp, lot_size=prop_lot
    )
    if not is_intact:
        if target_sym:
            logger.warning(
                f"[{stage_name}][AgentHarness] Proposal for {target_sym} submitted without verified calculate_position_size evidence in ledger."
            )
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
                {"status": "blocked_by_parameter_integrity", "error": f"Trade proposal blocked: {integrity_err}"}
            ),
            "is_error": True,
        }
    return None


def _check_turn1_anti_laziness(
    c_input: Dict[str, Any],
    c_id: str,
    stage_name: str,
    tracking: ToolExecutionTracking,
    prefetch_satisfied_tools: Optional[Set[str]],
) -> Optional[dict]:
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
        prefix_map = (
            ("price_history", "get_price_history"),
            ("smc_zones", "get_smc_zones"),
            ("structure_breaks", "get_structure_breaks"),
            ("indicator_snapshot", "get_indicator_snapshot"),
            ("technical_indicators", "get_indicator_snapshot"),
            ("swing_points", "get_swing_points"),
            ("atr", "get_atr"),
            ("mt5_bars", "get_mt5_bars"),
            ("multi_timeframe_candles", "get_mt5_bars"),
        )
        for prefix, mapped in prefix_map:
            if name.startswith(prefix):
                return mapped
        return f"get_{name}" if not name.startswith("get_") and f"get_{name}" in inspection_tools else name

    raw_inspected = set(tracking.called_tools) | set(prefetch_satisfied_tools or [])
    all_inspected_tools = {_normalize_inspection_name(t) for t in raw_inspected} | raw_inspected
    rationale_l = str(
        c_input.get("rationale") or c_input.get("reason") or c_input.get("reasoning") or c_input.get("analysis") or ""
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
    return None


_EXEC_TOOLS_CHECK_RC: frozenset[str] = frozenset(
    {"terminal", "execute_code", "run_saved_script", "terminal_interactive_send"}
)


def _is_execution_failure(tool_name: str, content: Any, is_error: bool) -> bool:
    if is_error:
        return True
    if (tool_name or "").strip().lower() not in _EXEC_TOOLS_CHECK_RC:
        return False
    txt = str(content or "").strip()
    if txt.startswith("{"):
        try:
            parsed = json.loads(txt)
        except ValueError, TypeError:
            parsed = None
        if isinstance(parsed, dict):
            rc = parsed.get("returncode", parsed.get("exit_code"))
            if isinstance(rc, int) and rc != 0:
                return True
            if str(parsed.get("status") or "").strip().lower() in ("failed", "error", "timeout"):
                return True
    if re.search(
        r"(?:traceback\s*\(most\s+recent\s+call\s+last\)|(?:exit[_\s]?code|returncode)\s*[:=]\s*[1-9]\d*|assertionerror:|failed\s+\d+)",
        txt,
        re.IGNORECASE,
    ):
        return True
    return False


def record_doom_loop_outcome_and_pivot(
    harness: Any,
    tool_name: str,
    tool_args: Any,
    content: Any,
    *,
    is_error: bool,
    error_code: Optional[str] = None,
    active_surface: Any = None,
    deferred_user_events: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """Record edit-test-fail error signatures, emit `<system-reminder type="doom-loop-pivot">`, and log MAST."""
    gc = getattr(harness, "guardrail_controller", None)
    if gc is None:
        return 0
    eff_name, eff_args = unwrap_deferred_tool_call(tool_name, tool_args)
    if _is_execution_failure(eff_name, content, is_error):
        from monika.application.agent.harness._remediation_playbook import is_security_denial_outcome

        if is_security_denial_outcome(error_code, str(content or "")):
            return 0
        rec_fn = getattr(gc, "record_error_signature", None)
        if not callable(rec_fn):
            return 0
        res = rec_fn(eff_name, eff_args, content)
        if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], int):
            cnt, pivot_msg = res[0], res[1]
            if cnt >= 3 and pivot_msg:
                reminder_msg = {
                    "role": "user",
                    "content": f'<system-reminder type="doom-loop-pivot">\n{pivot_msg}\n</system-reminder>',
                }
                if deferred_user_events is not None:
                    deferred_user_events.append(reminder_msg)
                elif active_surface is not None and hasattr(active_surface, "append_event"):
                    active_surface.append_event(
                        event_type="user/message",
                        message=reminder_msg,
                        surface_op="append",
                    )
                record_mast_event(
                    "FM_1_3",
                    source="ToolGuardrailController",
                    detail=str(pivot_msg)[:300],
                    prevented=True,
                    metadata={"tool": eff_name, "repeat_count": cnt},
                )
            return cnt
        return 0
    if eff_name in ("terminal", "execute_code", "run_saved_script"):
        clear_fn = getattr(gc, "record_command_success", None)
        if callable(clear_fn):
            clear_fn(eff_name, eff_args)
    return 0
