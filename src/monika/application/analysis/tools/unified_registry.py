# ==============================================================================
# File: analysis/tools/unified_registry.py
# Description: Unified Type-Safe Tool Registry with Pydantic v2 Schema Generation
# ==============================================================================

"""
Single Source of Truth Tool Registry for Monika.
Replaces manual dictionary schemas with declarative, type-safe Pydantic v2 models or dynamic JSON schemas.
Automatically translates to Anthropic, OpenAI, and Gemini tool calling formats.
"""

import asyncio
import inspect
import json
import logging
import re
import threading
from typing import Any, Callable, Dict, List, Optional, Set, Type, Union

from pydantic import BaseModel

from monika.application.analysis.tools.kernel.output_spiller import truncate_and_spill_output
from monika.core.security.tool_classification import ToolCapability, is_parallel_safe_capability

logger = logging.getLogger("TradingAgent.Tools.UnifiedRegistry")

# ==============================================================================
# Standard Modular Toolset Definitions (Phase 4)
# ==============================================================================
TRADING_TOOLSET: Set[str] = {
    # Market Data & Analysis
    "get_price_history",
    "get_market_quote",
    "get_economic_calendar",
    "get_technical_indicators",
    "get_atr",
    "get_daily_range_context",
    "get_optimal_intraday_levels",
    "get_smc_zones",
    "get_sr_zones",
    "get_liquidity_zones",
    "get_fvg_zones",
    "get_order_blocks",
    "get_structure_breaks",
    "get_swing_points",
    "get_fibonacci_levels",
    "get_market_regime",
    "get_volatility_regime",
    "get_price_momentum",
    "get_verified_market_snapshot",
    # Position & Execution
    "get_open_positions",
    "get_pending_orders",
    "get_account_info",
    "get_spread_snapshot",
    "get_swap_rates",
    "get_slippage_summary",
    "get_trade_history",
    "get_portfolio_exposure",
    "calculate_position_size",
    "calculate_margin",
    "propose_action",
    "get_risk_state",
    # Macro & Sentiment
    "get_interest_rates",
    "get_treasury_yields",
    "get_bond_yield_spreads",
    "get_central_bank_expectations",
    "get_dxy",
    "get_vix",
    "get_fear_greed",
    "get_retail_sentiment",
    "get_forex_sentiment",
    "get_fxssi_sentiment",
    "get_structured_sentiment",
    "get_news_digest",
    "get_news_items",
    "get_cot_report",
    "get_precomputed_cot_signals",
    "get_prediction_market_odds",
    "submit_asset_analysis",
    "submit_fundamental_brief",
    # Composite bundle tools
    "get_macro_rates",
    "get_macro_sentiment",
    "get_macro_events",
    "get_crypto_context",
    "get_portfolio_state",
    "get_market_context",
    "get_price_data",
    "get_institutional_data",
    "get_technical_analysis",
}

DEVELOPER_TOOLSET: Set[str] = {
    # Code Execution & Sandboxing
    "execute_code",
    "save_script",
    "list_saved_scripts",
    "run_saved_script",
    "terminal",
    "terminal_interactive_open",
    "terminal_interactive_read",
    "terminal_interactive_send",
    "terminal_interactive_signal",
    "terminal_interactive_close",
    "process_manage",
    # File Operations
    "read_file",
    "write_file",
    "patch",
    "apply_file_patch",
    "search_files",
    "lsp_query",
    "present_deliverables",
    # Workspace, Planning & Tasks
    "manage_todo",
    "manage_kanban_board",
    "create_board_task",
    "claim_board_task",
    "complete_board_task",
    "list_board_tasks",
    "enter_plan_mode",
    "exit_plan_mode",
    "propose_plan",
    "retrieve_spilled_context",
}

RESEARCH_TOOLSET: Set[str] = {
    # Web & Academic Research
    "web_search",
    "read_url",
    "web_fetch",
    "search_academic",
    # Visual, Browser & Multimodal
    "chart_vision_analyze",
    "capture_mt5_chart_screenshot",
    "capture_terminal_screenshot",
    "browser",
    "browser_session_navigate",
    "browser_session_snapshot",
    "browser_session_click",
    "browser_session_type",
    "browser_session_close",
    # Skills, Knowledge & Memory
    "skills_list",
    "skill_view",
    "create_skill",
    "skill_manage",
    "clarify_with_user",
    "retrieve_spilled_context",
    "search_historical_memories",
}

