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
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from monika.application.analysis.tools.executor import ToolExecutor

logger = logging.getLogger("TradingAgent.ToolExecutor")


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


async def execute_tool_dispatch(executor: ToolExecutor, tool_name: str, tool_input: dict) -> Any:
    """Mendelegasikan nama tool ke fungsi handler spesifik dan mengembalikan dictionary JSON."""
    import monika.application.analysis.tools.executor as _exec_mod

    normalized_name = executor._normalize_tool_name(tool_name) or tool_name

    if normalized_name == "execute_analysis_code":
        from monika.application.analysis.tools.kernel.code_execution_rpc import PTCExecutor

        ptc = PTCExecutor(tool_executor=executor, settings=executor.settings)
        code_str = tool_input.get("code", "") if isinstance(tool_input, dict) else str(tool_input)
        return await ptc.execute(code=code_str)

    if normalized_name == "todo_write":
        return await executor._tool_todo_write(tool_input)

    if normalized_name == "search_tools":
        from monika.application.agent.chat_tool_policy import ChatToolPolicy
        from monika.application.analysis.tools.tool_registry import default_registry

        query = tool_input.get("query", "") if isinstance(tool_input, dict) else str(tool_input)
        limit = int(tool_input.get("limit", 5)) if isinstance(tool_input, dict) else 5
        is_non_admin = getattr(executor, "is_admin", None) is False
        raw_matches = default_registry.search_tools(query, limit=max(limit * 3, 15) if is_non_admin else limit)
        if is_non_admin:
            blocked = set(ChatToolPolicy.DANGEROUS_DEV_TOOLS) | {
                "query_database_sql",
                "read_database_records",
                "inspect_database_schema",
                "backup_database",
                "restart_mt5_service",
                "update_config_parameter",
                "manage_cron",
                "skill_manage",
                "create_skill",
                "capture_terminal_screenshot",
            }
            matches = [m for m in raw_matches if str(m.get("name") or "") not in blocked][:limit]
        else:
            matches = raw_matches[:limit]
        return {"status": "success", "query": query, "matches": matches}

    if normalized_name == "describe_tool":
        from monika.application.agent.chat_tool_policy import ChatToolPolicy
        from monika.application.analysis.tools.tool_registry import default_registry
        from monika.application.analysis.tools.unified_registry import unified_tool_registry
        from monika.core.security.tool_classification import normalize_tool_category

        name_to_desc = tool_input.get("tool_name", "") if isinstance(tool_input, dict) else str(tool_input)
        canonical = unified_tool_registry.resolve_name(name_to_desc)
        if getattr(executor, "is_admin", None) is False:
            blocked = set(ChatToolPolicy.DANGEROUS_DEV_TOOLS) | {
                "query_database_sql",
                "read_database_records",
                "inspect_database_schema",
                "backup_database",
                "restart_mt5_service",
                "update_config_parameter",
                "manage_cron",
                "skill_manage",
                "create_skill",
                "capture_terminal_screenshot",
            }
            if canonical in blocked or name_to_desc in blocked:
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
            return {
                "status": "success",
                "tool": schema,
                "schemas": [schema],
                "category": canon_cat,
                "activated": True,
            }
        return {
            "status": "error",
            "activated": False,
            "message": f"Tool '{name_to_desc}' not found in registry.",
        }

    if normalized_name == "load_tool_category":
        from monika.application.analysis.tools.domain.tool_search_tools import get_non_admin_blocked_tools
        from monika.application.analysis.tools.tool_registry import default_registry

        category = tool_input.get("category", "") if isinstance(tool_input, dict) else str(tool_input)
        schemas = default_registry.load_category(category)
        if getattr(executor, "is_admin", None) is False:
            blocked = get_non_admin_blocked_tools()
            schemas = [s for s in schemas if str(s.get("name") or "") not in blocked]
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

        DATA_READING_TOOLS = DATA_READ_TOOLS | {
            "get_price_momentum",
            "execute_price_data",
            "execute_technical_analysis",
            "get_multi_timeframe_summary",
            "get_price_data",
            "get_technical_analysis",
            "get_market_context",
            "get_institutional_data",
        }
        if not (executor.effective_called_tools & DATA_READING_TOOLS):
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

    executor.called_tools.add(normalized_name)
    from monika.application.analysis.tools.composite_tools import COMPOSITE_BUNDLE_SUBTOOLS_MAP

    if normalized_name in COMPOSITE_BUNDLE_SUBTOOLS_MAP:
        executor.called_tools.update(COMPOSITE_BUNDLE_SUBTOOLS_MAP[normalized_name])

    handler = None
    domain_candidates = [
        executor.execution_handlers,
        executor.position_handlers,
        executor.macro_handlers,
        executor.sentiment_handlers,
        executor.technical_handlers,
    ]
    for dh in domain_candidates:
        if hasattr(dh, normalized_name):
            target_func = getattr(dh, normalized_name)

            async def _delegated_wrapper(inp_dict: dict, _fn=target_func):
                params = dict(inp_dict) if isinstance(inp_dict, dict) else {}
                if "session" not in params:
                    params["session"] = executor.session
                return await _fn(**params)

            handler = _delegated_wrapper
            break

    if handler is None:
        if f"_tool_{normalized_name}" in executor.__dict__:
            handler = executor.__dict__[f"_tool_{normalized_name}"]
        elif hasattr(executor.__class__, f"_tool_{normalized_name}"):
            handler = getattr(executor, f"_tool_{normalized_name}")

    if handler is None:
        try:
            from monika.application.analysis.tools.unified_registry import unified_tool_registry

            u_entry = unified_tool_registry.get_tool(normalized_name)
            if u_entry is not None:

                async def _unified_wrapper(inp_dict: dict, _ue=u_entry):
                    params = dict(inp_dict) if isinstance(inp_dict, dict) else {}
                    res = await unified_tool_registry.execute_tool(
                        _ue.name, params, session=executor.session, executor=executor
                    )
                    if isinstance(res, str):
                        try:
                            res = json.loads(res)
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
                    return res

                handler = _unified_wrapper
        except Exception as _unif_err:
            logger.debug(f"UnifiedToolRegistry dispatch error for '{normalized_name}': {_unif_err}")

    reg = getattr(executor, "registry", None)
    if handler is None and reg is not None:
        try:
            reg_handler = reg.get(normalized_name, settings=executor.settings)
            if reg_handler is not None:

                async def _reg_wrapper(inp_dict: dict, _rh=reg_handler):
                    if hasattr(_rh, "execute"):
                        res = await _rh.execute(inp_dict, executor.session, executor=executor)
                    elif hasattr(_rh, "handler"):
                        target_fn = _rh.handler
                        sig = inspect.signature(target_fn)
                        params = list(sig.parameters.values())
                        if len(params) == 1 and params[0].kind in (
                            inspect.Parameter.POSITIONAL_ONLY,
                            inspect.Parameter.POSITIONAL_OR_KEYWORD,
                        ):
                            if inspect.iscoroutinefunction(target_fn):
                                res = await target_fn(inp_dict)
                            else:
                                res = target_fn(inp_dict)
                        elif params and params[0].name in ("args", "arguments", "payload"):
                            if inspect.iscoroutinefunction(target_fn):
                                res = await target_fn(inp_dict, session=executor.session, executor=executor)
                            else:
                                res = target_fn(inp_dict, session=executor.session, executor=executor)
                        else:
                            if inspect.iscoroutinefunction(target_fn):
                                res = await target_fn(**inp_dict)
                            else:
                                res = target_fn(**inp_dict)
                    elif callable(_rh):
                        res = _rh(inp_dict)
                    else:
                        res = str(_rh)
                    if isinstance(res, str):
                        try:
                            res = json.loads(res)
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
                    return res

                handler = _reg_wrapper
        except Exception as _reg_err:
            logger.debug(f"Registry dispatch error for '{normalized_name}': {_reg_err}")

    if handler is None:
        logger.warning(f"Unknown tool called: '{tool_name}' (normalized: '{normalized_name}')")
        return {
            "error": f"Unknown tool: '{tool_name}'. Please call one of the valid registered tools.",
            "tool": tool_name,
            "error_type": "UnknownToolError",
            "suggested_action": "Verify tool name and invoke a valid registered tool.",
        }

    if isinstance(tool_input, dict):
        executor._resolve_symbol(tool_input)
        if normalized_name in ("get_macro_rates", "get_macro_sentiment", "get_crypto_context"):
            for list_key in ("currencies", "symbols"):
                val = tool_input.get(list_key)
                if isinstance(val, str):
                    tool_input[list_key] = [s.strip() for s in val.split(",") if s.strip()]

    cacheable_tools = ["get_treasury_yields", "get_bond_yield_spreads", "get_interest_rates"]
    is_force_refresh = isinstance(tool_input, dict) and bool(tool_input.get("force_refresh"))

    if normalized_name in cacheable_tools and not is_force_refresh:
        try:
            cached_result = await executor._get_cached_tool_result(normalized_name, tool_input)
            if cached_result is not None:
                logger.debug(f"Tool {normalized_name} returned from cache")
                return cached_result
        except Exception as ce:
            logger.debug(f"Tool cache lookup non-fatal exception: {ce}")

    from monika.application.analysis.tools.registry import ToolRegistry

    concurrency_safe = ToolRegistry.is_tool_concurrency_safe(normalized_name, tool_input)

    session_lock = getattr(executor.session, "_session_lock", None) or getattr(executor, "_session_lock", None)
    if session_lock is None:
        session_lock = asyncio.Lock()
        executor._session_lock = session_lock
        if executor.session is not None:
            setattr(executor.session, "_session_lock", session_lock)

    STANDALONE_NON_DB_TOOLS = frozenset(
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

    is_standalone_non_db = executor.session is None or (concurrency_safe and normalized_name in STANDALONE_NON_DB_TOOLS)

    _ABORTED_TX_TERMS = (
        "infailedsqltransactionerror",
        "current transaction is aborted",
        "pendingrollbackerror",
        "rollback() fully before proceeding",
    )

    async def _safe_session_rollback() -> None:
        if executor.session is None:
            return
        try:
            if getattr(session_lock, "_owner_task", None) is _cur_task:
                await executor.session.rollback()
            else:
                async with session_lock:
                    setattr(session_lock, "_owner_task", _cur_task)
                    try:
                        await executor.session.rollback()
                    finally:
                        setattr(session_lock, "_owner_task", None)
        except Exception as rb_err:
            logger.debug(f"Session rollback non-fatal: {rb_err}")

    result = None
    max_db_attempts = 2
    force_session_lock = False

    _cur_task = asyncio.current_task()
    db_attempt = 0
    while True:
        try:
            if is_standalone_non_db and not force_session_lock:
                result = await handler(tool_input)
            elif getattr(session_lock, "_owner_task", None) is _cur_task:
                result = await handler(tool_input)
            else:
                async with session_lock:
                    setattr(session_lock, "_owner_task", _cur_task)
                    try:
                        result = await handler(tool_input)
                    finally:
                        setattr(session_lock, "_owner_task", None)
            if executor.session is not None:
                err_payload = str(result.get("error", "")).lower() if isinstance(result, dict) else ""
                is_aborted_payload = any(term in err_payload for term in _ABORTED_TX_TERMS)
                is_inactive_sess = getattr(executor.session, "is_active", True) is False
                if is_aborted_payload or is_inactive_sess:
                    await _safe_session_rollback()
                    if is_aborted_payload and db_attempt < max_db_attempts - 1:
                        logger.warning(
                            f"Aborted transaction detected in '{normalized_name}' result "
                            f"(attempt {db_attempt + 1}/{max_db_attempts}). Rolled back and retrying..."
                        )
                        await asyncio.sleep(0.05)
                        force_session_lock = True
                        db_attempt += 1
                        continue
            break
        except asyncio.CancelledError:
            await _safe_session_rollback()
            raise
        except Exception as e:
            err_text = str(e).lower()
            is_concurrency_error = (
                "another operation is in progress" in err_text
                or "cannot perform operation" in err_text
                or "concurrent operations are not permitted" in err_text
                or "provisioning a new connection" in err_text
                or "operation already in progress" in err_text
                or "recursive use of cursors not allowed" in err_text
                or "database is locked" in err_text
                or "in 'prepared' state" in err_text
                or "unknown protocol state" in err_text
                or any(term in err_text for term in _ABORTED_TX_TERMS)
            )
            if is_concurrency_error and db_attempt < max_db_attempts - 1:
                logger.warning(
                    f"Session contention on tool '{normalized_name}' (attempt {db_attempt + 1}/{max_db_attempts}): {e}. "
                    f"Rolling back and retrying in 50ms under serial session lock..."
                )
                await _safe_session_rollback()

                await asyncio.sleep(0.05)
                force_session_lock = True
                db_attempt += 1
                continue

            await _safe_session_rollback()

            logger.error(f"Tool {normalized_name} failed with {type(e).__name__}: {str(e)[:300]}", exc_info=True)
            return {"error": str(e), "tool": normalized_name, "error_type": type(e).__name__}

    try:
        if isinstance(result, dict) and (result.get("risk_denied") or result.get("kill_switch_active")):
            executor.monotonic_restrictions.add("risk_denied")

        if normalized_name in ("modify_position", "close_position", "execute_order_guard") and isinstance(result, dict):
            if result.get("retcode") == 10009 or result.get("status") in ("success", "executed"):
                try:
                    readback = await executor._tool_get_open_positions({})
                    result["_readback_verified"] = True
                    result["_post_execution_positions"] = readback
                except Exception as rb_err:
                    logger.debug(f"Write-then-readback check non-fatal error: {rb_err}")

        if executor.settings.get("trading", {}).get("caveman_mode", False):
            from monika.core.llm.caveman_compressor import compress_tool_payload

            result = compress_tool_payload(result)

        if normalized_name in cacheable_tools and isinstance(result, dict) and "error" not in result:
            try:
                await executor._save_tool_cache(normalized_name, tool_input, result)
            except Exception as ce:
                logger.debug(f"Tool cache save non-fatal exception: {ce}")

        if normalized_name not in ("submit_asset_analysis", "submit_fundamental_brief") and isinstance(
            result, (dict, list)
        ):
            try:
                condensed_str = await _exec_mod._get_tool_submission_runtime().condense_tool_observation(
                    tool_name=normalized_name,
                    tool_output=result,
                    tx=executor.session,
                    symbol=executor.symbol,
                    settings=executor.settings,
                )
                if isinstance(condensed_str, str) and condensed_str.strip().startswith(("{", "[")):
                    try:
                        result = json.loads(condensed_str)
                    except Exception:
                        result = condensed_str
                else:
                    result = condensed_str
            except Exception as cond_err:
                logger.debug(f"Tool observation condenser non-fatal error: {cond_err}")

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

        logger.debug(f"Tool {normalized_name} executed successfully")
        return result
    except Exception as post_err:
        logger.error(f"Post-processing for tool {normalized_name} failed: {post_err}", exc_info=True)
        return result if result is not None else {"error": str(post_err), "tool": normalized_name}
