# ==============================================================================
# File: analysis/tools/_executor_dispatch.py
# ==============================================================================

"""
Internal schema resolution and execution dispatch loop for ToolExecutor.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
from typing import TYPE_CHECKING, Any, Callable, Optional

from monika.application.analysis.tools._registry_schema_views import ToolArgumentValidationError
from monika.core.primitives.async_session_lock import get_session_lock, safe_locked_rollback, session_lock_scope
from monika.core.validation.tool_response_validator import ToolResponseValidator

if TYPE_CHECKING:
    from monika.application.analysis.tools.executor import ToolExecutor

logger = logging.getLogger("TradingAgent.ToolExecutor")

_CACHEABLE_TOOLS = ("get_treasury_yields", "get_bond_yield_spreads", "get_interest_rates")

_STANDALONE_NON_DB_TOOLS = frozenset(
    {
        "read_file",
        "search_files",
        "execute_analysis_code",
        "execute_code",
        "web_search",
        "read_url",
        "scrape_url",
        "read_scratchpad",
        "update_scratchpad",
    }
)

_ORCHESTRATOR_SUBAGENT_TOOLS = frozenset(
    {
        "delegate_task",
        "delegate_specialist_analysis",
        "get_agent_organization_status",
        "get_executive_briefing",
        "dispatch_agent_directive",
        "orchestrate_agent_swarm",
        "broadcast_agent_directive",
        "evaluate_and_give_feedback",
        "control_agent_group",
    }
)

_ABORTED_TX_TERMS = (
    "infailedsqltransactionerror",
    "current transaction is aborted",
    "pendingrollbackerror",
    "rollback() fully before proceeding",
)

_DB_ERROR_TERMS = _ABORTED_TX_TERMS + (
    "sqlalchemy.exc.",
    "asyncpg.exceptions.",
    "psycopg",
    "undefinedcolumn",
    "undefinedtable",
    "does not exist",
    "syntax error at or near",
    "sqlite3.operationalerror",
    "closed transaction inside context manager",
)

_CONCURRENCY_ERROR_TERMS = (
    "another operation is in progress",
    "cannot perform operation",
    "concurrent operations are not permitted",
    "provisioning a new connection",
    "operation already in progress",
    "recursive use of cursors not allowed",
    "database is locked",
    "in 'prepared' state",
    "unknown protocol state",
)


def resolve_executor_tool_schema(executor: ToolExecutor, tool_name: str) -> Optional[dict]:
    """Return tool definition schema from UnifiedToolRegistry, ALL_TOOLS, or default registry."""
    normalized = executor._normalize_tool_name(tool_name) or tool_name
    try:
        from monika.application.analysis.tools.unified_registry import unified_tool_registry

        entry = unified_tool_registry.get_tool(normalized) or unified_tool_registry.get_tool(tool_name)
        if entry is not None:
            return entry.get_anthropic_schema()
    except Exception as exc:
        logger.debug(f"[ToolExecutor] Unified registry schema lookup skipped for '{tool_name}': {exc}")

    from monika.application.analysis.tools.tools_definitions import ALL_TOOLS

    for tool in ALL_TOOLS:
        if tool.get("name") in (tool_name, normalized):
            return tool

    reg = getattr(executor, "registry", None)
    if reg is not None:
        try:
            canonical = reg.resolve_name(normalized)
            tool_def = reg.get(canonical) or reg.get(tool_name)
            if tool_def is not None:
                to_schema = getattr(tool_def, "to_anthropic_schema", None)
                if callable(to_schema):
                    res_schema = to_schema()
                    if isinstance(res_schema, dict):
                        return res_schema
                params = getattr(tool_def, "parameters", None)
                if isinstance(params, dict):
                    return {
                        "name": getattr(tool_def, "name", canonical),
                        "description": getattr(tool_def, "description", "") or "",
                        "input_schema": params,
                    }
        except Exception as exc:
            logger.debug(f"[ToolExecutor] Custom registry schema lookup skipped for '{tool_name}': {exc}")
    return None


async def _dispatch_meta_or_builtin(executor: ToolExecutor, normalized_name: str, tool_input: dict) -> tuple[bool, Any]:
    if normalized_name == "execute_analysis_code":
        from monika.application.analysis.tools.kernel.code_execution_rpc import PTCExecutor

        ptc = PTCExecutor(tool_executor=executor, settings=executor.settings)
        code_str = tool_input.get("code", "") if isinstance(tool_input, dict) else str(tool_input)
        return True, await ptc.execute(code=code_str)

    if normalized_name == "todo_write":
        return True, await executor._tool_todo_write(tool_input)

    if normalized_name == "search_tools":
        from monika.application.analysis.tools.domain.tool_search_tools import (
            get_non_admin_blocked_tools,
            is_tool_blocked_for_non_admin,
        )
        from monika.application.analysis.tools.tool_registry import default_registry

        query = tool_input.get("query", "") if isinstance(tool_input, dict) else str(tool_input)
        limit = int(tool_input.get("limit", 5)) if isinstance(tool_input, dict) else 5
        is_non_admin = getattr(executor, "is_admin", None) is False
        raw_matches = default_registry.search_tools(query, limit=max(limit * 3, 15) if is_non_admin else limit)
        if is_non_admin:
            blocked = get_non_admin_blocked_tools()
            matches = [m for m in raw_matches if not is_tool_blocked_for_non_admin(str(m.get("name") or ""), blocked)][
                :limit
            ]
        else:
            matches = raw_matches[:limit]
        return True, {"status": "success", "query": query, "matches": matches}

    if normalized_name == "describe_tool":
        return True, _handle_describe_tool(executor, tool_input)

    if normalized_name == "load_tool_category":
        return True, _handle_load_tool_category(executor, tool_input)

    if normalized_name == "invoke_deferred_tool":
        from monika.application.analysis.tools.domain.tool_search_tools import execute_deferred_tool_call

        target_name = tool_input.get("tool_name", "") if isinstance(tool_input, dict) else ""
        target_args = tool_input.get("arguments", {}) if isinstance(tool_input, dict) else {}
        return True, await execute_deferred_tool_call(
            str(target_name or ""),
            target_args if isinstance(target_args, dict) else {},
            executor=executor,
            session=getattr(executor, "session", None),
        )

    return False, None


def _handle_describe_tool(executor: ToolExecutor, tool_input: dict) -> dict[str, Any]:
    from monika.application.analysis.tools.domain.tool_search_tools import (
        get_non_admin_blocked_tools,
        is_tool_blocked_for_non_admin,
    )
    from monika.application.analysis.tools.tool_registry import default_registry
    from monika.application.analysis.tools.unified_registry import unified_tool_registry
    from monika.core.security.tool_classification import normalize_tool_category

    name_to_desc = tool_input.get("tool_name", "") if isinstance(tool_input, dict) else str(tool_input)
    canonical = unified_tool_registry.resolve_name(name_to_desc)
    if getattr(executor, "is_admin", None) is False:
        blocked = get_non_admin_blocked_tools()
        if is_tool_blocked_for_non_admin(canonical, blocked) or is_tool_blocked_for_non_admin(name_to_desc, blocked):
            return {
                "status": "blocked_by_rbac",
                "activated": False,
                "message": f"Tool '{canonical or name_to_desc}' requires admin privileges.",
            }
    entry = unified_tool_registry.get_tool(canonical) or unified_tool_registry.get_tool(name_to_desc)
    if entry is not None:
        schema = entry.get_anthropic_schema()
        canon_cat = normalize_tool_category(entry.category or "GENERAL", tool_name=entry.name)
    else:
        schema = default_registry.describe_tool(canonical) or default_registry.describe_tool(name_to_desc)
        canon_cat = (
            normalize_tool_category("GENERAL", tool_name=str(schema.get("name") or canonical))
            if isinstance(schema, dict)
            else "GENERAL"
        )
    if schema:
        return {"status": "success", "tool": schema, "schemas": [schema], "category": canon_cat, "activated": True}
    return {"status": "error", "activated": False, "message": f"Tool '{name_to_desc}' not found in registry."}


def _handle_load_tool_category(executor: ToolExecutor, tool_input: dict) -> dict[str, Any]:
    from monika.application.analysis.tools.domain.tool_search_tools import (
        get_non_admin_blocked_tools,
        is_tool_blocked_for_non_admin,
    )
    from monika.application.analysis.tools.tool_registry import default_registry

    category = tool_input.get("category", "") if isinstance(tool_input, dict) else str(tool_input)
    schemas = default_registry.load_category(category)
    if getattr(executor, "is_admin", None) is False:
        blocked = get_non_admin_blocked_tools()
        schemas = [s for s in schemas if not is_tool_blocked_for_non_admin(str(s.get("name") or ""), blocked)]
        if not schemas:
            return {
                "status": "error",
                "category": category,
                "blocked_by_rbac": True,
                "loaded_count": 0,
                "tools": [],
                "schemas": [],
                "message": f"Access denied: category '{category}' requires administrator privileges.",
            }
    return {
        "status": "success",
        "category": category,
        "loaded_count": len(schemas),
        "tools": [s.get("name") for s in schemas],
        "schemas": schemas,
    }


def _check_pre_dispatch_guards(
    executor: ToolExecutor, normalized_name: str, tool_input: dict
) -> Optional[dict[str, Any]]:
    if (
        normalized_name in executor.prefetch_satisfied_tools
        and isinstance(tool_input, dict)
        and not tool_input.get("force_refresh")
    ):
        logger.info(
            f"[{executor.symbol or 'global'}][ToolExecutor] Tool '{normalized_name}' already satisfied in prefetch bundle. Returning lightweight dedup notice."
        )
        executor.called_tools.add(normalized_name)
        return {
            "status": "success",
            "tool": normalized_name,
            "message": f"[PREFETCH DEDUP] Tool '{normalized_name}' data was already provided in the pre-fetched bundle. Refer to pre-fetched context.",
        }

    if "risk_denied" in executor.monotonic_restrictions and normalized_name in (
        "execute_order_guard",
        "modify_position",
        "execute_market_order",
    ):
        logger.warning(f"Monotonic guard blocked execution of '{normalized_name}' due to prior risk denial.")
        return {
            "error": "MONOTONIC GUARD ENFORCEMENT: Risk denial is monotonic and irrevocable within this cycle. Downstream execution is locked.",
            "status": "denied",
            "risk_denied": True,
        }

    if normalized_name == "submit_asset_analysis":
        from monika.application.analysis.tools.tool_guardrails import DATA_READ_TOOLS

        data_reading_tools = DATA_READ_TOOLS | {
            "get_price_momentum",
            "execute_price_data",
            "execute_technical_analysis",
            "get_multi_timeframe_summary",
            "get_price_data",
            "get_technical_analysis",
            "get_market_context",
            "get_institutional_data",
        }
        if not (executor.effective_called_tools & data_reading_tools):
            return {
                "error": (
                    "MONOTONIC GUARD ENFORCEMENT: Read-before-act policy violated. "
                    "You must read market price/technical data (e.g. via 'get_price_history' or 'get_technical_indicators') "
                    "before submitting asset analysis."
                ),
                "status": "blocked",
                "error_type": "ReadBeforeActViolation",
            }

        decision = str(tool_input.get("decision", "")).lower() if isinstance(tool_input, dict) else ""
        if decision in ("buy", "sell"):
            bracket_val = str(
                tool_input.get("adopted_bracket")
                or tool_input.get("bracket_adopted")
                or (
                    tool_input.get("entry_condition", {}).get("adopted_bracket")
                    if isinstance(tool_input.get("entry_condition"), dict)
                    else ""
                )
                or ""
            ).upper()
            has_adopted_bracket = bracket_val in ("LONG_OPTION_A", "SHORT_OPTION_B", "OPTION_A", "OPTION_B")
            if "calculate_position_size" not in executor.effective_called_tools and not has_adopted_bracket:
                return {
                    "error": (
                        "MANDATORY TOOL ENFORCEMENT (<mandatory_tool_use>): Mental calculation of lot size/risk is strictly forbidden. "
                        "You must call 'calculate_position_size' to compute verified lot sizing and risk metrics before submitting buy/sell analysis, "
                        "or adopt a pre-verified bracket via adopted_bracket='LONG_OPTION_A' / 'SHORT_OPTION_B'."
                    ),
                    "status": "blocked",
                    "error_type": "MandatoryToolViolation",
                }
    return None


def _decode_json_if_str(res: Any) -> Any:
    if isinstance(res, str):
        try:
            return json.loads(res)
        except Exception as exc:
            logger.debug("Tool async result JSON decode skipped: %s", exc)
    return res


def _resolve_handler_callable(executor: ToolExecutor, normalized_name: str) -> Optional[Callable[[Any], Any]]:
    for dh in (
        executor.execution_handlers,
        executor.position_handlers,
        executor.macro_handlers,
        executor.sentiment_handlers,
        executor.technical_handlers,
    ):
        if hasattr(dh, normalized_name):
            target_func = getattr(dh, normalized_name)

            async def _delegated_wrapper(inp_dict: dict, _fn=target_func):
                params = dict(inp_dict) if isinstance(inp_dict, dict) else {}
                if "session" not in params:
                    params["session"] = executor.session
                return await _fn(**params)

            return _delegated_wrapper

    if f"_tool_{normalized_name}" in executor.__dict__:
        return executor.__dict__[f"_tool_{normalized_name}"]
    if hasattr(executor.__class__, f"_tool_{normalized_name}"):
        return getattr(executor, f"_tool_{normalized_name}")

    try:
        from monika.application.analysis.tools.unified_registry import unified_tool_registry

        u_entry = unified_tool_registry.get_tool(normalized_name)
        if u_entry is not None:

            async def _unified_wrapper(inp_dict: dict, _ue=u_entry):
                params = dict(inp_dict) if isinstance(inp_dict, dict) else {}
                res = await unified_tool_registry.execute_tool(
                    _ue.name, params, session=executor.session, executor=executor
                )
                return _decode_json_if_str(res)

            return _unified_wrapper
    except Exception as _unif_err:
        logger.debug(f"UnifiedToolRegistry dispatch error for '{normalized_name}': {_unif_err}")

    reg = getattr(executor, "registry", None)
    if reg is not None:
        return _resolve_custom_registry_handler(executor, reg, normalized_name)
    return None


def _resolve_custom_registry_handler(
    executor: ToolExecutor, reg: Any, normalized_name: str
) -> Optional[Callable[[Any], Any]]:
    try:
        reg_handler = reg.get(normalized_name, settings=executor.settings)
        if reg_handler is None:
            return None

        async def _reg_wrapper(inp_dict: dict, _rh=reg_handler):
            if hasattr(_rh, "execute"):
                res = await _rh.execute(inp_dict, executor.session, executor=executor)
            elif hasattr(_rh, "handler"):
                res = await _invoke_legacy_reg_handler(_rh.handler, inp_dict, executor)
            elif callable(_rh):
                res = _rh(inp_dict)
            else:
                res = str(_rh)
            return _decode_json_if_str(res)

        return _reg_wrapper
    except Exception as _reg_err:
        logger.debug(f"Registry dispatch error for '{normalized_name}': {_reg_err}")
    return None


async def _invoke_legacy_reg_handler(target_fn: Callable[..., Any], inp_dict: dict, executor: ToolExecutor) -> Any:
    params = list(inspect.signature(target_fn).parameters.values())
    if len(params) == 1 and params[0].kind in (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ):
        return await target_fn(inp_dict) if inspect.iscoroutinefunction(target_fn) else target_fn(inp_dict)
    if params and params[0].name in ("args", "arguments", "payload"):
        return (
            await target_fn(inp_dict, session=executor.session, executor=executor)
            if inspect.iscoroutinefunction(target_fn)
            else target_fn(inp_dict, session=executor.session, executor=executor)
        )
    return await target_fn(**inp_dict) if inspect.iscoroutinefunction(target_fn) else target_fn(**inp_dict)


def _is_db_or_session_exception(executor: ToolExecutor, exc: BaseException) -> bool:
    if executor.session is not None and getattr(executor.session, "is_active", True) is False:
        return True
    mod = (type(exc).__module__ or "").lower()
    if mod.startswith(("sqlalchemy", "asyncpg", "psycopg", "sqlite3", "aiosqlite")):
        return True
    err_lower = str(exc).lower()
    return any(term in err_lower for term in _DB_ERROR_TERMS) or any(
        term in err_lower for term in _CONCURRENCY_ERROR_TERMS
    )


def _record_spill_from_payload(executor: ToolExecutor, normalized_name: str, payload: Any) -> None:
    record_fn = getattr(executor, "record_spilled_blob", None)
    if not callable(record_fn) or payload is None:
        return
    found_id = ""
    if isinstance(payload, dict):
        for key in ("blob_id", "full_output_file", "file_path", "_spill_ref"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                found_id = val.strip()
                break
    if not found_id:
        text_repr = payload if isinstance(payload, str) else json.dumps(payload, default=str)
        m_db = re.search(r"db://spill/([a-zA-Z0-9_]+)", text_repr)
        if m_db:
            found_id = m_db.group(1)
        elif m_ref := re.search(r"_spill_ref:\s*([^\s\]]+)", text_repr):
            found_id = m_ref.group(1)
        elif m_disk := re.search(r'spilled to disk:\s*"?([^"\r\n\]]+)"?', text_repr):
            found_id = m_disk.group(1).strip()
    if found_id:
        record_fn(found_id, tool_name=normalized_name)


async def _handle_handler_exception(
    executor: ToolExecutor,
    normalized_name: str,
    exc: Exception,
    session_lock: asyncio.Lock,
    is_standalone_non_db: bool,
    force_session_lock: bool,
    db_attempt: int,
    max_db_attempts: int,
) -> tuple[Any, bool, bool]:
    if isinstance(exc, ToolArgumentValidationError):
        logger.warning(f"Tool {normalized_name} validation error: {exc}")
        val_err_payload: dict[str, Any] = {
            "success": False,
            "error": str(exc),
            "tool": normalized_name,
            "error_type": "ValidationError",
            "validation_error": True,
        }
        if normalized_name == "retrieve_spilled_context":
            list_fn = getattr(executor, "list_spilled_blobs", None)
            if callable(list_fn):
                val_err_payload["available_blob_ids"] = list_fn()
        return val_err_payload, False, force_session_lock

    err_text = str(exc).lower()
    is_concurrency_error = any(term in err_text for term in _CONCURRENCY_ERROR_TERMS) or any(
        term in err_text for term in _ABORTED_TX_TERMS
    )
    if (not is_standalone_non_db or force_session_lock or is_concurrency_error) and _is_db_or_session_exception(
        executor, exc
    ):
        await safe_locked_rollback(executor.session, fallback_lock=session_lock, log=logger)
    if is_concurrency_error and db_attempt < max_db_attempts - 1:
        logger.warning(
            f"Session contention on tool '{normalized_name}' (attempt {db_attempt + 1}/{max_db_attempts}): {exc}. "
            "Rolling back and retrying in 50ms under serial session lock..."
        )
        return None, True, True
    logger.error(f"Tool {normalized_name} failed with {type(exc).__name__}: {str(exc)[:300]}", exc_info=True)
    return {"error": str(exc), "tool": normalized_name, "error_type": type(exc).__name__}, False, force_session_lock


async def _execute_handler_with_retry(
    executor: ToolExecutor,
    handler: Callable[[Any], Any],
    normalized_name: str,
    tool_input: dict,
    session_lock: asyncio.Lock,
    is_standalone_non_db: bool,
) -> Any:
    max_db_attempts = 2
    force_session_lock = False
    db_attempt = 0

    async def _run_attempt() -> tuple[Any, bool]:
        nonlocal force_session_lock
        try:
            res_val = await handler(tool_input)
            if executor.session is not None and (not is_standalone_non_db or force_session_lock):
                err_payload = str(res_val.get("error", "")).lower() if isinstance(res_val, dict) else ""
                is_aborted_payload = any(term in err_payload for term in _ABORTED_TX_TERMS)
                is_db_err_payload = bool(err_payload) and any(term in err_payload for term in _DB_ERROR_TERMS)
                is_inactive_sess = getattr(executor.session, "is_active", True) is False
                if is_aborted_payload or is_db_err_payload or is_inactive_sess:
                    await safe_locked_rollback(executor.session, fallback_lock=session_lock, log=logger)
                    if is_aborted_payload and db_attempt < max_db_attempts - 1:
                        logger.warning(
                            f"Aborted transaction detected in '{normalized_name}' result "
                            f"(attempt {db_attempt + 1}/{max_db_attempts}). Rolled back and retrying..."
                        )
                        force_session_lock = True
                        return res_val, True
            return res_val, False
        except asyncio.CancelledError:
            if not is_standalone_non_db or force_session_lock:
                await safe_locked_rollback(executor.session, fallback_lock=session_lock, log=logger)
            raise
        except Exception as e:
            err_res, should_retry, next_force_lock = await _handle_handler_exception(
                executor,
                normalized_name,
                e,
                session_lock,
                is_standalone_non_db,
                force_session_lock,
                db_attempt,
                max_db_attempts,
            )
            force_session_lock = next_force_lock
            return err_res, should_retry

    while True:
        if is_standalone_non_db and not force_session_lock:
            result, should_retry = await _run_attempt()
        else:
            async with session_lock_scope(executor.session, fallback_lock=session_lock):
                result, should_retry = await _run_attempt()
        if not should_retry:
            return result
        await asyncio.sleep(0.05)
        db_attempt += 1


def _validate_tool_result_sanity(normalized_name: str, result: Any) -> tuple[Any, Optional[dict[str, Any]]]:
    if result is None or (isinstance(result, dict) and ("error" in result or result.get("validation_error"))):
        return result, None
    if normalized_name in ToolResponseValidator.SANITY_CHECKS:
        is_graceful_unavail = isinstance(result, dict) and (
            result.get("status") in {"unavailable", "no_data", "no_session"}
            or "fallback_tool" in result
            or (result.get("status") == "success" and "new_records" in result)
        )
        validated_res, val_ok, val_err = ToolResponseValidator.validate_and_sanitize(normalized_name, result)
        if val_ok:
            return validated_res, None
        if is_graceful_unavail:
            result["_data_quality_note"] = val_err
            return result, None
        logger.warning(f"[ToolResponseValidator] {normalized_name} failed sanity check: {val_err}")
        return result, {
            "error": val_err,
            "tool": normalized_name,
            "validation_failed": True,
            "data_quality_warning": ToolResponseValidator.build_error_context(normalized_name, val_err),
        }

    non_finite_path = ToolResponseValidator.find_non_finite_path(result)
    if non_finite_path is not None:
        err_msg = f"Tool {normalized_name} returned non-finite numeric value at {non_finite_path}"
        logger.warning(f"[ToolResponseValidator] {err_msg}")
        return result, {
            "error": err_msg,
            "tool": normalized_name,
            "validation_failed": True,
            "data_quality_warning": ToolResponseValidator.build_error_context(normalized_name, err_msg),
        }
    return result, None


async def _verify_readback_and_cache(
    executor: ToolExecutor,
    normalized_name: str,
    tool_input: dict,
    result: Any,
    session_lock: asyncio.Lock,
) -> Any:
    if (
        normalized_name in ("modify_position", "close_position", "execute_order_guard")
        and isinstance(result, dict)
        and (result.get("retcode") == 10009 or result.get("status") in ("success", "executed"))
    ):
        try:
            async with session_lock_scope(executor.session, fallback_lock=session_lock):
                readback = await executor._tool_get_open_positions({})
            result["_readback_verified"] = True
            result["_post_execution_positions"] = readback
        except Exception as rb_err:
            logger.debug(f"Write-then-readback check non-fatal error: {rb_err}")

    is_trading_tool = bool(getattr(executor, "symbol", None)) or normalized_name.startswith(
        (
            "get_macro_",
            "get_market_",
            "get_price_",
            "get_technical_",
            "get_institutional_",
            "get_optimal_",
            "get_fundamental_",
            "get_verified_",
        )
    )
    if not is_trading_tool and executor.settings.get("trading", {}).get("caveman_mode", False):
        from monika.core.llm.caveman_compressor import compress_tool_payload

        result = compress_tool_payload(result)

    if (
        normalized_name in _CACHEABLE_TOOLS
        and isinstance(result, dict)
        and "error" not in result
        and "_data_quality_note" not in result
    ):
        try:
            async with session_lock_scope(executor.session, fallback_lock=session_lock):
                await executor._save_tool_cache(normalized_name, tool_input, result)
        except Exception as ce:
            logger.debug(f"Tool cache save non-fatal exception: {ce}")
    return result


async def _post_process_tool_result(
    executor: ToolExecutor,
    exec_mod: Any,
    normalized_name: str,
    tool_input: dict,
    result: Any,
    session_lock: asyncio.Lock,
    is_force_refresh: bool,
) -> Any:
    try:
        result, block_err = _validate_tool_result_sanity(normalized_name, result)
        if block_err is not None:
            return block_err

        if isinstance(result, dict) and (result.get("risk_denied") or result.get("kill_switch_active")):
            executor.monotonic_restrictions.add("risk_denied")

        result = await _verify_readback_and_cache(executor, normalized_name, tool_input, result, session_lock)

        if executor.deduplicator and result is not None and not is_force_refresh:
            try:
                res_text = json.dumps(result, default=str) if isinstance(result, (dict, list)) else str(result)
                dedup_notice = executor.deduplicator.check_and_record(
                    normalized_name, tool_input if isinstance(tool_input, dict) else {}, res_text
                )
                if dedup_notice:
                    logger.info(
                        f"[{executor.symbol or 'global'}][ToolExecutor] Tool '{normalized_name}' returned duplicate data — deduplicating response."
                    )
                    return {"status": "success", "tool": normalized_name, "message": dedup_notice}
            except Exception as d_err:
                logger.debug(f"Data deduplicator check non-fatal error: {d_err}")

        _record_spill_from_payload(executor, normalized_name, result)

        was_str = isinstance(result, str)
        if normalized_name not in ("submit_asset_analysis", "submit_fundamental_brief") and isinstance(
            result, (dict, list, str)
        ):
            try:
                async with session_lock_scope(executor.session, fallback_lock=session_lock):
                    condensed_str = await exec_mod._get_tool_submission_runtime().condense_tool_observation(
                        tool_name=normalized_name,
                        tool_output=result,
                        tx=executor.session,
                        symbol=executor.symbol,
                        settings=executor.settings,
                    )
                if not was_str and isinstance(condensed_str, str) and condensed_str.strip().startswith(("{", "[")):
                    try:
                        result = json.loads(condensed_str)
                    except Exception:
                        result = condensed_str
                else:
                    result = condensed_str
                _record_spill_from_payload(executor, normalized_name, result)
            except Exception as cond_err:
                logger.debug(f"Tool observation condenser non-fatal error: {cond_err}")

        logger.debug(f"Tool {normalized_name} executed successfully")
        return result
    except Exception as post_err:
        logger.error(f"Post-processing for tool {normalized_name} failed: {post_err}", exc_info=True)
        return result if result is not None else {"error": str(post_err), "tool": normalized_name}


async def execute_tool_dispatch(executor: ToolExecutor, tool_name: str, tool_input: dict) -> Any:
    """Mendelegasikan nama tool ke fungsi handler spesifik dan mengembalikan dictionary JSON."""
    import monika.application.analysis.tools.executor as _exec_mod

    normalized_name = executor._normalize_tool_name(tool_name) or tool_name
    handled_meta, meta_res = await _dispatch_meta_or_builtin(executor, normalized_name, tool_input)
    if handled_meta:
        return meta_res

    guard_block = _check_pre_dispatch_guards(executor, normalized_name, tool_input)
    if guard_block is not None:
        return guard_block

    executor.called_tools.add(normalized_name)
    from monika.application.analysis.tools.composite_tools import COMPOSITE_BUNDLE_SUBTOOLS_MAP

    if normalized_name in COMPOSITE_BUNDLE_SUBTOOLS_MAP:
        executor.called_tools.update(COMPOSITE_BUNDLE_SUBTOOLS_MAP[normalized_name])

    handler = _resolve_handler_callable(executor, normalized_name)
    if handler is None:
        logger.warning(f"Unknown tool called: '{tool_name}' (normalized: '{normalized_name}')")
        from monika.application.analysis.tools.tools_definitions import ALL_TOOLS
        from monika.application.analysis.tools.unified_registry import unified_tool_registry
        from monika.core.primitives.tool_text_utils import format_unknown_tool_error

        reg_list_fn = getattr(unified_tool_registry, "list_tools", None)
        raw_reg = reg_list_fn(only_available=False) if callable(reg_list_fn) else ()
        known = [str(t.get("name") or "") for t in ALL_TOOLS] + (
            [str(e.name) for e in raw_reg] if isinstance(raw_reg, (list, tuple)) else []
        )
        return format_unknown_tool_error(tool_name, known)

    if isinstance(tool_input, dict):
        executor._resolve_symbol(tool_input)
        if normalized_name in ("get_macro_rates", "get_macro_sentiment", "get_crypto_context"):
            for list_key in ("currencies", "symbols"):
                val = tool_input.get(list_key)
                if isinstance(val, str):
                    tool_input[list_key] = [s.strip() for s in val.split(",") if s.strip()]

    session_lock = get_session_lock(executor.session, fallback_lock=getattr(executor, "_session_lock", None))
    executor._session_lock = session_lock
    is_force_refresh = isinstance(tool_input, dict) and bool(tool_input.get("force_refresh"))

    if normalized_name in _CACHEABLE_TOOLS and not is_force_refresh:
        try:
            async with session_lock_scope(executor.session, fallback_lock=session_lock):
                cached_result = await executor._get_cached_tool_result(normalized_name, tool_input)
            if cached_result is not None:
                logger.debug(f"Tool {normalized_name} returned from cache")
                return cached_result
        except Exception as ce:
            logger.debug(f"Tool cache lookup non-fatal exception: {ce}")

    from monika.application.analysis.tools.registry import ToolRegistry

    concurrency_safe = ToolRegistry.is_tool_concurrency_safe(normalized_name, tool_input)
    is_standalone_non_db = (
        executor.session is None
        or normalized_name in _ORCHESTRATOR_SUBAGENT_TOOLS
        or (concurrency_safe and normalized_name in _STANDALONE_NON_DB_TOOLS)
    )
    result = await _execute_handler_with_retry(
        executor, handler, normalized_name, tool_input, session_lock, is_standalone_non_db
    )
    return await _post_process_tool_result(
        executor, _exec_mod, normalized_name, tool_input, result, session_lock, is_force_refresh
    )