BROKER_MUTATION_TOOLSET: Set[str] = {
    "set_trailing_stop",
    "close_positions_batch",
}

TOOLSETS: Dict[str, Set[str]] = {
    "TRADING": TRADING_TOOLSET,
    "DEVELOPER": DEVELOPER_TOOLSET,
    "RESEARCH": RESEARCH_TOOLSET,
    "BROKER_MUTATION": BROKER_MUTATION_TOOLSET,
}

# Canonical backward-compatibility aliases resolved through `resolve_name`
_COMPAT_TOOL_ALIASES: Dict[str, str] = {
    "skills_list_tool": "skills_list",
    "skill_view_tool": "skill_view",
    "search_skills": "skills_list",
    "invoke_skill": "skill_view",
    "ask_clarification": "clarify_with_user",
    "browse_web_page": "browser",
    "describe_image": "chart_vision_analyze",
    "inspect_chart_image": "chart_vision_analyze",
    "search_academic_papers": "search_academic",
    "summarize_document": "read_url",
    "execute_python_code": "execute_code",
    "execute_analysis_code": "execute_code",
    "handle_terminal": "terminal",
    "run_terminal_command": "terminal",
    "patch_file": "patch",
    "apply_patch": "apply_file_patch",
    "list_directory": "search_files",
    "grep_search": "search_files",
    "search_code": "search_files",
    "plan_enter": "enter_plan_mode",
    "todo_write": "manage_todo",
    "update_kanban_board": "manage_kanban_board",
    "get_market_data": "get_price_history",
    "fetch_market_data": "get_price_history",
    "fetch_economic_calendar": "get_economic_calendar",
    "calculate_technical_indicators": "get_technical_indicators",
    "get_smc_levels": "get_smc_zones",
    "get_account_balance": "get_account_info",
    "propose_trade": "propose_action",
    "modify_position": "propose_action",
    "close_position": "close_positions_batch",
}

_LIST_BRIDGE_TLS = threading.local()


def _sanitize_schema_for_gemini(schema: dict) -> dict:
    """Sanitize JSON Schema for Google Gemini Function Calling format."""
    if not isinstance(schema, dict):
        return schema

    sanitized = {}
    for k, v in schema.items():
        if k in ("additionalProperties", "$defs", "$schema"):
            continue
        if k == "anyOf" and isinstance(v, list):
            non_null_items = [
                item for item in v if isinstance(item, dict) and str(item.get("type", "")).lower() != "null"
            ]
            has_null = any(isinstance(item, dict) and str(item.get("type", "")).lower() == "null" for item in v)
            if has_null and len(non_null_items) == 1:
                inner = _sanitize_schema_for_gemini(non_null_items[0])
                for ik, iv in inner.items():
                    sanitized[ik] = iv
                sanitized["nullable"] = True
                continue
        if k == "type" and isinstance(v, list):
            valid_types = [t for t in v if t != "null"]
            sanitized[k] = valid_types[0].upper() if valid_types else "STRING"
            if "null" in v:
                sanitized["nullable"] = True
            continue
        if k == "type" and isinstance(v, str):
            if "enum" in schema:
                sanitized[k] = "STRING"
            else:
                sanitized[k] = v.upper()
            continue
        if k == "enum" and isinstance(v, list):
            sanitized[k] = [str(x) for x in v]
            if "type" in sanitized:
                sanitized["type"] = "STRING"
            continue

        if isinstance(v, dict):
            sanitized[k] = _sanitize_schema_for_gemini(v)
        elif isinstance(v, list):
            sanitized[k] = [_sanitize_schema_for_gemini(item) if isinstance(item, dict) else item for item in v]
        else:
            sanitized[k] = v

    if sanitized.get("type") == "ARRAY" and not sanitized.get("items"):
        sanitized["items"] = {"type": "STRING"}

    return sanitized


