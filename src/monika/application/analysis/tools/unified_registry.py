# ==============================================================================
# File: analysis/tools/unified_registry.py
# Description: Unified Type-Safe Tool Registry with Pydantic v2 Schema Generation
# ==============================================================================

"""
Single Source of Truth Tool Registry for Monika.
Replaces manual dictionary schemas with declarative, type-safe Pydantic v2 models or dynamic JSON schemas.
Automatically translates to Anthropic, OpenAI, and Gemini tool calling formats.
"""

import copy
import logging
import threading
from typing import Any, Callable, Dict, List, Optional, Set, Type

from pydantic import BaseModel

from monika.application.analysis.tools._registry_schema_views import (
    dispatch_registry_tool,
    execute_registry_tool,
    get_registry_tool,
    get_toolset_impl,
    get_unbound_schema_tools_impl,
    list_registry_tools,
    list_toolset_names_impl,
    make_fail_closed_or_executor_handler,
    register_decorator,
    register_tool_entry,
    resolve_registry_name,
    run_security_interceptors_impl,
    unregister_tool,
)
from monika.application.analysis.tools.kernel.output_spiller import truncate_and_spill_output
from monika.core.security.tool_classification import ToolCapability, is_parallel_safe_capability

logger = logging.getLogger("TradingAgent.Tools.UnifiedRegistry")

