# ==============================================================================
# File: application/plugins/engine/lifecycle.py
# ==============================================================================

"""
Plugin lifecycle orchestration (initialize, reactive EventBus wiring, start, stop,
and live configuration reload propagation) for PluginEngine.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import sys

from monika.application.agent.task_registry import TaskRegistry
from monika.application.plugins.engine.contract import PluginState, TradingPlugin
from monika.application.plugins.engine.hooks import PluginHook, get_plugin_manager
from monika.application.plugins.project_hooks_loader import emit_lifecycle_hook_safe, load_project_hooks
from monika.core.primitives.async_tasks import drain_tracked_tasks, spawn_tracked_task
from monika.core.primitives.event_bus import (
    BarClosedEvent,
    CircuitBreakerEvent,
    OrderStateChangedEvent,
    RiskBreachEvent,
    TickPriceEvent,
)

logger = logging.getLogger("TradingAgent.Harness.Engine")


def _get_timeout(name: str) -> float:
    from monika.application.plugins.engine import engine as _eng_mod

    return float(getattr(_eng_mod, name))


def topological_sort_plugins(plugins: list[TradingPlugin]) -> list[TradingPlugin]:
    from monika.application.plugins.engine import engine as _eng_mod

    return _eng_mod.topological_sort_plugins(plugins)


def _get_dep_error_cls() -> type[Exception]:
    from monika.application.plugins.engine import engine as _eng_mod

    return _eng_mod.PluginDependencyError


async def initialize(self, settings: dict) -> bool:
    """
    Full initialization sequence:
    1. Discover entrypoints & directories
    2. Merge config overrides
    3. Check dependencies & sort topologically
    4. Execute on_register & on_preflight
    """
    plugins_cfg = settings.get("plugins", settings) if "plugins" in settings else settings
    auto_dirs = plugins_cfg.get("directories", ["plugins", "custom_plugins"])

    # 1. Discover
    for ep_plugin in self.discover_entrypoints():
        self.register_plugin_instance(ep_plugin)

    for d in auto_dirs:
        abs_d = d if os.path.isabs(d) else os.path.join(os.getcwd(), d)
        for dir_plugin in self.discover_directory_plugins(abs_d):
            self.register_plugin_instance(dir_plugin)

    # 2. Overrides
    self.apply_settings_overrides(settings)
    try:
        load_project_hooks()
    except Exception as ph_err:
        logger.warning(f"[PluginEngine] Skipping invalid .monika/hooks.yaml: {ph_err}")

    # 3. Filter enabled & check package dependencies
    active_list = []
    for p in self.plugins.values():
        if not p.is_enabled:
            logger.info(f"[PluginEngine] Plugin disabled by configuration: {p.metadata.id}")
            continue
        if not self.check_required_packages(p):
            continue
        active_list.append(p)

    # 4. Topological sort
    try:
        self.ordered_plugins = topological_sort_plugins(active_list)
    except _get_dep_error_cls() as dep_err:
        logger.error(f"[PluginEngine] Dependency resolution error: {dep_err}")
        return False

    # 5. Execute on_register
    for plugin in self.ordered_plugins:
        try:
            plugin.state = PluginState.LOADING
            async with asyncio.timeout(_get_timeout("LIFECYCLE_TIMEOUT_REGISTER")):
                await plugin.on_register(self.container, self.event_bus)
            self._wire_reactive_events(plugin)
            logger.debug(f"[PluginEngine] on_register complete for {plugin.metadata.id}")
        except TimeoutError:
            logger.error(
                f"[PluginEngine] Timeout ({_get_timeout('LIFECYCLE_TIMEOUT_REGISTER')}s) in on_register for {plugin.metadata.id}"
            )
            plugin.status = "REGISTER_TIMEOUT"
            plugin.state = PluginState.FAILED
            if plugin.metadata.is_core:
                return False
            plugin.is_enabled = False
        except Exception as e:
            logger.error(f"[PluginEngine] Error in on_register for {plugin.metadata.id}: {e}", exc_info=True)
            plugin.status = "REGISTER_FAILED"
            plugin.state = PluginState.FAILED
            if plugin.metadata.is_core:
                return False
            plugin.is_enabled = False

    # 6. Execute on_preflight
    all_passed = True
    for plugin in self.ordered_plugins:
        if not plugin.is_enabled:
            continue
        try:
            async with asyncio.timeout(_get_timeout("LIFECYCLE_TIMEOUT_PREFLIGHT")):
                passed, warnings = await plugin.on_preflight(self.container)
            for w in warnings:
                logger.warning(f"[PluginEngine] Preflight warning from {plugin.metadata.id}: {w}")
            if not passed:
                logger.error(f"[PluginEngine] Preflight FAILED for {plugin.metadata.id}")
                plugin.status = "PREFLIGHT_FAILED"
                plugin.state = PluginState.PREFLIGHT_FAILED
                if plugin.metadata.is_core:
                    all_passed = False
                else:
                    plugin.is_enabled = False
            else:
                plugin.state = PluginState.PENDING
        except TimeoutError:
            logger.error(
                f"[PluginEngine] Timeout ({_get_timeout('LIFECYCLE_TIMEOUT_PREFLIGHT')}s) in on_preflight for {plugin.metadata.id}"
            )
            plugin.status = "PREFLIGHT_TIMEOUT"
            plugin.state = PluginState.FAILED
            if plugin.metadata.is_core:
                all_passed = False
            else:
                plugin.is_enabled = False
        except Exception as e:
            logger.error(f"[PluginEngine] Preflight exception in {plugin.metadata.id}: {e}", exc_info=True)
            plugin.status = "PREFLIGHT_EXCEPTION"
            plugin.state = PluginState.FAILED
            if plugin.metadata.is_core:
                all_passed = False
            else:
                plugin.is_enabled = False

    return all_passed


def _wire_reactive_events(self, plugin: TradingPlugin) -> None:
    """Subscribe plugin reactive methods to EventBus if overridden."""
    pid = plugin.metadata.id

    # on_tick
    if type(plugin).on_tick is not TradingPlugin.on_tick:

        async def _tick_handler(evt: TickPriceEvent):
            if plugin.is_enabled:
                await plugin.on_tick(evt)

        self.event_bus.subscribe(TickPriceEvent, _tick_handler)
        self._disposers[pid].append(lambda: self.event_bus.unsubscribe(TickPriceEvent, _tick_handler))

    # on_bar
    if type(plugin).on_bar is not TradingPlugin.on_bar:

        async def _bar_handler(evt: BarClosedEvent):
            if plugin.is_enabled:
                await plugin.on_bar(evt)

        self.event_bus.subscribe(BarClosedEvent, _bar_handler)
        self._disposers[pid].append(lambda: self.event_bus.unsubscribe(BarClosedEvent, _bar_handler))

    # on_order_state
    if type(plugin).on_order_state is not TradingPlugin.on_order_state:

        async def _order_handler(evt: OrderStateChangedEvent):
            if plugin.is_enabled:
                await plugin.on_order_state(evt)

        self.event_bus.subscribe(OrderStateChangedEvent, _order_handler)
        self._disposers[pid].append(lambda: self.event_bus.unsubscribe(OrderStateChangedEvent, _order_handler))

    # on_risk_breach
    if type(plugin).on_risk_breach is not TradingPlugin.on_risk_breach:

        async def _breach_handler(evt: RiskBreachEvent):
            if plugin.is_enabled:
                await plugin.on_risk_breach(evt)

        self.event_bus.subscribe(RiskBreachEvent, _breach_handler)
        self._disposers[pid].append(lambda: self.event_bus.unsubscribe(RiskBreachEvent, _breach_handler))

    # on_circuit_breaker
    if type(plugin).on_circuit_breaker is not TradingPlugin.on_circuit_breaker:

        async def _cb_handler(evt: CircuitBreakerEvent):
            if plugin.is_enabled:
                await plugin.on_circuit_breaker(evt)

        self.event_bus.subscribe(CircuitBreakerEvent, _cb_handler)
        self._disposers[pid].append(lambda: self.event_bus.unsubscribe(CircuitBreakerEvent, _cb_handler))


async def start(self) -> None:
    """Execute on_recovery then on_start for all enabled plugins in topological order."""
    if self._is_started:
        return

    # 1. Recovery stage
    for plugin in self.ordered_plugins:
        if not plugin.is_enabled:
            continue
        try:
            async with asyncio.timeout(_get_timeout("LIFECYCLE_TIMEOUT_RECOVERY")):
                await plugin.on_recovery(self.container)
        except TimeoutError:
            logger.error(
                f"[PluginEngine] Timeout ({_get_timeout('LIFECYCLE_TIMEOUT_RECOVERY')}s) in on_recovery for {plugin.metadata.id}"
            )
            plugin.status = "RECOVERY_TIMEOUT"
            plugin.state = PluginState.FAILED
        except Exception as e:
            logger.error(f"[PluginEngine] Error in on_recovery for {plugin.metadata.id}: {e}", exc_info=True)
            plugin.status = "RECOVERY_FAILED"
            plugin.state = PluginState.FAILED

    # 2. Start stage
    if self.task_registry is not None:
        tr = self.task_registry
    elif TaskRegistry is not None:
        tr = TaskRegistry(asyncio.Event())
    else:
        tr = None

    for plugin in self.ordered_plugins:
        if not plugin.is_enabled:
            continue
        try:
            async with asyncio.timeout(_get_timeout("LIFECYCLE_TIMEOUT_START")):
                await plugin.on_start(self.container, tr)
            plugin.status = PluginState.RUNNING.value
            plugin.state = PluginState.RUNNING
            logger.info(f"[PluginEngine] Started plugin: {plugin.metadata.id} v{plugin.metadata.version}")
        except TimeoutError:
            logger.error(
                f"[PluginEngine] Timeout ({_get_timeout('LIFECYCLE_TIMEOUT_START')}s) in on_start for {plugin.metadata.id}"
            )
            plugin.status = "START_TIMEOUT"
            plugin.state = PluginState.START_FAILED
        except Exception as e:
            logger.error(f"[PluginEngine] Error in on_start for {plugin.metadata.id}: {e}", exc_info=True)
            plugin.status = "START_FAILED"
            plugin.state = PluginState.START_FAILED

    self._is_started = True
    await emit_lifecycle_hook_safe(PluginHook.ON_STARTUP, engine=self)


async def stop(self) -> None:
    """Stop all plugins in reverse topological order and execute all disposers."""
    self._is_started = False
    await emit_lifecycle_hook_safe(PluginHook.ON_SHUTDOWN, engine=self)
    get_plugin_manager().unregister_owner("project_hooks")
    for plugin in reversed(self.ordered_plugins):
        pid = plugin.metadata.id
        try:
            async with asyncio.timeout(_get_timeout("LIFECYCLE_TIMEOUT_STOP")):
                await plugin.on_stop()
            logger.debug(f"[PluginEngine] on_stop complete for {pid}")
        except TimeoutError:
            logger.error(f"[PluginEngine] Timeout ({_get_timeout('LIFECYCLE_TIMEOUT_STOP')}s) in on_stop for {pid}")
            plugin.status = "STOP_TIMEOUT"
            plugin.state = PluginState.STOPPED
        except Exception as e:
            logger.error(f"[PluginEngine] Error in on_stop for {pid}: {e}", exc_info=True)
            plugin.status = "STOP_FAILED"
            plugin.state = PluginState.STOPPED

        # Run registered engine disposers in strict LIFO order
        for disposer in reversed(self._disposers.get(pid, [])):
            try:
                res = disposer()
                if inspect.isawaitable(res):
                    await res
            except Exception as d_err:
                logger.debug(f"[PluginEngine] Disposer note for {pid}: {d_err}")
        sys.modules.pop(f"plugin_{pid}", None)

    # Tear down all active PluginContext instances in LIFO order
    for pid, ctx in reversed(list(self.contexts.items())):
        try:
            await ctx.teardown()
        except Exception as ctx_err:
            logger.debug(f"[PluginEngine] Context teardown note for {pid}: {ctx_err}")
    self.contexts.clear()

    self._disposers.clear()
    await drain_tracked_tasks(self._background_tasks)
    logger.info("[PluginEngine] All plugins stopped and resources disposed cleanly.")


def on_config_reloaded(self, new_config: dict) -> None:
    """Synchronous callback for ConfigReloader, scheduling async propagation."""
    try:
        loop = asyncio.get_running_loop()
        spawn_tracked_task(
            self.propagate_config_reload(new_config),
            task_set=self._background_tasks,
            name="plugin_engine.propagate_config_reload",
            logger=logger,
            loop=loop,
        )
    except RuntimeError:
        asyncio.run(self.propagate_config_reload(new_config))


async def propagate_config_reload(self, new_config: dict) -> None:
    """Propagate configuration reload to active plugins."""
    self.apply_settings_overrides(new_config)
    plugins_cfg = new_config.get("plugins", {})
    target_plugins = self.ordered_plugins if self.ordered_plugins else list(self.plugins.values())
    for plugin in target_plugins:
        if not plugin.is_enabled:
            continue
        pid = plugin.metadata.id
        cat = getattr(plugin.metadata.category, "value", str(plugin.metadata.category))
        p_conf = (
            plugins_cfg.get(pid, {})
            or plugins_cfg.get(cat, {}).get("available", {}).get(pid, {})
            or plugins_cfg.get(cat, {}).get("options", {}).get(pid, {})
            or plugins_cfg.get("registry", {}).get(pid, {})
            or new_config
        )
        try:
            async with asyncio.timeout(_get_timeout("LIFECYCLE_TIMEOUT_CONFIG_RELOAD")):
                if hasattr(plugin, "on_config_reloaded"):
                    res = getattr(plugin, "on_config_reloaded")(p_conf)
                    if inspect.isawaitable(res):
                        await res
                if hasattr(plugin, "on_config_reload"):
                    res = plugin.on_config_reload(p_conf)
                    if inspect.isawaitable(res):
                        await res
            logger.info(f"[PluginEngine] Config reloaded for {pid}")
        except Exception as e:
            logger.error(f"[PluginEngine] Config reload error in {pid}: {e}", exc_info=True)
