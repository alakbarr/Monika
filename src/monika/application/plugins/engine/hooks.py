# ==============================================================================
# File: plugins/engine/hooks.py
# ==============================================================================

"""
Unified Hook Dispatcher & Lifecycle Hooks for Monika Trading Engine.
Provides lifecycle hooks (pre/post tool call, pre/post llm call, pre risk gate, post cycle)
with safe execution, signature filtering, timeout isolation, and async/sync handler support.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
import inspect
import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    invoke_runtime_hook,
    resolve_container_singleton,
)

logger = logging.getLogger("TradingAgent.Plugins.Hooks")


class PluginHook:
    """Standard lifecycle hook identifiers (1-to-1 parity with SUPPORTED_HOOKS)."""

    PRE_TOOL_CALL = "pre_tool_call"
    POST_TOOL_CALL = "post_tool_call"
    POST_EDIT = "post_edit"
    PRE_LLM_CALL = "pre_llm_call"
    POST_LLM_CALL = "post_llm_call"
    ON_LLM_ERROR = "on_llm_error"
    PRE_RISK_GATE = "pre_risk_gate"
    ON_RISK_CHECK = "on_risk_check"
    POST_CYCLE = "post_cycle"
    PRE_ORDER = "pre_order"
    POST_ORDER = "post_order"
    ON_STARTUP = "on_startup"
    ON_SHUTDOWN = "on_shutdown"

    # Session & workflow lifecycle hooks
    ON_SESSION_START = "on_session_start"
    ON_SESSION_END = "on_session_end"
    PRE_STAGE1 = "pre_stage1"
    POST_STAGE1 = "post_stage1"
    PRE_STAGE2 = "pre_stage2"
    POST_STAGE2 = "post_stage2"
    ON_TOOL_EXECUTION = "on_tool_execution"

    # Autonomous agentic harness lifecycle hooks
    PRE_COMPACT = "pre_compact"
    POST_COMPACT = "post_compact"
    SUBAGENT_START = "subagent_start"
    SUBAGENT_STOP = "subagent_stop"
    STOP_AUDIT = "stop_audit"


class BasePlugin:
    """
    Abstract base class for modular plugins.
    Allows plugins to cleanly encapsulate lifecycle hooks, custom tools, and state.
    """

    name: str = ""
    version: str = "1.0.0"
    description: str = ""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}

    def setup(self, manager: "HookDispatcher") -> None:
        """Register hooks and tools with HookDispatcher."""
        pass

    def teardown(self, manager: "HookDispatcher") -> None:
        """Cleanup hooks and tools registered by this plugin."""
        pass


def _filter_kwargs_for_handler(handler: Callable, kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Inspect handler signature and pass matching keyword arguments with alias normalization."""
    try:
        sig = inspect.signature(handler)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())

        # Build alias-normalized dictionary from kwargs
        expanded = dict(kwargs)
        tool_args_val = kwargs.get("tool_args") or kwargs.get("args") or kwargs.get("arguments") or {}
        if "tool_args" not in expanded and tool_args_val is not None:
            expanded["tool_args"] = tool_args_val
        if "args" not in expanded and tool_args_val is not None:
            expanded["args"] = tool_args_val
        if "arguments" not in expanded and tool_args_val is not None:
            expanded["arguments"] = tool_args_val

        result_val = kwargs.get("tool_result", kwargs.get("result"))
        if "tool_result" not in expanded and result_val is not None:
            expanded["tool_result"] = result_val
        if "result" not in expanded and result_val is not None:
            expanded["result"] = result_val

        if has_varkw:
            return expanded

        param_names = set(sig.parameters.keys())
        return {k: v for k, v in expanded.items() if k in param_names}
    except Exception:
        return kwargs


