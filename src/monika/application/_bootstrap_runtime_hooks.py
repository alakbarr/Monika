# ==============================================================================
# File: _bootstrap_runtime_hooks.py
# Description: Lazy Runtime Hook Specs and Registration Helpers for Bootstrap
# ==============================================================================

"""Lazy runtime hooks exposed to ``monika.core.container`` from ``bootstrap``."""

from __future__ import annotations

import importlib
from typing import Any, Callable, Optional

_LAZY_SYMBOL_HOOK_SPECS: dict[str, tuple[str, tuple[str, ...]]] = {
    "plugin_get_prompt_section_registry": (
        "monika.application.analysis.prompt.prompt_section_registry",
        ("get_prompt_section_registry",),
    ),
    "plugin_get_broker_registry": ("monika.application.execution.broker_registry", ("BrokerAdapterRegistry",)),
    "plugin_get_strategy_base": ("monika.application.analysis.strategies.base_strategy", ("EdgeStrategy",)),
    "plugin_get_strategy_registry": ("monika.application.analysis.strategies.registry", ("StrategyRegistry",)),
    "plugin_get_tool_registry_bindings": (
        "monika.application.analysis.tools.registry",
        ("CORE_PROTECTED_TOOLS", "ToolDefinition", "ToolRegistry"),
    ),
    "plugin_get_unified_registry_bindings": (
        "monika.application.analysis.tools.unified_registry",
        ("ToolEntry", "unified_tool_registry"),
    ),
    "analytics_get_strategy_decay_monitor_fn": (
        "monika.application.analysis.strategies.decay_monitor",
        ("get_strategy_decay_monitor",),
    ),
    "analytics_get_outcome_linker_cls": ("monika.application.analysis.memory.outcome_linker", ("OutcomeLinker",)),
    "analytics_get_promote_lesson_fn": (
        "monika.application.analysis.memory.lesson_consolidator",
        ("promote_lesson_to_playbook",),
    ),
    "get_unified_agent_loop_cls": ("monika.application.agent.harness.unified_agent_loop", ("UnifiedAgentLoop",)),
    "get_dynamic_tool_loader_cls": ("monika.application.agent.harness.dynamic_tool_loader", ("DynamicToolLoader",)),
    "get_point_in_time_engine_cls": (
        "monika.application.backtest.point_in_time_engine",
        ("PointInTimeBacktestEngine",),
    ),
    "get_walk_forward_engine_cls": ("monika.application.backtest.walk_forward_engine", ("WalkForwardEngine",)),
    "get_strategy_synthesis_scheduler_cls": (
        "monika.application.scheduler.strategy_synthesis_scheduler",
        ("StrategySynthesisScheduler",),
    ),
    "get_unified_cron_engine_fn": ("monika.application.scheduler.unified_cron_engine", ("get_unified_cron_engine",)),
    "get_system_doctor_cls": ("monika.application.diagnostics.doctor", ("SystemDoctor",)),
    "get_debate_orchestrator_cls": ("monika.application.graph.nodes.debate.subgraph", ("DebateOrchestrator",)),
    "get_config_management_service_cls": (
        "monika.application.services.config_management_service",
        ("ConfigManagementService",),
    ),
    "get_agent_runtime_facade_cls": ("monika.application.services.agent_runtime_service", ("AgentRuntimeFacade",)),
    "get_startup_checker_cls": ("monika.application.agent.startup_checks", ("StartupChecker",)),
    "get_adhoc_scheduler_proxy_cls": ("monika.application.scheduler.adhoc_proxy", ("AdHocSchedulerProxy",)),
    "get_build_trading_graph_fn": ("monika.application.graph.workflow", ("build_trading_graph",)),
    "get_autonomous_daemon_fn": (
        "monika.application.orchestrator._executive_wiring",
        ("get_autonomous_daemon",),
    ),
    "get_executive_reporting_service_fn": (
        "monika.application.orchestrator._executive_wiring",
        ("get_executive_reporting_service",),
    ),
    "get_agent_room_service_cls": ("monika.application.services.agent_room_service", ("AgentRoomService",)),
    "get_agent_orchestration_hub_cls": (
        "monika.application.services.agent_orchestration_hub",
        ("AgentOrchestrationHub",),
    ),
    "get_executive_feedback_evaluator_fn": (
        "monika.application.services.executive_feedback_evaluator",
        ("get_executive_feedback_evaluator",),
    ),
}


def get_plugin_engine_hook() -> Any:
    """Resolve the shared PluginEngine lazily."""
    from monika.application.plugins.engine.engine import get_plugin_engine

    return get_plugin_engine()


def get_default_tool_handler_package_hook() -> str:
    """Return default built-in tool handler package path."""
    return "monika.application.analysis.tools.handlers"


def load_builtin_tools_hook() -> None:
    """Import built-in tool domains/handlers and trigger discovery once if empty."""
    from monika.application.analysis.tools import registry as _reg_mod

    importlib.import_module("monika.application.agent.harness.turn_deliverables")
    importlib.import_module("monika.application.analysis.tools.domain")
    importlib.import_module("monika.application.analysis.tools.handlers")
    dtr = _reg_mod.default_tool_registry
    if not dtr._tools and not dtr._handlers:
        dtr.auto_discover()


def build_executor_domain_handlers_hook(settings: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Construct domain tool handler instances for ToolExecutor."""
    from monika.application.analysis.tools.domain.macro_handlers import MacroToolHandlers
    from monika.application.analysis.tools.domain.position_handlers import PositionToolHandlers
    from monika.application.analysis.tools.domain.pretrade_math_handlers import ExecutionToolHandlers
    from monika.application.analysis.tools.domain.sentiment_handlers import SentimentToolHandlers
    from monika.application.analysis.tools.domain.technical_handlers import TechnicalToolHandlers

    cfg = settings if isinstance(settings, dict) else {}
    return {
        "execution_handlers": ExecutionToolHandlers(cfg),
        "position_handlers": PositionToolHandlers(cfg),
        "macro_handlers": MacroToolHandlers(cfg),
        "sentiment_handlers": SentimentToolHandlers(cfg),
        "technical_handlers": TechnicalToolHandlers(cfg),
    }


def ensure_strategies_loaded_hook() -> None:
    """Ensure built-in edge strategies are registered unless already loading."""
    from monika.application.analysis.strategies import is_loading_strategies, load_all_strategies

    if not is_loading_strategies():
        load_all_strategies()


def register_bootstrap_runtime_hooks(
    register_fn: Callable[[str, Callable[..., Any]], Any],
    lazy_resolver: Callable[[str], Any],
) -> None:
    """Register standard tool, plugin, strategy, and lazy symbol hooks into core.container."""
    register_fn("get_plugin_engine", get_plugin_engine_hook)
    register_fn("get_default_tool_handler_package", get_default_tool_handler_package_hook)
    register_fn("load_builtin_tools", load_builtin_tools_hook)
    register_fn("build_executor_domain_handlers", build_executor_domain_handlers_hook)
    register_fn("ensure_strategies_loaded", ensure_strategies_loaded_hook)
    for hook_name in _LAZY_SYMBOL_HOOK_SPECS:
        register_fn(hook_name, lambda _n=hook_name: lazy_resolver(_n))
