# ==============================================================================
# File: analysis/tools/_registry_schema_views.py
# ==============================================================================

"""
Internal registry resolution, schema view projection, security interceptor pipeline,
and execution dispatch helpers for UnifiedToolRegistry.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import sys
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Type

from pydantic import BaseModel

from monika.application.analysis.tools.kernel.output_spiller import truncate_and_spill_output
from monika.core.security.tool_classification import ToolCapability

if TYPE_CHECKING:
    from monika.application.analysis.tools.unified_registry import ToolEntry, UnifiedToolRegistry

logger = logging.getLogger("TradingAgent.Tools.UnifiedRegistry")

_CANONICAL_DEF_INDEX: Optional[Dict[str, Dict[str, Any]]] = None


class ToolArgumentValidationError(ValueError):
    """Raised when tool input arguments fail Pydantic schema validation before handler execution."""

    def __init__(self, message: str, *, tool_name: str = "", validation_error: Any = None) -> None:
        super().__init__(message)
        self.tool_name = tool_name
        self.validation_error = validation_error


def _get_canonical_definition_index() -> Dict[str, Dict[str, Any]]:
    """Build a circular-import-safe index of tool schemas from pure definition submodules."""
    global _CANONICAL_DEF_INDEX
    if _CANONICAL_DEF_INDEX is not None:
        return _CANONICAL_DEF_INDEX
    from monika.application.analysis.tools.definitions import (
        _model_catalog as _def_model_catalog,
        _strategy_lab as _def_strategy_lab,
        _system_extended as _def_system_extended,
        _triggers as _def_triggers,
        files as _def_files,
        intelligence as _def_intelligence,
        macro as _def_macro,
        market as _def_market,
        smc as _def_smc,
        system as _def_system,
        trading as _def_trading,
    )

    index: Dict[str, Dict[str, Any]] = {}
    for mod in (
        _def_macro,
        _def_market,
        _def_smc,
        _def_trading,
        _def_intelligence,
        _def_system,
        _def_files,
        _def_model_catalog,
        _def_strategy_lab,
        _def_system_extended,
        _def_triggers,
    ):
        for val in vars(mod).values():
            if isinstance(val, dict) and isinstance(val.get("name"), str) and val["name"].strip():
                tname = val["name"].strip()
                existing = index.get(tname)
                has_desc = bool(str(val.get("description") or "").strip())
                if existing is None or (has_desc and not str(existing.get("description") or "").strip()):
                    index[tname] = val
    _CANONICAL_DEF_INDEX = index
    return index


def _enrich_description_and_schema(
    canonical: str,
    desc: str,
    params_schema: Optional[Dict[str, Any]],
    handler_obj: Any = None,
) -> tuple[str, Dict[str, Any]]:
    """Fill missing description or JSON schema from canonical pure definitions or handler docstrings."""
    clean_desc = (desc or "").strip()
    schema: Dict[str, Any] = dict(params_schema) if isinstance(params_schema, dict) else {}
    cur_props = schema.get("properties")
    has_props = isinstance(cur_props, dict) and bool(cur_props)

    td = _get_canonical_definition_index().get(canonical)
    if isinstance(td, dict):
        if not clean_desc and isinstance(td.get("description"), str) and td["description"].strip():
            clean_desc = td["description"].strip()
        td_schema = td.get("input_schema") or td.get("parameters")
        if isinstance(td_schema, dict) and td_schema:
            if not has_props:
                schema = dict(td_schema)
            else:
                td_props = td_schema.get("properties")
                if isinstance(td_props, dict) and td_props and isinstance(cur_props, dict):
                    schema["properties"] = {**td_props, **cur_props}

    if not clean_desc and handler_obj is not None:
        mod_name = getattr(handler_obj, "__module__", None) or getattr(type(handler_obj), "__module__", None)
        if isinstance(mod_name, str) and mod_name:
            try:
                import sys

                mod = sys.modules.get(mod_name)
                if mod is not None:
                    fn = getattr(mod, f"handle_{canonical}", None) or getattr(mod, canonical, None)
                    fn_doc = inspect.getdoc(fn) if fn is not None else None
                    if fn_doc:
                        clean_desc = fn_doc.splitlines()[0].strip()
            except Exception as exc:
                logger.debug("Handler docstring fallback inspection skipped: %s", exc)

    if not clean_desc:
        clean_desc = f"Execute Monika tool '{canonical.replace('_', ' ')}'."
    return clean_desc, schema


def run_security_interceptors_impl(name: str, arguments: Dict[str, Any]) -> None:
    """
    Centralized Security Interceptor Pipeline:
    1. PromptInjectionScanner: Evaluates prompt and user message inputs.
    2. SSRFGuard: Validates outbound network URLs against private/metadata IPs.
    3. TerminalGuard: Blocks prohibited host execution commands.
    4. PathReadWriteGuard: Blocks unauthorized read/write access to secret credentials (.env*, *.key, *.pem).
    """
    if not isinstance(arguments, dict):
        return

    try:
        from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

        for k, v in arguments.items():
            if isinstance(v, str) and len(v) > 20:
                if k in ("prompt", "query", "text", "message", "instruction", "content", "news_text"):
                    PromptInjectionScanner.assert_safe(v, threshold=0.85)
    except Exception as pi_err:
        if "PromptInjectionThreatDetected" in type(pi_err).__name__:
            raise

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

    try:
        from monika.core.security.terminal_guard import assert_safe_read_path, assert_safe_write_path
        from monika.core.security.tool_classification import is_file_write_tool

        is_write_tool = is_file_write_tool(name)
        if name == "apply_file_patch":
            patch_text = str(arguments.get("patch_text") or "")
            if patch_text.strip():
                from monika.application.analysis.tools.file_patch_engine import V4APatchParser

                for op in V4APatchParser.parse(patch_text):
                    if op.path:
                        assert_safe_write_path(op.path)
                    if op.new_path:
                        assert_safe_write_path(op.new_path)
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


def resolve_registry_name(registry: UnifiedToolRegistry, name: str) -> str:
    """Resolve an alias or legacy tool name to its canonical registered name."""
    import monika.application.analysis.tools.unified_registry as _ur

    clean = (name or "").strip().strip("\"'` ")
    if clean.endswith("()"):
        clean = clean[:-2].strip()
    for ns in ("tools.", "functions.", "tool.", "fn.", "default.", "modules."):
        if clean.startswith(ns):
            clean = clean[len(ns) :].strip()
    if not clean:
        return ""
    visited: Set[str] = set()
    curr = clean
    while curr and curr not in visited:
        visited.add(curr)
        with registry._lock:
            if curr in registry._tools:
                return curr
            aliased = registry._aliases.get(curr)
        if aliased:
            curr = aliased
            continue
        compat = _ur._COMPAT_TOOL_ALIASES.get(curr)
        if compat:
            curr = compat
            continue
        try:
            from monika.application.analysis.tools.registry import default_tool_registry

            def_resolved = default_tool_registry.resolve_name(curr)
            if def_resolved and def_resolved != curr:
                curr = def_resolved
                continue
        except Exception as exc:
            logger.debug("Default alias resolution stopped at %s: %s", curr, exc)
        break
    return curr


def unregister_tool(registry: UnifiedToolRegistry, name: str) -> None:
    """Remove a tool and its aliases from the registry."""
    with registry._lock:
        registry._tools.pop(name, None)
        to_del = [alias for alias, target in registry._aliases.items() if target == name or alias == name]
        for alias in to_del:
            registry._aliases.pop(alias, None)
        registry._invalidate_schema_cache()


def register_decorator(
    registry: UnifiedToolRegistry,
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
    """Decorator to register a tool handler function with a Pydantic model."""
    import monika.application.analysis.tools.unified_registry as _ur

    def decorator(fn: Callable) -> Callable:
        desc = (input_model.__doc__ or fn.__doc__ or "").strip()
        is_async = inspect.iscoroutinefunction(fn)
        entry = _ur.ToolEntry(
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
            input_examples=input_examples,
            defer_loading=defer_loading,
        )
        with registry._lock:
            registry._tools[name] = entry
            if aliases:
                for alias in aliases:
                    registry._aliases[alias] = name
            registry._invalidate_schema_cache()
        return fn

    return decorator


def register_tool_entry(
    registry: UnifiedToolRegistry,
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
    """Imperative method to register a tool handler function or MCP bridge."""
    import monika.application.analysis.tools.unified_registry as _ur

    if is_async is None:
        is_async = inspect.iscoroutinefunction(handler)
    if not description and input_model:
        description = (input_model.__doc__ or "").strip()
    if not description and hasattr(handler, "__doc__") and handler.__doc__:
        description = handler.__doc__.strip()
    if not description or input_model is None:
        description, enriched_schema = _enrich_description_and_schema(name, description, parameters_schema, handler)
        if input_model is None and enriched_schema:
            parameters_schema = enriched_schema

    with registry._lock:
        existing = registry._tools.get(name)
        eff_examples = (
            input_examples
            if input_examples is not None
            else (existing.input_examples if existing is not None else None)
        )
        eff_defer = (
            bool(defer_loading)
            if defer_loading is not None
            else (existing.defer_loading if existing is not None else False)
        )
        eff_aliases = aliases if aliases is not None else (list(existing.aliases) if existing is not None else None)
        entry = _ur.ToolEntry(
            name=name,
            category=category,
            description=description,
            handler=handler,
            input_model=input_model,
            parameters_schema=parameters_schema,
            check_fn=check_fn,
            is_async=is_async,
            aliases=eff_aliases,
            timeout_seconds=timeout_seconds,
            parallel_safe=parallel_safe,
            capability=capability,
            input_examples=eff_examples,
            defer_loading=eff_defer,
        )
        registry._tools[name] = entry
        if eff_aliases:
            for alias in eff_aliases:
                registry._aliases[alias] = name
        registry._invalidate_schema_cache()
    return entry


def make_fail_closed_or_executor_handler(tool_name: str, reason: str) -> Callable[..., Any]:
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

    setattr(_unbound_or_delegated_handler, "_is_unbound_schema_handler", tool_name != "delegate_specialist_analysis")
    return _unbound_or_delegated_handler


def get_unbound_schema_tools_impl(registry: UnifiedToolRegistry) -> List[str]:
    """Return registered tool names backed only by fail-closed unbound schema handlers."""
    registry._ensure_builtins_loaded()
    unbound: Set[str] = set()
    with registry._lock:
        entries = list(registry._tools.values())
    for entry in entries:
        if getattr(entry.handler, "_is_unbound_schema_handler", False):
            unbound.add(entry.name)
    if registry._load_builtins_on_demand:
        from monika.application.analysis.tools.registry import default_tool_registry

        for def_name in default_tool_registry.list_tools(include_unified=False):
            if def_name in unbound:
                continue
            resolved = registry.get_tool(def_name)
            if resolved is None or getattr(resolved.handler, "_is_unbound_schema_handler", False):
                unbound.add(def_name)
    return sorted(unbound)


def _build_entry_from_default_tool_obj(
    registry: UnifiedToolRegistry,
    canonical: str,
    def_tool: Any,
    *,
    extra_aliases: Optional[List[str]] = None,
    input_examples: Optional[List[Dict[str, Any]]] = None,
    defer_loading: Optional[bool] = None,
) -> ToolEntry:
    """Convert a default_tool_registry handler/ToolDefinition object into a bound ToolEntry."""
    import monika.application.analysis.tools.unified_registry as _ur

    desc = getattr(def_tool, "description", "") or (getattr(def_tool, "__doc__", "") or "").strip()
    raw_handler = getattr(def_tool, "handler", def_tool)
    if inspect.isclass(raw_handler):
        try:
            raw_handler = raw_handler()
        except Exception as exc:
            logger.debug("Handler class zero-arg instantiation skipped: %s", exc)
    exec_attr = getattr(raw_handler, "execute", None)
    is_async_handler = True
    if callable(exec_attr):
        handler: Callable[..., Any] = exec_attr
        is_async_handler = inspect.iscoroutinefunction(handler)
    elif callable(raw_handler):
        handler = raw_handler
        is_async_handler = inspect.iscoroutinefunction(handler)
    else:
        handler = registry._make_fail_closed_or_executor_handler(
            canonical,
            reason="missing callable handler on default_tool_registry entry",
        )
    params_schema = getattr(def_tool, "parameters", {}) or {}
    desc, params_schema = _enrich_description_and_schema(canonical, desc, params_schema, raw_handler)
    cat = getattr(def_tool, "category", None) or getattr(def_tool, "toolset", "TRADING")
    merged_aliases: List[str] = [
        str(a) for a in dict.fromkeys([*(getattr(def_tool, "aliases", []) or []), *(extra_aliases or [])])
    ]
    eff_examples = input_examples if input_examples is not None else getattr(def_tool, "input_examples", None)
    eff_defer = bool(defer_loading) if defer_loading is not None else bool(getattr(def_tool, "defer_loading", False))
    return _ur.ToolEntry(
        name=canonical,
        category=str(cat).upper(),
        description=desc,
        handler=handler,
        parameters_schema=params_schema,
        is_async=is_async_handler,
        aliases=merged_aliases,
        parallel_safe=getattr(def_tool, "parallel_safe", None),
        capability=getattr(def_tool, "capability", None),
        input_examples=eff_examples,
        defer_loading=eff_defer,
    )


def sync_default_tool_to_unified(
    default_reg: Any,
    tool_name: str,
    *,
    aliases: Optional[List[str]] = None,
    input_examples: Optional[List[Dict[str, Any]]] = None,
    defer_loading: Optional[bool] = None,
) -> None:
    """Propagate newly registered @register_tool/ToolDefinition entries into UnifiedToolRegistry SSoT."""
    import monika.application.analysis.tools.unified_registry as _ur

    unified = _ur.unified_tool_registry
    canonical = default_reg.resolve_name(tool_name) or tool_name
    with unified._lock:
        existing = unified._tools.get(canonical)
        if existing is not None and not getattr(existing.handler, "_is_unbound_schema_handler", False):
            if aliases:
                for alias in aliases:
                    if alias and alias != existing.name:
                        unified._aliases.setdefault(alias, existing.name)
                        if alias not in existing.aliases:
                            existing.aliases.append(alias)
            if not existing.input_examples and input_examples:
                existing.input_examples = _ur._normalize_input_examples(input_examples)
            if defer_loading is True:
                existing.defer_loading = True
            unified._invalidate_schema_cache()
            return

    def_tool = (
        default_reg._tools.get(canonical)
        or default_reg._handlers.get(canonical)
        or default_reg._handler_classes.get(canonical)
    )
    if def_tool is None:
        return
    cat_raw = str(getattr(def_tool, "category", None) or "").strip().upper()
    toolset_raw = str(getattr(def_tool, "toolset", "") or "").strip().lower()
    if cat_raw == "TEST" or (hasattr(def_tool, "toolset") and toolset_raw in ("default", "test") and not cat_raw):
        unified._invalidate_schema_cache()
        return
    entry = _build_entry_from_default_tool_obj(
        unified,
        canonical,
        def_tool,
        extra_aliases=aliases,
        input_examples=input_examples,
        defer_loading=defer_loading,
    )
    with unified._lock:
        unified._tools[canonical] = entry
        for alias in entry.aliases:
            unified._aliases[alias] = canonical
        unified._invalidate_schema_cache()


def get_registry_tool(registry: UnifiedToolRegistry, name: str) -> Optional[ToolEntry]:
    """Retrieve registered tool entry by canonical name or alias."""
    import monika.application.analysis.tools.unified_registry as _ur

    canonical_req = registry.resolve_name(name)
    with registry._lock:
        if name in registry._tools:
            return registry._tools[name]
        if canonical_req in registry._tools:
            return registry._tools[canonical_req]
    if registry._load_builtins_on_demand and not registry._builtins_loaded:
        registry._ensure_builtins_loaded()
        canonical_req = registry.resolve_name(name)
        with registry._lock:
            if canonical_req in registry._tools:
                return registry._tools[canonical_req]

    try:
        from monika.application.analysis.tools.registry import default_tool_registry

        canonical = default_tool_registry.resolve_name(canonical_req or name)
        def_tool = (
            default_tool_registry._tools.get(canonical)
            or default_tool_registry._handlers.get(canonical)
            or default_tool_registry._handler_classes.get(canonical)
        )
        if def_tool is not None:
            entry = _build_entry_from_default_tool_obj(registry, canonical, def_tool)
            with registry._lock:
                registry._tools[canonical] = entry
                if canonical != name:
                    registry._aliases.setdefault(name, canonical)
                registry._invalidate_schema_cache()
            return entry
    except Exception as exc:
        logger.warning(
            f"[UnifiedToolRegistry] Failed bridging '{name}' from default_tool_registry: {exc}",
            exc_info=True,
        )

    td_mod = sys.modules.get("monika.application.analysis.tools.tools_definitions")
    if td_mod is None or hasattr(td_mod, "ALL_TOOLS"):
        try:
            from monika.application.analysis.tools.tools_definitions import ALL_TOOLS

            target_names = {n for n in (name, canonical_req) if n}
            for schema in ALL_TOOLS:
                if isinstance(schema, dict) and schema.get("name") in target_names:
                    sname = str(schema["name"])
                    fallback_cat = "MULTI_AGENT" if sname == "delegate_specialist_analysis" else "TRADING"
                    entry = _ur.ToolEntry(
                        name=sname,
                        category=fallback_cat,
                        description=str(schema.get("description") or ""),
                        handler=registry._make_fail_closed_or_executor_handler(
                            sname,
                            reason="schema-only ALL_TOOLS entry with no registered handler",
                        ),
                        parameters_schema=schema.get("input_schema") or {"type": "object", "properties": {}},
                        is_async=True,
                    )
                    if not getattr(entry.handler, "_is_unbound_schema_handler", False):
                        with registry._lock:
                            registry._tools[sname] = entry
                            if sname != name:
                                registry._aliases.setdefault(name, sname)
                            registry._invalidate_schema_cache()
                    return entry
        except Exception as exc:
            logger.warning(
                f"[UnifiedToolRegistry] Failed bridging '{name}' from default_tool_registry: {exc}",
                exc_info=True,
            )
    return None


def list_registry_tools(
    registry: UnifiedToolRegistry,
    category: Optional[str] = None,
    only_available: bool = True,
    include_deferred: bool = True,
) -> List[ToolEntry]:
    """List all registered tools, optionally filtered by category, availability, and deferral."""
    import monika.application.analysis.tools.unified_registry as _ur

    registry._ensure_builtins_loaded()
    seen_names: Set[str] = set()
    res: List[ToolEntry] = []
    with registry._lock:
        tool_entries = list(registry._tools.values())
    for t in tool_entries:
        if t.name in seen_names:
            continue
        seen_names.add(t.name)
        if not include_deferred and t.defer_loading:
            continue
        if category and t.category.upper() != category.upper():
            continue
        if only_available and not t.is_available():
            continue
        res.append(t)

    if not getattr(_ur._LIST_BRIDGE_TLS, "active", False):
        _ur._LIST_BRIDGE_TLS.active = True
        try:
            from monika.application.analysis.tools.registry import default_tool_registry

            if not default_tool_registry._tools and not default_tool_registry._handlers:
                default_tool_registry.auto_discover()

            for def_name in default_tool_registry.list_tools(include_unified=False):
                if def_name in seen_names or def_name in registry._aliases:
                    continue
                entry = registry.get_tool(def_name)
                if entry:
                    seen_names.add(def_name)
                    if not include_deferred and entry.defer_loading:
                        continue
                    if category and entry.category.upper() != category.upper():
                        continue
                    if only_available and not entry.is_available():
                        continue
                    res.append(entry)
        except Exception as e:
            logger.debug(f"[UnifiedToolRegistry] Error bridging default tools: {e}")
        finally:
            _ur._LIST_BRIDGE_TLS.active = False

    return sorted(res, key=lambda t: t.name)


def list_toolset_names_impl(registry: UnifiedToolRegistry, toolset: str) -> List[str]:
    """Return canonical list of tool names belonging to the given toolset."""
    import monika.application.analysis.tools.unified_registry as _ur

    key = toolset.upper()
    allowed = _ur.TOOLSETS.get(key)
    if allowed is None:
        raise ValueError(f"Unknown toolset: '{toolset}'. Available: {list(_ur.TOOLSETS.keys())}")
    return [t.name for t in registry.list_tools(only_available=False) if t.name in allowed]


def get_toolset_impl(registry: UnifiedToolRegistry, toolset: str, format: str = "openai") -> List[Dict[str, Any]]:
    """Return serialized tool schemas for specified toolset in specified provider format."""
    import monika.application.analysis.tools.unified_registry as _ur

    key = toolset.upper()
    allowed = _ur.TOOLSETS.get(key)
    if allowed is None:
        raise ValueError(f"Unknown toolset: '{toolset}'. Available: {list(_ur.TOOLSETS.keys())}")
    fmt = format.lower()
    norm_fmt = fmt if fmt in ("anthropic", "gemini") else "openai"
    return registry._get_cached_schemas(norm_fmt, allowed_names=allowed, toolset_key=key)


async def execute_registry_tool(
    registry: UnifiedToolRegistry,
    name: str,
    arguments: Dict[str, Any],
    context: Any = None,
    session: Any = None,
    executor: Any = None,
    **extra_kwargs: Any,
) -> Any:
    """Execute tool natively, passing validated arguments and context as appropriate."""
    entry = registry.get_tool(name)
    if not entry:
        raise KeyError(f"Tool '{name}' is not registered in UnifiedToolRegistry.")

    registry._run_security_interceptors(name, arguments or {})

    args_payload: Any = arguments or {}
    if entry.input_model is not None:
        try:
            args_payload = entry.input_model.model_validate(arguments or {})
        except Exception as val_err:
            logger.warning(f"Validation failed for {name} with {arguments}: {val_err}")
            raise ToolArgumentValidationError(
                f"Invalid arguments for tool '{name}': {val_err}",
                tool_name=name,
                validation_error=val_err,
            ) from val_err

    sig = inspect.signature(entry.handler)
    has_var_keyword = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    call_kwargs: Dict[str, Any] = {}
    ctx_val = context if context is not None else executor
    if ("context" in sig.parameters or has_var_keyword) and ctx_val is not None:
        call_kwargs["context"] = ctx_val
    if "session" in sig.parameters or (has_var_keyword and session is not None):
        call_kwargs["session"] = session
    if ("executor" in sig.parameters or has_var_keyword) and executor is not None:
        call_kwargs["executor"] = executor
    for k, v in extra_kwargs.items():
        if k in sig.parameters or has_var_keyword:
            call_kwargs[k] = v

    coro_or_val: Any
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
        async with asyncio.timeout(entry.timeout_seconds):
            return await coro_or_val
    return coro_or_val


async def dispatch_registry_tool(
    registry: UnifiedToolRegistry, name: str, arguments: Dict[str, Any], context: Any = None, **kwargs: Any
) -> str:
    """Validate input via Pydantic model, execute handler, and truncate/spill output."""
    entry = registry.get_tool(name)
    if not entry:
        return f"Error: Tool '{name}' is not registered in UnifiedToolRegistry."

    try:
        raw_result = await registry.execute_tool(name, arguments, context=context, **kwargs)
        result_str = raw_result if isinstance(raw_result, str) else str(raw_result)
    except asyncio.TimeoutError:
        result_str = f"Error: Tool '{name}' timed out after {entry.timeout_seconds}s deadline."
    except Exception as exec_err:
        logger.error(f"Execution of tool '{name}' failed: {exec_err}", exc_info=True)
        result_str = f"Error executing tool '{name}': {exec_err}"

    processed_result, _ = truncate_and_spill_output(result_str, tool_name=name)
    return processed_result