class HookDispatcher(metaclass=ContainerSingletonMeta):
    """Manages dynamic extensions, custom tools, and lifecycle hooks with strict isolation."""

    _singleton_key = "singleton:plugin_manager"

    def __init__(self):
        self._hooks: Dict[str, List[Callable]] = defaultdict(list)
        self._hook_owners: Dict[str, List[Tuple[str, Callable]]] = defaultdict(list)
        self._registered_tools: List[str] = []

    @property
    def registered_tools(self) -> List[str]:
        """Return list of tool names registered through this dispatcher."""
        return list(self._registered_tools)

    def get_handlers(self, event: str) -> List[Callable]:
        """Return all registered callbacks for an event."""
        return list(self._hooks.get(event, []))

    def register_hook(self, event: str, handler: Callable, *, owner: Optional[str] = None) -> Callable[[], bool]:
        """
        Register a sync or async callback for a specific lifecycle event.
        Returns a disposer function that unregisters the hook when called.
        """
        if handler not in self._hooks[event]:
            self._hooks[event].append(handler)
            if owner:
                self._hook_owners[owner].append((event, handler))
            logger.debug(
                f"[HookDispatcher] Registered hook for '{event}': {getattr(handler, '__name__', str(handler))}"
            )

        def disposer() -> bool:
            return self.unregister_hook(event, handler)

        return disposer

    def unregister_owner(self, owner: str) -> int:
        """Unregister all lifecycle hooks owned by the specified owner identifier."""
        entries = self._hook_owners.pop(owner, [])
        removed = 0
        for event, handler in entries:
            if self.unregister_hook(event, handler):
                removed += 1
        return removed

    def unregister_hook(self, event: str, handler: Callable) -> bool:
        """Unregister a previously registered hook."""
        if event in self._hooks and handler in self._hooks[event]:
            self._hooks[event].remove(handler)
            return True
        return False

    async def emit(self, event: str, timeout_seconds: float = 5.0, **kwargs: Any) -> List[Any]:
        """
        Emit a lifecycle event to all registered hooks.
        Executes each handler safely with signature filtering and timeout isolation.
        """
        handlers = list(self._hooks.get(event, []))
        results = []
        for handler in handlers:
            handler_name = getattr(handler, "__name__", str(handler))
            call_kwargs = _filter_kwargs_for_handler(handler, kwargs)
            try:
                async with asyncio.timeout(timeout_seconds):
                    if inspect.iscoroutinefunction(handler):
                        res = await handler(**call_kwargs)
                    else:
                        res = handler(**call_kwargs)
                results.append(res)
            except TimeoutError:
                logger.error(
                    f"[HookDispatcher] Timeout ({timeout_seconds}s) executing hook '{handler_name}' on '{event}'."
                )
                if event == "pre_tool_call":
                    results.append(
                        {
                            "abort": True,
                            "reason": f"pre_tool_call hook '{handler_name}' timed out after {timeout_seconds}s",
                        }
                    )
            except Exception as e:
                logger.error(
                    f"[HookDispatcher] Error executing hook '{handler_name}' on event '{event}': {e}", exc_info=True
                )
                if event == "pre_tool_call":
                    results.append({"abort": True, "reason": f"pre_tool_call hook error: {e}"})
        return results

    async def emit_waterfall(
        self, event: str, payload: Any, timeout_seconds: float = 5.0, **kwargs: Any
    ) -> Tuple[bool, Any]:
        """
        Waterfall interceptor middleware for critical lifecycle events (e.g. PRE_ORDER, PRE_RISK_GATE).
        Handlers execute sequentially with cooperative timeout boundaries.
        """
        handlers = list(self._hooks.get(event, []))
        current = payload
        for handler in handlers:
            handler_name = getattr(handler, "__name__", str(handler))
            call_kwargs = _filter_kwargs_for_handler(handler, kwargs)
            try:
                async with asyncio.timeout(timeout_seconds):
                    if inspect.iscoroutinefunction(handler):
                        res = await handler(current, **call_kwargs)
                    else:
                        res = handler(current, **call_kwargs)

                if res is False:
                    logger.warning(f"[HookDispatcher] Waterfall event '{event}' vetoed by '{handler_name}'.")
                    return False, f"Vetoed by {handler_name}"
                if isinstance(res, tuple) and len(res) == 2 and res[0] is False:
                    logger.warning(f"[HookDispatcher] Waterfall event '{event}' vetoed by '{handler_name}': {res[1]}")
                    return False, res[1]
                if res is not None and not isinstance(res, bool):
                    current = res
            except TimeoutError:
                logger.error(
                    f"[HookDispatcher] Timeout ({timeout_seconds}s) in waterfall hook '{handler_name}' on '{event}'."
                )
                return False, f"Waterfall hook '{handler_name}' timed out after {timeout_seconds}s"
            except Exception as e:
                logger.error(
                    f"[HookDispatcher] Error executing waterfall handler '{handler_name}' on '{event}' (failing closed): {e}",
                    exc_info=True,
                )
                return False, f"Waterfall hook '{handler_name}' failed: {e}"
        return True, current

    async def apply_filter(self, event: str, payload: Any, **kwargs: Any) -> Any:
        """
        Execute filter pipeline for an event.
        Passes payload through registered handlers in sequence, allowing transformations.
        Errors in individual filters are caught and logged, preserving the current payload.
        """
        handlers = list(self._hooks.get(event, []))
        current = payload
        for handler in handlers:
            try:
                if inspect.iscoroutinefunction(handler):
                    res = await handler(current, **kwargs)
                else:
                    res = handler(current, **kwargs)
                if res is not None:
                    current = res
            except Exception as e:
                handler_name = getattr(handler, "__name__", str(handler))
                logger.error(
                    f"[HookDispatcher] Error executing filter '{handler_name}' on '{event}': {e}", exc_info=True
                )
        return current

    def register_tool(
        self,
        name: str,
        category: str,
        input_model: Any,
        handler: Callable,
        check_fn: Optional[Callable[[], bool]] = None,
        description: Optional[str] = None,
    ) -> Callable[[], bool]:
        """
        Dynamically register a custom tool into UnifiedToolRegistry.
        Returns a disposer function that unregisters the tool when called.
        """
        try:
            ToolEntry, unified_tool_registry = invoke_runtime_hook("plugin_get_unified_registry_bindings")

            desc = description or (getattr(input_model, "__doc__", None) or getattr(handler, "__doc__", "")).strip()
            is_async = inspect.iscoroutinefunction(handler)
            entry = ToolEntry(
                name=name,
                category=category,
                description=desc,
                input_model=input_model,
                handler=handler,
                check_fn=check_fn,
                is_async=is_async,
            )
            unified_tool_registry._tools[name] = entry
            if name not in self._registered_tools:
                self._registered_tools.append(name)
            logger.info(f"[HookDispatcher] Registered custom tool '{name}' ({category})")
            return lambda: self.unregister_tool(name)
        except Exception as e:
            logger.error(f"[HookDispatcher] Failed to register custom tool '{name}': {e}", exc_info=True)
            raise

    def unregister_tool(self, name: str) -> bool:
        """Unregister a previously registered custom tool."""
        try:
            _, unified_tool_registry = invoke_runtime_hook("plugin_get_unified_registry_bindings")

            if name in unified_tool_registry._tools:
                del unified_tool_registry._tools[name]
                if name in self._registered_tools:
                    self._registered_tools.remove(name)
                logger.info(f"[HookDispatcher] Unregistered tool '{name}'")
                return True
        except Exception as e:
            logger.error(f"[HookDispatcher] Error unregistering tool '{name}': {e}")
        return False

    def list_registered_tools(self) -> List[str]:
        """Return list of tool names registered through this dispatcher."""
        return list(self._registered_tools)

    async def execute_tool(self, tool_name: str, **kwargs: Any) -> Any:
        """Execute a registered custom or unified tool."""
        try:
            _, unified_tool_registry = invoke_runtime_hook("plugin_get_unified_registry_bindings")

            entry = unified_tool_registry._tools.get(tool_name)
            if entry:
                if entry.is_async:
                    return await entry.handler(**kwargs)
                return entry.handler(**kwargs)
        except Exception as exc:
            logger.debug("Plugin async hook handler error skipped: %s", exc)

        try:
            _, _, ToolRegistry = invoke_runtime_hook("plugin_get_tool_registry_bindings")

            tool = ToolRegistry.get_instance()._tools.get(tool_name)
            if tool:
                res = tool.handler(**kwargs)
                if inspect.isawaitable(res):
                    return await res
                return res
            handler = ToolRegistry.get_instance().get(tool_name)
            if handler is not None:
                if hasattr(handler, "execute"):
                    res = handler.execute(kwargs, **kwargs)
                elif callable(handler):
                    res = handler(**kwargs)
                else:
                    raise TypeError(f"Handler for '{tool_name}' is not callable")
                if inspect.isawaitable(res):
                    return await res
                return res
        except Exception as exc:
            logger.debug("Plugin sync/awaitable hook handler error skipped: %s", exc)

        raise KeyError(f"Tool '{tool_name}' not found in registry.")

    def clear(self) -> None:
        """Clear all registered hooks and custom tools."""
        self._hooks.clear()
        for tool_name in list(self._registered_tools):
            self.unregister_tool(tool_name)
        self._registered_tools.clear()

    @classmethod
    def get_instance(cls) -> "HookDispatcher":
        return resolve_container_singleton("singleton:plugin_manager", cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton("singleton:plugin_manager")


# Backward compatibility aliases
PluginManager = HookDispatcher


def get_hook_dispatcher() -> HookDispatcher:
    """Returns the singleton instance of HookDispatcher."""
    return HookDispatcher.get_instance()


def get_plugin_manager() -> HookDispatcher:
    """Backward compatibility alias for get_hook_dispatcher()."""
    return get_hook_dispatcher()