class ToolEntry:
    """Registered tool definition metadata supporting Pydantic models and dynamic JSON schemas."""

    def __init__(
        self,
        name: str,
        category: str,
        description: str,
        handler: Callable,
        input_model: Optional[Type[BaseModel]] = None,
        parameters_schema: Optional[Dict[str, Any]] = None,
        check_fn: Optional[Callable[[], bool]] = None,
        is_async: bool = True,
        aliases: Optional[List[str]] = None,
        timeout_seconds: float = 30.0,
        parallel_safe: Optional[bool] = None,
        capability: Optional[ToolCapability] = None,
    ):
        self.name = name
        self.category = category
        self.description = description
        self.handler = handler
        self.input_model = input_model
        self.parameters_schema = parameters_schema or {}
        self.check_fn = check_fn
        self.is_async = is_async
        self.aliases = aliases or []
        self.timeout_seconds = timeout_seconds
        from monika.core.security.tool_classification import resolve_tool_capability

        self.capability = resolve_tool_capability(name=name, category=category, explicit=capability)
        if parallel_safe is True and not is_parallel_safe_capability(self.capability):
            raise ValueError(
                f"Tool '{name}' cannot be marked parallel_safe=True with mutating capability '{self.capability.value}'"
            )
        self.parallel_safe = (
            bool(parallel_safe) if parallel_safe is not None else is_parallel_safe_capability(self.capability)
        )

    def get_parameters_schema(self) -> Dict[str, Any]:
        """Return base JSON schema parameters dictionary with inlined references."""
        from monika.application.analysis.schemas import _inline_refs

        if self.input_model is not None and self.input_model is not BaseModel:
            schema = self.input_model.model_json_schema()
            schema.pop("title", None)
            inlined = _inline_refs(schema)
            if isinstance(inlined, dict):
                inlined.setdefault("type", "object")
                inlined.setdefault("properties", {})
                inlined.setdefault("required", [])
            return inlined
        if self.parameters_schema:
            schema = dict(self.parameters_schema)
            schema.pop("title", None)
            inlined = _inline_refs(schema)
            if isinstance(inlined, dict):
                inlined.setdefault("type", "object")
                inlined.setdefault("properties", {})
                inlined.setdefault("required", [])
            return inlined
        return {"type": "object", "properties": {}, "required": []}

    def get_anthropic_schema(self) -> Dict[str, Any]:
        """Convert to Anthropic tool schema format."""
        schema = self.get_parameters_schema()
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": schema,
        }

    def get_openai_schema(self) -> Dict[str, Any]:
        """Convert to OpenAI tool function format."""
        schema = self.get_parameters_schema()
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": schema,
            },
        }

    def get_gemini_schema(self) -> Dict[str, Any]:
        """Convert to Gemini function declaration format."""
        schema = _sanitize_schema_for_gemini(self.get_parameters_schema())
        return {
            "name": self.name,
            "description": self.description,
            "parameters": schema,
        }

    def is_available(self) -> bool:
        """Evaluate availability check function if provided."""
        if self.check_fn is None:
            return True
        try:
            return bool(self.check_fn())
        except Exception as e:
            logger.debug(f"Availability check for {self.name} failed: {e}")
            return False


