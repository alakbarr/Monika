# ==============================================================================
# File: logging_observability/dashboard/routes/__init__.py
# Description: Router Aggregation and Exports for Dashboard API
# ==============================================================================

from monika.interfaces.dashboard.routes.agents import agents_router
from monika.interfaces.dashboard.routes.backtest import backtest_router
from monika.interfaces.dashboard.routes.benchmark import benchmark_router
from monika.interfaces.dashboard.routes.benchmark_actions import benchmark_actions_router
from monika.interfaces.dashboard.routes.custom_backtest import custom_backtest_router
from monika.interfaces.dashboard.routes.custom_indicators import custom_indicators_router
from monika.interfaces.dashboard.routes.common import (
    ClosePositionRequest,
    CrystallizeSkillRequest,
    DeprecateSkillRequest,
    ModifyPositionRequest,
    OverrideRiskRequest,
    SteerRequest,
    TriggerCycleRequest,
    _active_websockets,
    _CONTAINER_DEP,
    _dependencies,
    _get_settings_path,
    _safe_json,
    _start_time,
    broadcast_live_event,
    get_container,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
    set_dashboard_dependencies,
)
from monika.interfaces.dashboard.routes.config import config_router
from monika.interfaces.dashboard.routes.config_budget import config_budget_router
from monika.interfaces.dashboard.routes.config_models import config_models_router
from monika.interfaces.dashboard.routes.credentials import credentials_router
from monika.interfaces.dashboard.routes.intelligence import intelligence_router
from monika.interfaces.dashboard.routes.mcp_clients import mcp_clients_router
from monika.interfaces.dashboard.routes.mcp_server import mcp_router
from monika.interfaces.dashboard.routes.memory import memory_router
from monika.interfaces.dashboard.routes.missions import missions_router
from monika.interfaces.dashboard.routes.observability import (
    _build_graph_state_for_cycle,
    observability_router,
)
from monika.interfaces.dashboard.routes.onboarding import onboarding_router
from monika.interfaces.dashboard.routes.orchestration import orchestration_router
from monika.interfaces.dashboard.routes.plugins import plugins_router
from monika.interfaces.dashboard.routes.remote_devices import remote_devices_router
from monika.interfaces.dashboard.routes.system import system_router
from monika.interfaces.dashboard.routes.tokens import tokens_router
from monika.interfaces.dashboard.routes.trace_search import trace_search_router
from monika.interfaces.dashboard.routes.trading import trading_router
from monika.interfaces.dashboard.routes.uploads import uploads_router
from monika.interfaces.dashboard.routes.ws import websocket_router

all_routers = [
    system_router,
    tokens_router,
    config_router,
    config_budget_router,
    config_models_router,
    agents_router,
    trading_router,
    trace_search_router,
    observability_router,
    websocket_router,
    backtest_router,
    custom_backtest_router,
    custom_indicators_router,
    memory_router,
    missions_router,
    intelligence_router,
    plugins_router,
    benchmark_router,
    benchmark_actions_router,
    mcp_router,
    mcp_clients_router,
    credentials_router,
    uploads_router,
    onboarding_router,
    orchestration_router,
    remote_devices_router,
]

__all__ = [
    "system_router",
    "tokens_router",
    "config_router",
    "config_budget_router",
    "config_models_router",
    "agents_router",
    "trading_router",
    "observability_router",
    "websocket_router",
    "trace_search_router",
    "backtest_router",
    "custom_backtest_router",
    "custom_indicators_router",
    "memory_router",
    "missions_router",
    "intelligence_router",
    "plugins_router",
    "benchmark_router",
    "benchmark_actions_router",
    "mcp_router",
    "mcp_clients_router",
    "credentials_router",
    "uploads_router",
    "onboarding_router",
    "orchestration_router",
    "remote_devices_router",
    "all_routers",
    "get_container",
    "resolve_container_dependency",
    "resolve_dashboard_container",
    "set_dashboard_dependencies",
    "get_dashboard_dependency",
    "broadcast_live_event",
    "_safe_json",
    "_dependencies",
    "_active_websockets",
    "_CONTAINER_DEP",
    "_start_time",
    "_get_settings_path",
    "_build_graph_state_for_cycle",
    "TriggerCycleRequest",
    "OverrideRiskRequest",
    "ClosePositionRequest",
    "ModifyPositionRequest",
    "DeprecateSkillRequest",
    "CrystallizeSkillRequest",
    "SteerRequest",
]