# ==============================================================================
# Standard Modular Toolset Definitions (Phase 4)
# ==============================================================================
TRADING_TOOLSET: Set[str] = {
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
    "get_comprehensive_asset_brief",
    "get_open_positions",
    "get_pending_orders",
    "get_account_info",
    "get_spread_snapshot",
    "get_swap_rates",
    "get_slippage_summary",
    "get_trade_history",
    "get_mt5_deal_history",
    "get_mt5_order_history",
    "get_mt5_broker_logs",
    "get_mt5_terminal_info",
    "get_broker_expenses_summary",
    "get_portfolio_exposure",
    "calculate_position_size",
    "calculate_margin",
    "propose_action",
    "get_risk_state",
    "get_interest_rates",
    "get_treasury_yields",
    "get_bond_yield_spreads",
    "get_central_bank_expectations",
    "get_dxy",
    "get_vix",
    "get_fear_greed_index",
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
    "read_file",
    "write_file",
    "patch",
    "apply_file_patch",
    "search_files",
    "lsp_query",
    "present_deliverables",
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
    "web_search",
    "read_url",
    "web_fetch",
    "search_academic",
    "chart_vision_analyze",
    "capture_mt5_chart_screenshot",
    "inspect_user_chart",
    "manage_chart_drawings",
    "capture_terminal_screenshot",
    "browser",
    "browser_session_navigate",
    "browser_session_snapshot",
    "browser_session_click",
    "browser_session_type",
    "browser_session_close",
    "skills_list",
    "skill_view",
    "create_skill",
    "skill_manage",
    "bind_skill_to_agents",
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

_COMPAT_TOOL_ALIASES: Dict[str, str] = {
    "skills_list_tool": "skills_list",
    "skill_view_tool": "skill_view",
    "search_skills": "skills_list",
    "invoke_skill": "skill_view",
    "ask_clarification": "clarify_with_user",
    "clarify": "clarify_with_user",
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
    "update_kanban_board": "manage_kanban_board",
    "get_market_data": "get_price_history",
    "fetch_market_data": "get_price_history",
    "fetch_economic_calendar": "get_economic_calendar",
    "calculate_technical_indicators": "get_technical_indicators",
    "get_smc_levels": "get_smc_zones",
    "get_account_balance": "get_account_info",
    "search_web": "web_search",
    "google_search": "web_search",
    "academic_search": "search_academic",
    "arxiv_search": "search_academic",
    "fetch_url": "read_url",
    "url_reader": "read_url",
    "web_fetch": "read_url",
    "submit_fundamental": "submit_fundamental_brief",
    "submit_fundamental_analysis": "submit_fundamental_brief",
    "submit_fundamental_brief_schema": "submit_fundamental_brief",
    "submit_asset": "submit_asset_analysis",
    "submit_trade_analysis": "submit_asset_analysis",
    "submit_asset_analysis_schema": "submit_asset_analysis",
    "propose_trade": "propose_action",
    "modify_position": "propose_action",
    "modify_positions": "propose_action",
    "close_position": "close_positions_batch",
    "close_positions": "close_positions_batch",
    "cron_manage": "manage_cron",
    "schedule_cron_job": "manage_cron",
    "delegate_specialist": "delegate_specialist_analysis",
    "todo": "todo_write",
    "save_intelligence": "save_market_intelligence",
    "save_intel": "save_market_intelligence",
    "archive_intel": "archive_market_intelligence",
}

_LIST_BRIDGE_TLS = threading.local()


def _clone_schema_value(val: Any) -> Any:
    """Fast isolated clone for JSON schema structures with copy.deepcopy fallback."""
    if isinstance(val, dict):
        return {k: _clone_schema_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_clone_schema_value(item) for item in val]
    if isinstance(val, (str, int, float, bool)) or val is None:
        return val
    return copy.deepcopy(val)


def _normalize_input_examples(examples: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Return a defensively cloned list of dict input examples for schema emission."""
    if not examples:
        return []
    return [_clone_schema_value(item) for item in examples if isinstance(item, dict)]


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
        input_examples: Optional[List[Dict[str, Any]]] = None,
        defer_loading: bool = False,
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
        self.input_examples: List[Dict[str, Any]] = _normalize_input_examples(input_examples)
        self.defer_loading: bool = bool(defer_loading)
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
        schema = self.get_parameters_schema()
        out: Dict[str, Any] = {"name": self.name, "description": self.description, "input_schema": schema}
        if self.input_examples:
            out["input_examples"] = _clone_schema_value(self.input_examples)
        if self.defer_loading:
            out["defer_loading"] = True
        return out

    def get_openai_schema(self) -> Dict[str, Any]:
        schema = self.get_parameters_schema()
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": schema},
        }

    def get_gemini_schema(self) -> Dict[str, Any]:
        schema = _sanitize_schema_for_gemini(self.get_parameters_schema())
        return {"name": self.name, "description": self.description, "parameters": schema}

    def is_available(self) -> bool:
        if self.check_fn is None:
            return True
        try:
            return bool(self.check_fn())
        except Exception as e:
            logger.debug(f"Availability check for {self.name} failed: {e}")
            return False


def run_security_interceptors(name: str, arguments: Dict[str, Any]) -> None:
    """Centralized Security Interceptor Pipeline."""
    run_security_interceptors_impl(name, arguments)


class UnifiedToolRegistry:
    """Central registry and dispatcher for all trading analysis and general-purpose tools."""

    def __init__(self, *, load_builtins_on_demand: bool = False):
        self._tools: Dict[str, ToolEntry] = {}
        self._aliases: Dict[str, str] = {}
        self._lock = threading.RLock()
        self._schema_version: int = 0
        self._schema_cache: Dict[tuple[Any, ...], List[Dict[str, Any]]] = {}
        self._load_builtins_on_demand = load_builtins_on_demand
        self._builtins_loaded = False
        self._loading_builtins = False
        self._post_domain_hooks: List[Callable[[], Any]] = []

    def _invalidate_schema_cache(self) -> None:
        with self._lock:
            self._schema_version += 1
            self._schema_cache.clear()

    def _get_cached_schemas(
        self,
        fmt: str,
        *,
        category: Optional[str] = None,
        allowed_names: Optional[Set[str]] = None,
        toolset_key: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        tools = self.list_tools(category=category, only_available=True)
        if allowed_names is not None:
            tools = [t for t in tools if t.name in allowed_names]
        names_key = tuple(t.name for t in tools)
        cache_key = (
            fmt,
            category.upper() if category else None,
            toolset_key,
            names_key,
        )
        with self._lock:
            cached = self._schema_cache.get(cache_key)
            if cached is not None:
                return [_clone_schema_value(item) for item in cached]

            if fmt == "anthropic":
                built = [t.get_anthropic_schema() for t in tools]
            elif fmt == "gemini":
                built = [t.get_gemini_schema() for t in tools]
            else:
                built = [t.get_openai_schema() for t in tools]

            self._schema_cache[cache_key] = built
            return [_clone_schema_value(item) for item in built]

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

    def register_post_domain_hook(self, hook: Callable[[], Any]) -> None:
        """Register an idempotent callback invoked once domain tool modules finish loading."""
        with self._lock:
            if hook not in self._post_domain_hooks:
                self._post_domain_hooks.append(hook)

    def run_post_domain_hooks(self) -> None:
        """Run registered post-domain initialization callbacks."""
        with self._lock:
            hooks = list(self._post_domain_hooks)
        for hook in hooks:
            hook()

    def resolve_name(self, name: str) -> str:
        return resolve_registry_name(self, name)

    def unregister(self, name: str) -> None:
        unregister_tool(self, name)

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
        input_examples: Optional[List[Dict[str, Any]]] = None,
        defer_loading: bool = False,
    ) -> Callable:
        return register_decorator(
            self,
            name=name,
            category=category,
            input_model=input_model,
            check_fn=check_fn,
            aliases=aliases,
            timeout_seconds=timeout_seconds,
            parallel_safe=parallel_safe,
            capability=capability,
            input_examples=input_examples,
            defer_loading=defer_loading,
        )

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
        input_examples: Optional[List[Dict[str, Any]]] = None,
        defer_loading: Optional[bool] = None,
    ) -> ToolEntry:
        return register_tool_entry(
            self,
            name=name,
            category=category,
            handler=handler,
            input_model=input_model,
            parameters_schema=parameters_schema,
            description=description,
            is_async=is_async,
            check_fn=check_fn,
            aliases=aliases,
            timeout_seconds=timeout_seconds,
            parallel_safe=parallel_safe,
            capability=capability,
            input_examples=input_examples,
            defer_loading=defer_loading,
        )

    def _make_fail_closed_or_executor_handler(self, tool_name: str, reason: str) -> Callable[..., Any]:
        return make_fail_closed_or_executor_handler(tool_name, reason)

    def get_unbound_schema_tools(self) -> List[str]:
        return get_unbound_schema_tools_impl(self)

    def get_tool(self, name: str) -> Optional[ToolEntry]:
        return get_registry_tool(self, name)

    def list_tools(
        self,
        category: Optional[str] = None,
        only_available: bool = True,
        include_deferred: bool = True,
    ) -> List[ToolEntry]:
        return list_registry_tools(
            self,
            category=category,
            only_available=only_available,
            include_deferred=include_deferred,
        )

    def get_deferred_tool_names(self) -> List[str]:
        """Return sorted canonical names of tools marked with defer_loading=True."""
        return [t.name for t in self.list_tools(only_available=False, include_deferred=True) if t.defer_loading]

    def list_entries(self, category: Optional[str] = None, only_available: bool = True) -> List[ToolEntry]:
        return self.list_tools(category=category, only_available=only_available)

    def list_tool_names(self, category: Optional[str] = None, only_available: bool = True) -> List[str]:
        return [t.name for t in self.list_tools(category=category, only_available=only_available)]

    def get_tools(self, category: Optional[str] = None, only_available: bool = True) -> List[ToolEntry]:
        return self.list_tools(category=category, only_available=only_available)

    def get_anthropic_tools(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        return self._get_cached_schemas("anthropic", category=category)

    def get_openai_tools(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        return self._get_cached_schemas("openai", category=category)

    def get_gemini_tools(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        return self._get_cached_schemas("gemini", category=category)

    def list_toolset_names(self, toolset: str) -> List[str]:
        return list_toolset_names_impl(self, toolset)

    def get_toolset(self, toolset: str, format: str = "openai") -> List[Dict[str, Any]]:
        return get_toolset_impl(self, toolset, format=format)

    def _run_security_interceptors(self, name: str, arguments: Dict[str, Any]) -> None:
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
        return await execute_registry_tool(
            self,
            name=name,
            arguments=arguments,
            context=context,
            session=session,
            executor=executor,
            **extra_kwargs,
        )

    async def dispatch(self, name: str, arguments: Dict[str, Any], context: Any = None, **kwargs: Any) -> str:
        return await dispatch_registry_tool(self, name, arguments, context=context, **kwargs)

    async def tool_call(self, name: str, arguments: Dict[str, Any], **kwargs: Any) -> str:
        return await self.dispatch(name, arguments, **kwargs)


# Global singleton instance
unified_tool_registry = UnifiedToolRegistry(load_builtins_on_demand=True)

__all__ = [
    "BROKER_MUTATION_TOOLSET",
    "DEVELOPER_TOOLSET",
    "RESEARCH_TOOLSET",
    "TOOLSETS",
    "TRADING_TOOLSET",
    "ToolCapability",
    "ToolEntry",
    "UnifiedToolRegistry",
    "_sanitize_schema_for_gemini",
    "run_security_interceptors",
    "truncate_and_spill_output",
    "unified_tool_registry",
]