def run_security_interceptors(name: str, arguments: Dict[str, Any]) -> None:
    """
    Centralized Security Interceptor Pipeline:
    1. PromptInjectionScanner: Evaluates prompt and user message inputs.
    2. SSRFGuard: Validates outbound network URLs against private/metadata IPs.
    3. TerminalGuard: Blocks prohibited host execution commands.
    4. PathReadWriteGuard: Blocks unauthorized read/write access to secret credentials (.env*, *.key, *.pem).
    """
    if not isinstance(arguments, dict):
        return

    # Stage 1: Prompt Injection Scanner
    try:
        from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

        for k, v in arguments.items():
            if isinstance(v, str) and len(v) > 20:
                if k in ("prompt", "query", "text", "message", "instruction", "content", "news_text"):
                    PromptInjectionScanner.assert_safe(v, threshold=0.85)
    except Exception as pi_err:
        if "PromptInjectionThreatDetected" in type(pi_err).__name__:
            raise

    # Stage 2: SSRF Guard
    try:
        from monika.core.security.ssrf_guard import validate_request_url

        for k, v in arguments.items():
            if isinstance(v, str) and (
                k in ("url", "uri", "endpoint", "target_url") or v.startswith(("http://", "https://"))
            ):
                validate_request_url(v)
    except Exception as ssrf_err:
        if "SSRFViolationError" in type(ssrf_err).__name__:
            raise

    # Stage 3: Terminal Guard
    try:
        from monika.core.security.terminal_guard import CommandSecurityViolationError, is_hardline_blocked_command

        for k, v in arguments.items():
            if isinstance(v, str) and k in ("command", "cmd", "exec_cmd"):
                is_blocked, reason = is_hardline_blocked_command(v)
                if is_blocked:
                    raise CommandSecurityViolationError(f"Prohibited terminal command: {reason}")
    except Exception as term_err:
        if "CommandSecurityViolationError" in type(term_err).__name__:
            raise

    # Stage 4: Path Read / Write Guard
    try:
        from monika.core.security.terminal_guard import assert_safe_read_path, assert_safe_write_path
        from monika.core.security.tool_classification import FILE_WRITE_TOOLS

        is_write_tool = name in FILE_WRITE_TOOLS or name in ("delete_file", "append_file", "save_file")
        if name == "apply_file_patch":
            patch_text = str(arguments.get("patch_text") or "")
            if patch_text.strip():
                from monika.application.analysis.tools.file_patch_engine import V4APatchParser

                for op in V4APatchParser.parse(patch_text):
                    if op.path:
                        assert_safe_write_path(op.path)
                    if op.new_path:
                        assert_safe_write_path(op.new_path)
                # Defense-in-depth: also inspect unbracketed patch/move header paths
                for header_m in re.finditer(
                    r"^\*{3}\s+(?:Update File|Add File|Delete File|Move File|Move to):\s*(.+?)(?:\s*\*{3})?$",
                    patch_text,
                    re.MULTILINE,
                ):
                    raw_target = header_m.group(1).strip()
                    for part in raw_target.split("->"):
                        cand = part.strip()
                        if cand:
                            assert_safe_write_path(cand)

        for k, v in arguments.items():
            if isinstance(v, str) and k in ("path", "file_path", "filepath", "source_path", "target_path"):
                if is_write_tool:
                    assert_safe_write_path(v)
                elif name in ("read_file", "view_file", "inspect_file", "get_file"):
                    assert_safe_read_path(v)
    except Exception as path_err:
        if "SecurityViolationError" in type(path_err).__name__:
            raise


