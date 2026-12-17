# ==============================================================================
# File: harness/engine.py
# ==============================================================================

"""
Plugin Engine for Monika Trading Harness.
Provides entry-point & directory discovery, dependency resolution (Kahn's topological sort),
lifecycle orchestration, and clean teardown via disposer stacks.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import logging
import os
import sys
from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Tuple, Type

import yaml

from monika.application.plugins.engine.context import PluginContext
from monika.application.plugins.engine.contract import (
    PluginCategory,
    PluginMetadata,
    PluginOrigin,
    PluginState,
    TradingPlugin,
)
from monika.application.plugins.engine.hooks import (
    HookDispatcher,
    PluginHook,
    PluginManager,
    get_hook_dispatcher,
    get_plugin_manager,
)
from monika.core.container import (
    ContainerSingletonMeta,
    ServiceContainer,
    clear_container_singleton,
    get_container,
    get_container_singleton,
    invoke_runtime_hook,
    set_container_singleton,
)

if TYPE_CHECKING:
    from monika.application.agent.task_registry import TaskRegistry
from monika.core.primitives.event_bus import (
    BarClosedEvent,
    CircuitBreakerEvent,
    EventBus,
    OrderStateChangedEvent,
    RiskBreachEvent,
    TickPriceEvent,
    get_event_bus,
)
from monika.core.container import ServiceContainer, get_container
from monika.core.primitives.async_tasks import drain_tracked_tasks, spawn_tracked_task

logger = logging.getLogger("TradingAgent.Harness.Engine")


class FunctionalPluginAdapter(TradingPlugin):
    """
    Wraps a functional plugin exposing `register(ctx)` script entry point
    into Monika's TradingPlugin lifecycle contract.
    """

    def __init__(
        self,
        metadata: Optional[PluginMetadata] = None,
        register_fn: Optional[Callable[[Any], Any]] = None,
        config: Optional[dict] = None,
        *,
        plugin_id: Optional[str] = None,
        name: Optional[str] = None,
        version: str = "1.0.0",
        category: PluginCategory = PluginCategory.MIDDLEWARE,
        author: Optional[str] = None,
        description: str = "",
    ):
        if metadata is None:
            pid = plugin_id or "functional_plugin"
            metadata = PluginMetadata(
                id=pid,
                name=name or pid,
                version=version,
                category=category,
                author=author,
                description=description,
                origin=PluginOrigin.LOCAL_DIRECTORY,
            )
        super().__init__(config=config)
        self.metadata = metadata
        self.register_fn = register_fn
        self.is_functional = True
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def on_context_ready(self, ctx: Any) -> None:
        self.context = ctx
        if callable(self.register_fn):
            res = self.register_fn(ctx)
            if inspect.iscoroutine(res):
                try:
                    loop = asyncio.get_running_loop()
                    spawn_tracked_task(
                        res,
                        task_set=self._background_tasks,
                        name=f"functional_plugin.{self.metadata.id}.on_context_ready",
                        logger=logger,
                        loop=loop,
                    )
                except RuntimeError:
                    res.close()
                    logger.debug("No running event loop for %s.on_context_ready; closed coroutine.", self.metadata.id)
            elif inspect.isawaitable(res):
                try:
                    loop = asyncio.get_running_loop()

                    async def _wrap(aw: Any) -> None:
                        await aw

                    spawn_tracked_task(
                        _wrap(res),
                        task_set=self._background_tasks,
                        name=f"functional_plugin.{self.metadata.id}.awaitable_context_ready",
                        logger=logger,
                        loop=loop,
                    )
                except RuntimeError:
                    logger.debug("No running event loop for %s.on_context_ready awaitable.", self.metadata.id)

    async def on_register(self, container: Any, event_bus: Any) -> None:
        if not self.context and callable(self.register_fn):
            res = self.register_fn(container)
            if inspect.isawaitable(res):
                await res

    async def on_stop(self) -> None:
        await drain_tracked_tasks(self._background_tasks)


# Standard lifecycle timeouts (in seconds)
LIFECYCLE_TIMEOUT_REGISTER = 10.0
LIFECYCLE_TIMEOUT_PREFLIGHT = 15.0
LIFECYCLE_TIMEOUT_RECOVERY = 15.0
LIFECYCLE_TIMEOUT_START = 15.0
LIFECYCLE_TIMEOUT_STOP = 10.0
LIFECYCLE_TIMEOUT_CONFIG_RELOAD = 5.0


class PluginDependencyError(Exception):
    """Base error for plugin dependency failures."""

    pass


class MissingDependencyError(PluginDependencyError):
    """Raised when a required plugin dependency is missing."""

    pass


class CircularDependencyError(PluginDependencyError):
    """Raised when circular dependencies exist between plugins."""

    pass


def topological_sort_plugins(plugins: List[TradingPlugin]) -> List[TradingPlugin]:
    """
    Sort a list of TradingPlugin instances topologically based on their dependencies.
    Dependencies must load before the plugins that depend on them.
    """
    name_map: Dict[str, TradingPlugin] = {p.metadata.id: p for p in plugins}

    adj: Dict[str, List[str]] = defaultdict(list)
    in_degree: Dict[str, int] = {p.metadata.id: 0 for p in plugins}

    for p in plugins:
        for dep in p.metadata.dependencies:
            if dep not in name_map:
                raise MissingDependencyError(f"Plugin '{p.metadata.id}' requires missing dependency '{dep}'")
            adj[dep].append(p.metadata.id)
            in_degree[p.metadata.id] += 1

    queue = deque([name for name, deg in in_degree.items() if deg == 0])
    sorted_ids: List[str] = []

    while queue:
        curr = queue.popleft()
        sorted_ids.append(curr)

        for neighbor in adj[curr]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)

    if len(sorted_ids) != len(plugins):
        cyclic = [name for name, deg in in_degree.items() if deg > 0]
        raise CircularDependencyError(f"Circular dependency detected involving plugins: {', '.join(cyclic)}")

    return [name_map[pid] for pid in sorted_ids]


def get_plugin_engine() -> Optional["PluginEngine"]:
    """Retrieve active global PluginEngine instance."""
    return PluginEngine.get_instance()


class PluginEngine(metaclass=ContainerSingletonMeta):
    """
    Central orchestrator for discovering, loading, and managing plugin lifecycles.
    """

    _singleton_key = "singleton:plugin_engine"

    def __init__(
        self,
        container: Optional[ServiceContainer] = None,
        event_bus: Optional[EventBus] = None,
        task_registry: Optional[TaskRegistry] = None,
    ):
        self.container = container or get_container()
        self.event_bus = event_bus or get_event_bus()
        self.task_registry = task_registry
        self.plugins: Dict[str, TradingPlugin] = {}
        self.contexts: Dict[str, PluginContext] = {}
        if self.container and hasattr(self.container, "resolve_singleton"):
            self.hook_manager: PluginManager = self.container.resolve_singleton(
                "singleton:plugin_manager", HookDispatcher
            )
        else:
            self.hook_manager = get_plugin_manager()
        self.prompt_registry = invoke_runtime_hook("plugin_get_prompt_section_registry")()
        self.ordered_plugins: List[TradingPlugin] = []
        self._disposers: Dict[str, List[Callable[[], Any]]] = defaultdict(list)
        self._system_commands: Dict[str, Tuple[Callable, str, str]] = {}
        self._cli_commands: Dict[str, Dict[str, Any]] = {}
        self._is_started = False
        self._background_tasks: set[asyncio.Task[Any]] = set()
        if self.container and hasattr(self.container, "register"):
            self.container.register("plugin_engine", self)
            self.container.register("singleton:plugin_engine", self)
            self.container.register("plugin_manager", self.hook_manager)
            self.container.register("singleton:plugin_manager", self.hook_manager)
        if self.container is not get_container():
            set_container_singleton("singleton:plugin_engine", self)

    @property
    def registry(self) -> Dict[str, TradingPlugin]:
        """Alias for self.plugins for backward compatibility."""
        return self.plugins

    @property
    def manager(self) -> PluginManager:
        """Alias for self.hook_manager for unified access."""
        return self.hook_manager

    @classmethod
    def get_instance(cls) -> Optional["PluginEngine"]:
        """Retrieve singleton PluginEngine from ServiceContainer."""
        return get_container_singleton("singleton:plugin_engine")

    @classmethod
    def reset(cls) -> None:
        """Reset singleton PluginEngine instance in ServiceContainer."""
        clear_container_singleton("singleton:plugin_engine")

    def get_context(self, plugin_id: str) -> Optional[PluginContext]:
        """Retrieve PluginContext for a plugin."""
        return self.contexts.get(plugin_id)

    # --- Unified Hook Emitter and Registration ---

    def register_hook(
        self, hook_name: str, callback: Callable, priority: int = 0, plugin_id: str = ""
    ) -> Callable[[], Any]:
        """Register a lifecycle hook with the unified PluginManager."""
        return self.hook_manager.register_hook(hook_name, callback)

    def unregister_hook(self, hook_name: str, callback: Callable) -> bool:
        """Unregister a lifecycle hook."""
        return self.hook_manager.unregister_hook(hook_name, callback)

    async def emit_hook(self, hook_name: str, timeout_seconds: float = 5.0, **kwargs: Any) -> List[Any]:
        """Emit a lifecycle event across all registered plugin hooks with timeout boundary."""
        return await self.hook_manager.emit(hook_name, timeout_seconds=timeout_seconds, **kwargs)

    async def emit_waterfall(
        self, hook_name: str, payload: Any, timeout_seconds: float = 5.0, **kwargs: Any
    ) -> Tuple[bool, Any]:
        """Execute sequential waterfall interceptor hooks (e.g. pre_order, pre_risk_gate)."""
        return await self.hook_manager.emit_waterfall(hook_name, payload, timeout_seconds=timeout_seconds, **kwargs)

    # --- Tool Registration & Override Protection ---

    def register_tool_from_plugin(
        self,
        plugin_id: str,
        name: str,
        handler: Callable,
        schema: Optional[Dict[str, Any]] = None,
        override: bool = False,
        description: str = "",
        toolset: str = "custom_plugins",
    ) -> bool:
        """Register tool into ToolRegistry with core override protection."""
        try:
            CORE_PROTECTED_TOOLS, ToolDefinition, ToolRegistry = invoke_runtime_hook(
                "plugin_get_tool_registry_bindings"
            )

            reg = ToolRegistry.get_instance()

            # Check core protected tools
            if name in CORE_PROTECTED_TOOLS:
                plugin = self.plugins.get(plugin_id)
                has_override_grant = False
                if plugin:
                    caps = getattr(plugin.metadata, "capabilities", [])
                    if "tools.override" in caps or getattr(plugin, "config", {}).get("allow_tool_override", False):
                        has_override_grant = True

                if not override or not has_override_grant:
                    logger.warning(
                        f"[PluginEngine] Plugin '{plugin_id}' attempted to override core tool '{name}' "
                        f"without operator consent (allow_tool_override: true). Rejected."
                    )
                    raise PermissionError(
                        f"Plugin '{plugin_id}' attempted to override protected core tool '{name}' "
                        f"without operator consent."
                    )

            params = {}
            if schema and isinstance(schema, dict):
                params = schema.get("parameters", schema)

            tool_def = ToolDefinition(
                name=name,
                description=description or f"Plugin tool '{name}' registered by {plugin_id}",
                parameters=params,
                handler=handler,
                toolset=toolset,
            )
            reg.register_definition(tool_def, allow_override=override)
            reg.register_handler(name, handler)
            if name not in self.manager._registered_tools:
                self.manager._registered_tools.append(name)
            logger.info(f"[PluginEngine] Registered tool '{name}' from plugin '{plugin_id}'")
            return True
        except PermissionError:
            raise
        except Exception as e:
            logger.error(f"[PluginEngine] Failed registering tool '{name}' from '{plugin_id}': {e}", exc_info=True)
            return False

    def unregister_tool_from_plugin(self, name: str) -> None:
        """Unregister a plugin-provided tool from ToolRegistry."""
        try:
            _, _, ToolRegistry = invoke_runtime_hook("plugin_get_tool_registry_bindings")

            ToolRegistry.get_instance().unregister(name)
            logger.debug(f"[PluginEngine] Unregistered tool '{name}'")
        except Exception as e:
            logger.debug(f"[PluginEngine] Error unregistering tool '{name}': {e}")

    # --- System Prompt Section Registration ---

    def register_prompt_section(
        self,
        plugin_id: str,
        section_id: str,
        content: Any,
        position: str = "after_memory",
        max_chars: int = 2048,
    ) -> bool:
        """Register a modular system prompt section."""
        return self.prompt_registry.register(
            section_id=section_id,
            content=content,
            position=position,
            max_chars=max_chars,
            plugin_id=plugin_id,
        )

    def unregister_prompt_section(self, section_id: str) -> bool:
        """Unregister a prompt section."""
        return self.prompt_registry.unregister(section_id)

    # --- Slash & CLI Commands ---

    def register_command(self, name: str, handler: Callable, description: str = "", plugin_id: str = "") -> bool:
        """Register in-session slash command."""
        self._system_commands[name] = (handler, description, plugin_id)
        logger.debug(f"[PluginEngine] Registered slash command '/{name}' from '{plugin_id}'")
        return True

    def unregister_command(self, name: str) -> bool:
        """Unregister slash command."""
        return self._system_commands.pop(name, None) is not None

    def register_cli_command(
        self,
        name: str,
        help: str,
        setup_fn: Callable,
        handler_fn: Optional[Callable] = None,
        description: str = "",
        plugin_id: str = "",
    ) -> bool:
        """Register CLI subcommand."""
        self._cli_commands[name] = {
            "name": name,
            "help": help,
            "setup_fn": setup_fn,
            "handler_fn": handler_fn,
            "description": description,
            "plugin_id": plugin_id,
        }
        return True

    def emit_plugin_event(self, plugin_id: str, event: str, payload: dict) -> int:
        """Publish plugin-scoped event into EventBus or logs."""
        logger.debug(f"[PluginEvent] {plugin_id}:{event} -> {payload}")
        return 1

    def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> bool:
        """Dynamically toggle plugin state and update status in-memory."""
        if plugin_id in self.plugins:
            p = self.plugins[plugin_id]
            p.is_enabled = enabled
            if not enabled:
                p.status = "DISABLED"
            else:
                p.status = "RUNNING" if self._is_started else "READY"
            logger.info(f"[PluginEngine] Set plugin '{plugin_id}' enabled={enabled} (status={p.status})")
            return True
        return False

    def register_plugin_instance(self, plugin: TradingPlugin) -> None:
        """Register a pre-instantiated plugin (e.g. builtins) and bind PluginContext."""
        pid = plugin.metadata.id
        from monika.application.plugins.engine.installer import is_package_revoked

        pkg_name = getattr(plugin.metadata, "package", "") or pid
        for identifier in (pid, pkg_name):
            revoked, reason = is_package_revoked(str(identifier))
            if revoked:
                logger.critical(
                    f"[PluginEngine] CRITICAL SECURITY: Blocked revoked/blacklisted plugin '{pid}' ({reason})"
                )
                return

        self.plugins[pid] = plugin

        # Bind or create PluginContext
        def _invoke_context_ready(p: TradingPlugin, context_obj: PluginContext):
            try:
                res = p.on_context_ready(context_obj)
                if inspect.isawaitable(res):
                    try:
                        loop = asyncio.get_running_loop()
                        spawn_tracked_task(
                            res,
                            task_set=self._background_tasks,
                            name=f"plugin.{p.metadata.id}.on_context_ready",
                            logger=logger,
                            loop=loop,
                        )
                    except RuntimeError:
                        asyncio.run(res)
            except Exception as ex:
                logger.error(f"[PluginEngine] Error in on_context_ready for {p.metadata.id}: {ex}", exc_info=True)

        if pid not in self.contexts:
            ctx = PluginContext(plugin_id=pid, engine=self, manifest=plugin.metadata, config=plugin.config)
            self.contexts[pid] = ctx
            _invoke_context_ready(plugin, ctx)
        elif not getattr(plugin, "context", None):
            _invoke_context_ready(plugin, self.contexts[pid])

        # Auto-wire declared hooks and tools from manifest if present
        manifest_data = getattr(plugin, "manifest", None) or {}
        if isinstance(manifest_data, dict):
            hooks = manifest_data.get("hooks", {})
            if isinstance(hooks, dict):
                for hook_name, method_name in hooks.items():
                    handler = getattr(plugin, method_name, None)
                    if callable(handler):
                        self.register_hook(hook_name, handler, plugin_id=pid)
            elif isinstance(hooks, list):
                for hook_name in hooks:
                    handler = getattr(plugin, hook_name, None) or getattr(plugin, f"on_{hook_name}", None)
                    if callable(handler):
                        self.register_hook(hook_name, handler, plugin_id=pid)

            tools = manifest_data.get("tools", {})
            if isinstance(tools, dict):
                for tool_name, method_or_desc in tools.items():
                    if isinstance(method_or_desc, str) and hasattr(plugin, method_or_desc):
                        handler = getattr(plugin, method_or_desc)
                    elif callable(method_or_desc):
                        handler = method_or_desc
                    else:
                        handler = getattr(plugin, tool_name, None)
                    if callable(handler):
                        self.register_tool_from_plugin(pid, tool_name, handler)

        logger.debug(f"[PluginEngine] Registered plugin instance: {pid} v{plugin.metadata.version}")
        self._dispatch_domain_registration(plugin)

    register_plugin = register_plugin_instance

    def _dispatch_domain_registration(self, plugin: TradingPlugin) -> None:
        """Bridge loaded plugins to their specialized domain registries."""
        from monika.application.plugins.engine.discovery import _dispatch_domain_registration as _fn

        _fn(self, plugin)

    def active_pipeline(self) -> Optional[TradingPlugin]:
        """Retrieve active analysis pipeline plugin."""
        for p in self.plugins.values():
            if getattr(p.metadata, "category", None) == PluginCategory.ANALYSIS_PIPELINE and getattr(
                p, "is_enabled", True
            ):
                return p
        return None

    def discover_entrypoints(self) -> List[TradingPlugin]:
        """Discover plugins installed via pip using `entry_points(group='monika.plugins')`."""
        from monika.application.plugins.engine.discovery import discover_entrypoints as _fn

        return _fn(self)

    def discover_directory_plugins(self, directory: str) -> List[TradingPlugin]:
        """Scan a local directory for `plugin.yaml` manifests and instantiate plugins."""
        from monika.application.plugins.engine.discovery import discover_directory_plugins as _fn

        return _fn(self, directory)

    discover_directory = discover_directory_plugins

    def check_required_packages(self, plugin: TradingPlugin) -> bool:
        """Verify that third-party packages required by this plugin are installed."""
        from monika.application.plugins.engine.discovery import check_required_packages as _fn

        return _fn(self, plugin)

    def apply_settings_overrides(self, settings: dict) -> None:
        """Apply configuration, toggles, and slot assignments from `settings.yaml:plugins`."""
        from monika.application.plugins.engine.discovery import apply_settings_overrides as _fn

        _fn(self, settings)

    async def initialize(self, settings: dict) -> bool:
        """Full initialization sequence: discover, overrides, topological sort, on_register, on_preflight."""
        from monika.application.plugins.engine.engine_lifecycle import initialize as _fn

        return await _fn(self, settings)

    def _wire_reactive_events(self, plugin: TradingPlugin) -> None:
        """Subscribe plugin reactive methods to EventBus if overridden."""
        from monika.application.plugins.engine.engine_lifecycle import _wire_reactive_events as _fn

        _fn(self, plugin)

    async def start(self) -> None:
        """Execute on_recovery then on_start for all enabled plugins in topological order."""
        from monika.application.plugins.engine.engine_lifecycle import start as _fn

        await _fn(self)

    async def stop(self) -> None:
        """Stop all plugins in reverse topological order and execute all disposers."""
        from monika.application.plugins.engine.engine_lifecycle import stop as _fn

        await _fn(self)

    def on_config_reloaded(self, new_config: dict) -> None:
        """Synchronous callback for ConfigReloader, scheduling async propagation."""
        from monika.application.plugins.engine.engine_lifecycle import on_config_reloaded as _fn

        _fn(self, new_config)

    async def propagate_config_reload(self, new_config: dict) -> None:
        """Propagate configuration reload to active plugins."""
        from monika.application.plugins.engine.engine_lifecycle import propagate_config_reload as _fn

        await _fn(self, new_config)

    def get_plugin(self, plugin_id: str) -> Optional[TradingPlugin]:
        """Retrieve plugin by ID."""
        return self.plugins.get(plugin_id)

    def get_plugins_by_category(self, category: PluginCategory) -> List[TradingPlugin]:
        """List active plugins for a specific category."""
        return [p for p in self.ordered_plugins if p.metadata.category == category and p.is_enabled]