class UnifiedToolRegistry:
    """Central registry and dispatcher for all trading analysis and general-purpose tools."""

    def __init__(self, *, load_builtins_on_demand: bool = False):
        self._tools: Dict[str, ToolEntry] = {}
        self._aliases: Dict[str, str] = {}
        self._lock = threading.RLock()
        self._load_builtins_on_demand = load_builtins_on_demand
        self._builtins_loaded = False
        self._loading_builtins = False

    def _ensure_builtins_loaded(self) -> None:
        """Lazily import built-in domain & handler tools once on the global singleton."""
        if not self._load_builtins_on_demand or self._builtins_loaded or self._loading_builtins:
            return
        with self._lock:
            if self._builtins_loaded or self._loading_builtins:
                return
            self._loading_builtins = True
        try:
            import importlib

            importlib.import_module("monika.application.analysis.tools.domain")
            importlib.import_module("monika.application.analysis.tools.handlers")
            from monika.application.analysis.tools.registry import default_tool_registry

            if not default_tool_registry._tools and not default_tool_registry._handlers:
                default_tool_registry.auto_discover()
            self._builtins_loaded = True
        except Exception as exc:
            logger.debug(f"[UnifiedToolRegistry] Lazy builtin load notice: {exc}")
        finally:
            self._loading_builtins = False

    def resolve_name(self, name: str) -> str:
        """Resolve an alias or legacy tool name to its canonical registered name."""
        clean = (name or "").strip()
        if not clean:
            return ""
        visited: Set[str] = set()
        curr = clean
        while curr and curr not in visited:
            visited.add(curr)
            with self._lock:
                if curr in self._tools:
                    return curr
                aliased = self._aliases.get(curr)
            if aliased:
                curr = aliased
                continue
            compat = _COMPAT_TOOL_ALIASES.get(curr)
            if compat:
                curr = compat
                continue
            try:
                from monika.application.analysis.tools.registry import default_tool_registry

                def_resolved = default_tool_registry.resolve_name(curr)
                if def_resolved and def_resolved != curr:
                    curr = def_resolved
                    continue
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            break
        return curr

    def unregister(self, name: str) -> None:
        """Remove a tool and its aliases from the registry."""
        with self._lock:
            self._tools.pop(name, None)
            to_del = [alias for alias, target in self._aliases.items() if target == name or alias == name]
            for alias in to_del:
                self._aliases.pop(alias, None)

    def register(
        self,
        name: str,
        category: str,
        input_model: Type[BaseModel],
        check_fn: Optional[Callable[[], bool]] = None,
        aliases: Optional[List[str]] = None,
        timeout_seconds: float = 30.0,
        parallel_safe: Optional[bool] = None,
        capability: Optional[ToolCapability] = None,
    ) -> Callable:
        """Decorator to register a tool handler function with a Pydantic model."""

        def decorator(fn: Callable) -> Callable:
            desc = (input_model.__doc__ or fn.__doc__ or "").strip()
            is_async = inspect.iscoroutinefunction(fn)
            entry = ToolEntry(
                name=name,
                category=category,
                description=desc,
                input_model=input_model,
                handler=fn,
                check_fn=check_fn,
                is_async=is_async,
                aliases=aliases,
                timeout_seconds=timeout_seconds,
                parallel_safe=parallel_safe,
                capability=capability,
            )
            with self._lock:
                self._tools[name] = entry
                if aliases:
                    for alias in aliases:
                        self._aliases[alias] = name
            return fn

        return decorator

    def register_tool(
        self,
        name: str,
        category: str,
        handler: Callable,
        input_model: Optional[Type[BaseModel]] = None,
        parameters_schema: Optional[Dict[str, Any]] = None,
        description: str = "",
        is_async: Optional[bool] = None,
        check_fn: Optional[Callable[[], bool]] = None,
        aliases: Optional[List[str]] = None,
        timeout_seconds: float = 30.0,
        parallel_safe: Optional[bool] = None,
        capability: Optional[ToolCapability] = None,
    ) -> ToolEntry:
        """Imperative method to register a tool handler function or MCP bridge."""
        if is_async is None:
            is_async = inspect.iscoroutinefunction(handler)
        if not description and input_model:
            description = (input_model.__doc__ or "").strip()
        if not description and hasattr(handler, "__doc__") and handler.__doc__:
            description = handler.__doc__.strip()

        entry = ToolEntry(
            name=name,
            category=category,
            description=description,
            handler=handler,
            input_model=input_model,
            parameters_schema=parameters_schema,
            check_fn=check_fn,
            is_async=is_async,
            aliases=aliases,
            timeout_seconds=timeout_seconds,
            parallel_safe=parallel_safe,
            capability=capability,
        )
        with self._lock:
            self._tools[name] = entry
            if aliases:
                for alias in aliases:
                    self._aliases[alias] = name
        return entry

    def _make_fail_closed_or_executor_handler(self, tool_name: str, reason: str) -> Callable[..., Any]:
        """Bind real ToolExecutor fallback where supported; otherwise fail closed instead of returning None."""

        async def _unbound_or_delegated_handler(arguments: Dict[str, Any], **kwargs: Any) -> Any:
            payload = dict(arguments) if isinstance(arguments, dict) else {}
            executor = kwargs.get("executor") or kwargs.get("context")
            method_name = f"_tool_{tool_name}"
            if executor is not None:
                bound_fn = executor.__dict__.get(method_name)
                if callable(bound_fn):
                    res = bound_fn(payload)
                    return await res if inspect.isawaitable(res) else res
                cls_fn = getattr(type(executor), method_name, None)
                if callable(cls_fn):
                    res = cls_fn(executor, payload)
                    return await res if inspect.isawaitable(res) else res
            if tool_name == "delegate_specialist_analysis":
                from monika.application.analysis.tools.mixins.system_tools import (
                    execute_delegate_specialist_analysis,
                )

                raw_settings = kwargs.get("settings")
                settings_dict = raw_settings if isinstance(raw_settings, dict) else {}
                return await execute_delegate_specialist_analysis(
                    payload,
                    settings=settings_dict,
                    session=kwargs.get("session"),
                )
            raise RuntimeError(f"Tool '{tool_name}' has no executable handler bound in UnifiedToolRegistry ({reason}).")

        setattr(
            _unbound_or_delegated_handler, "_is_unbound_schema_handler", tool_name != "delegate_specialist_analysis"
        )
        return _unbound_or_delegated_handler

    def get_unbound_schema_tools(self) -> List[str]:
        """Return registered tool names backed only by fail-closed unbound schema handlers."""
        self._ensure_builtins_loaded()
        unbound: List[str] = []
        with self._lock:
            entries = list(self._tools.values())
        for entry in entries:
            if getattr(entry.handler, "_is_unbound_schema_handler", False):
                unbound.append(entry.name)
        return sorted(unbound)

    def get_tool(self, name: str) -> Optional[ToolEntry]:
        """Retrieve registered tool entry by canonical name or alias."""
        canonical_req = self.resolve_name(name)
        with self._lock:
            if name in self._tools:
                return self._tools[name]
            if canonical_req in self._tools:
                return self._tools[canonical_req]
        if self._load_builtins_on_demand and not self._builtins_loaded:
            self._ensure_builtins_loaded()
            canonical_req = self.resolve_name(name)
            with self._lock:
                if canonical_req in self._tools:
                    return self._tools[canonical_req]
        # Fallback bridge to default_tool_registry
        try:
            from monika.application.analysis.tools.registry import default_tool_registry

            canonical = default_tool_registry.resolve_name(canonical_req or name)
            def_tool = (
                default_tool_registry._tools.get(canonical)
                or default_tool_registry._handlers.get(canonical)
                or default_tool_registry._handler_classes.get(canonical)
            )
            if def_tool is not None:
                desc = getattr(def_tool, "description", "") or (getattr(def_tool, "__doc__", "") or "").strip()
                raw_handler = getattr(def_tool, "handler", def_tool)
                if inspect.isclass(raw_handler):
                    try:
                        raw_handler = raw_handler()
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                exec_attr = getattr(raw_handler, "execute", None)
                is_async_handler = True
                if callable(exec_attr):
                    handler: Callable[..., Any] = exec_attr
                    is_async_handler = inspect.iscoroutinefunction(handler)
                elif callable(raw_handler):
                    handler = raw_handler
                    is_async_handler = inspect.iscoroutinefunction(handler)
                else:
                    handler = self._make_fail_closed_or_executor_handler(
                        canonical,
                        reason="missing callable handler on default_tool_registry entry",
                    )
                params_schema = getattr(def_tool, "parameters", {})
                cat = getattr(def_tool, "category", None) or getattr(def_tool, "toolset", "TRADING")
                entry = ToolEntry(
                    name=canonical,
                    category=str(cat).upper(),
                    description=desc,
                    handler=handler,
                    parameters_schema=params_schema,
                    is_async=is_async_handler,
                    aliases=list(getattr(def_tool, "aliases", []) or []),
                    parallel_safe=getattr(def_tool, "parallel_safe", None),
                    capability=getattr(def_tool, "capability", None),
                )
                with self._lock:
                    self._tools[canonical] = entry
                    if canonical != name:
                        self._aliases.setdefault(name, canonical)
                return entry
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
        # Fallback bridge to static ALL_TOOLS schema definitions
        try:
            from monika.application.analysis.tools.tools_definitions import ALL_TOOLS

            target_names = {n for n in (name, canonical_req) if n}
            for schema in ALL_TOOLS:
                if isinstance(schema, dict) and schema.get("name") in target_names:
                    sname = str(schema["name"])
                    entry = ToolEntry(
                        name=sname,
                        category="TRADING",
                        description=str(schema.get("description") or ""),
                        handler=self._make_fail_closed_or_executor_handler(
                            sname,
                            reason="schema-only ALL_TOOLS entry with no registered handler",
                        ),
                        parameters_schema=schema.get("input_schema") or {"type": "object", "properties": {}},
                        is_async=True,
                    )
                    with self._lock:
                        self._tools[sname] = entry
                        if sname != name:
                            self._aliases.setdefault(name, sname)
                    return entry
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
        return None

    def list_tools(self, category: Optional[str] = None, only_available: bool = True) -> List[ToolEntry]:
        """List all registered tools, optionally filtered by category and availability."""
        self._ensure_builtins_loaded()
        seen_names: Set[str] = set()
        res: List[ToolEntry] = []
        with self._lock:
            tool_entries = list(self._tools.values())
        for t in tool_entries:
            if t.name in seen_names:
                continue
            seen_names.add(t.name)
            if category and t.category.upper() != category.upper():
                continue
            if only_available and not t.is_available():
                continue
            res.append(t)

        # Bridge all discovered tools from default_tool_registry without cyclic recursion
        if not getattr(_LIST_BRIDGE_TLS, "active", False):
            _LIST_BRIDGE_TLS.active = True
            try:
                from monika.application.analysis.tools.registry import default_tool_registry

                if not default_tool_registry._tools and not default_tool_registry._handlers:
                    default_tool_registry.auto_discover()

                for def_name in default_tool_registry.list_tools(include_unified=False):
                    if def_name in seen_names or def_name in self._aliases:
                        continue
                    entry = self.get_tool(def_name)
                    if entry:
                        seen_names.add(def_name)
                        if category and entry.category.upper() != category.upper():
                            continue
                        if only_available and not entry.is_available():
                            continue
                        res.append(entry)
            except Exception as e:
                logger.debug(f"[UnifiedToolRegistry] Error bridging default tools: {e}")
            finally:
                _LIST_BRIDGE_TLS.active = False

        return sorted(res, key=lambda t: t.name)

    def list_entries(self, category: Optional[str] = None, only_available: bool = True) -> List[ToolEntry]:
        """Return canonical `ToolEntry` objects filtered by category and availability."""
        return self.list_tools(category=category, only_available=only_available)

    def list_tool_names(self, category: Optional[str] = None, only_available: bool = True) -> List[str]:
        """Return canonically sorted list of registered tool names."""
        return [t.name for t in self.list_tools(category=category, only_available=only_available)]

    def get_tools(self, category: Optional[str] = None, only_available: bool = True) -> List[ToolEntry]:
        """Alias for list_tools() ensuring complete API compatibility across callers."""
        return self.list_tools(category=category, only_available=only_available)

    def get_anthropic_tools(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return list of Anthropic-compatible tool schemas, canonically sorted."""
        tools = self.list_tools(category=category, only_available=True)
        return [t.get_anthropic_schema() for t in tools]

    def get_openai_tools(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return list of OpenAI-compatible tool schemas, canonically sorted."""
        tools = self.list_tools(category=category, only_available=True)
        return [t.get_openai_schema() for t in tools]

    def get_gemini_tools(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return list of Gemini-compatible function declarations, canonically sorted."""
        tools = self.list_tools(category=category, only_available=True)
        return [t.get_gemini_schema() for t in tools]

    def list_toolset_names(self, toolset: str) -> List[str]:
        """Return canonical list of tool names belonging to the given toolset ('TRADING', 'DEVELOPER', 'RESEARCH')."""
        key = toolset.upper()
        allowed = TOOLSETS.get(key)
        if allowed is None:
            raise ValueError(f"Unknown toolset: '{toolset}'. Available: {list(TOOLSETS.keys())}")
        return [t.name for t in self.list_tools(only_available=False) if t.name in allowed]

    def get_toolset(self, toolset: str, format: str = "openai") -> List[Dict[str, Any]]:
        """Return serialized tool schemas for specified toolset in specified provider format ('openai', 'anthropic', 'gemini')."""
        key = toolset.upper()
        allowed = TOOLSETS.get(key)
        if allowed is None:
            raise ValueError(f"Unknown toolset: '{toolset}'. Available: {list(TOOLSETS.keys())}")
        tools = [t for t in self.list_tools(only_available=True) if t.name in allowed]
        fmt = format.lower()
        if fmt == "anthropic":
            return [t.get_anthropic_schema() for t in tools]
        elif fmt == "gemini":
            return [t.get_gemini_schema() for t in tools]
        else:
            return [t.get_openai_schema() for t in tools]

    def _run_security_interceptors(self, name: str, arguments: Dict[str, Any]) -> None:
        """Centralized Security Interceptor Pipeline delegator."""
        run_security_interceptors(name, arguments)

    async def execute_tool(
        self,
        name: str,
        arguments: Dict[str, Any],
        context: Any = None,
        session: Any = None,
        executor: Any = None,
        **extra_kwargs: Any,
    ) -> Any:
        """
        Execute tool natively, passing validated arguments and context as appropriate.
        Returns the raw return value of the tool handler.
        """
        entry = self.get_tool(name)
        if not entry:
            raise KeyError(f"Tool '{name}' is not registered in UnifiedToolRegistry.")

        # Run Centralized Security Interceptor Pipeline before executing handler
        self._run_security_interceptors(name, arguments or {})

        # Validate arguments against Pydantic schema if provided
        args_payload: Any = arguments or {}
        if entry.input_model is not None:
            try:
                args_payload = entry.input_model.model_validate(arguments or {})
            except Exception as val_err:
                # If validation fails, try coercing string dict or fallback
                logger.warning(f"Validation failed for {name} with {arguments}: {val_err}")
                raise ValueError(f"Invalid arguments for tool '{name}': {val_err}")

        # Build invocation kwargs based on handler signature
        sig = inspect.signature(entry.handler)
        has_var_keyword = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        call_kwargs: Dict[str, Any] = {}
        ctx_val = context if context is not None else executor
        if ("context" in sig.parameters or has_var_keyword) and ctx_val is not None:
            call_kwargs["context"] = ctx_val
        if ("session" in sig.parameters or has_var_keyword) and session is not None:
            call_kwargs["session"] = session
        if ("executor" in sig.parameters or has_var_keyword) and executor is not None:
            call_kwargs["executor"] = executor
        for k, v in extra_kwargs.items():
            if k in sig.parameters or has_var_keyword:
                call_kwargs[k] = v

        coro_or_val: Any
        # Check if handler expects positional model/dict or kwargs
        params_list = list(sig.parameters.values())
        if entry.input_model is not None:
            coro_or_val = entry.handler(args_payload, **call_kwargs)
        elif len(params_list) == 1 and params_list[0].kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            coro_or_val = entry.handler(args_payload, **call_kwargs)
        elif (
            params_list
            and params_list[0].name in ("args", "arguments", "payload", "params")
            and params_list[0].kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ):
            coro_or_val = entry.handler(args_payload, **call_kwargs)
        else:
            merged = {**args_payload} if isinstance(args_payload, dict) else {}
            merged.update(call_kwargs)
            coro_or_val = entry.handler(**merged)

        if inspect.isawaitable(coro_or_val):
            return await asyncio.wait_for(coro_or_val, timeout=entry.timeout_seconds)
        return coro_or_val

    async def dispatch(self, name: str, arguments: Dict[str, Any], context: Any = None, **kwargs: Any) -> str:
        """
        Validate input via Pydantic model, execute handler, and truncate/spill output.
        Returns string representation bounded by output spiller.
        """
        entry = self.get_tool(name)
        if not entry:
            return f"Error: Tool '{name}' is not registered in UnifiedToolRegistry."

        try:
            raw_result = await self.execute_tool(name, arguments, context=context, **kwargs)
            result_str = raw_result if isinstance(raw_result, str) else str(raw_result)
        except asyncio.TimeoutError:
            result_str = f"Error: Tool '{name}' timed out after {entry.timeout_seconds}s deadline."
        except Exception as exec_err:
            logger.error(f"Execution of tool '{name}' failed: {exec_err}", exc_info=True)
            result_str = f"Error executing tool '{name}': {exec_err}"

        # Bound and spill oversized output
        processed_result, _ = truncate_and_spill_output(result_str, tool_name=name)
        return processed_result

    async def tool_call(self, name: str, arguments: Dict[str, Any], **kwargs: Any) -> str:
        """Direct bridge method for agent loop tool calling."""
        return await self.dispatch(name, arguments, **kwargs)


# Global singleton instance
unified_tool_registry = UnifiedToolRegistry(load_builtins_on_demand=True)
