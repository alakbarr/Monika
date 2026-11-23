# ==============================================================================
# File: tests/test_bootstrap_composition_root.py
# Description: Unit tests for Unified Application Composition Root & ServiceContainer
# ==============================================================================

import pytest
from unittest.mock import MagicMock, patch

from monika.application.bootstrap import (
    BootstrapRuntime,
    bootstrap_runtime,
    bootstrap_application,
    build_application_container,
)
from monika.core.container import ServiceContainer


def test_bootstrap_runtime_lifecycle():
    BootstrapRuntime.reset()
    assert not BootstrapRuntime.is_initialized()
    bootstrap_runtime()
    assert BootstrapRuntime.is_initialized()
    # Idempotent call
    bootstrap_runtime()
    assert BootstrapRuntime.is_initialized()


def test_build_application_container_default():
    settings = {
        "trading": {"symbols": ["EURUSD"]},
        "execution": {"mode": "paper"},
    }
    container = build_application_container(settings=settings)
    assert isinstance(container, ServiceContainer)

    # Core settings and registry
    assert container.get("settings") == settings
    assert container.get("event_bus") is not None
    assert container.get("task_registry") is not None
    assert container.get("activity_logger") is not None

    # Core risk, execution, and registry wiring (zero-arg dummy service factories removed in R4.1)
    assert container.get("position_sizer") is not None
    assert container.get("risk_gate") is not None
    assert container.get("execution_service") is not None
    assert container.get("broker_registry") is not None
    assert container.get("execution_service").sizer is container.get("position_sizer")
    assert container.get("execution_service").risk_gate is container.get("risk_gate")
    assert container.get("risk_gate")._get_sizer() is container.get("position_sizer")
    assert not hasattr(ServiceContainer, "event_store")
    assert not hasattr(ServiceContainer, "plugin_manager")


def test_build_application_container_with_overrides():
    mock_mt5 = MagicMock()
    mock_risk = MagicMock()
    overrides = {
        "mt5_client": mock_mt5,
        "risk_gate": mock_risk,
        "custom_marker": "active",
    }
    container = build_application_container(
        settings={"env": "test"},
        overrides=overrides,
    )
    assert container.get("mt5_client") is mock_mt5
    assert container.get("risk_gate") is mock_risk
    assert container.get("custom_marker") == "active"


def test_bootstrap_application_one_shot():
    with patch("monika.application.bootstrap.bootstrap_runtime") as mock_boot:
        settings = {"test": True}
        container = bootstrap_application(settings=settings)
        mock_boot.assert_called_once()
        assert container.get("settings") == settings


def test_shared_resolvers_and_broker_registry_wiring():
    from monika.application.bootstrap import (
        resolve_shared_execution_service,
        resolve_shared_position_sizer,
        resolve_shared_risk_gate,
    )
    from monika.application.execution.broker_registry import BrokerAdapterRegistry, _register_builtins
    from monika.infrastructure.brokers.broker_adapter import SimulatedBrokerAdapter

    BrokerAdapterRegistry.reset()
    _register_builtins()
    try:
        settings = {"trading": {"symbols": ["EURUSD"]}, "paper_trading": {"enabled": True}}
        container = build_application_container(settings=settings)

        reg = container.get("broker_registry")
        assert reg is BrokerAdapterRegistry
        active = BrokerAdapterRegistry.get_active()
        assert isinstance(active, SimulatedBrokerAdapter)

        assert resolve_shared_position_sizer(settings=settings) is container.get("position_sizer")
        assert resolve_shared_risk_gate(settings=settings) is container.get("risk_gate")
        assert resolve_shared_execution_service(settings=settings) is container.get("execution_service")
    finally:
        BrokerAdapterRegistry.reset()
        _register_builtins()


def test_r43_risk_port_registry_and_notifier_delegation():
    from monika.domain.ports.risk_ports import RiskPortRegistry
    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

    assert not hasattr(AgentNotifier, "_shared_bot")
    assert not hasattr(AgentNotifier, "_shared_token")

    def _sentinel(*_a: object, **_kw: object) -> str:
        return "ok"

    orig = RiskPortRegistry.event_publisher
    try:
        RiskPortRegistry.event_publisher = _sentinel
        assert RiskPortRegistry.event_publisher is _sentinel
        assert ServiceContainer.get_instance().get_port("event_publisher") is _sentinel

        # Preserved ports survive ServiceContainer.reset(), while RiskPortRegistry.reset() clears them.
        ServiceContainer.reset()
        assert RiskPortRegistry.event_publisher is _sentinel

        RiskPortRegistry.reset()
        assert RiskPortRegistry.event_publisher is None
    finally:
        RiskPortRegistry.event_publisher = orig


def test_r43_unified_plugin_engine_and_singletons_in_container():
    from monika.application.agent.readonly_replay_cache import ReadOnlyReplayCache
    from monika.application.agent.task_registry import TaskRegistry
    from monika.application.agent.turn_lease_manager import SymbolTurnLeaseManager
    from monika.application.analysis.memory.frozen_snapshot import FrozenSnapshotManager
    from monika.application.analysis.prompt.prompt_section_registry import PromptSectionRegistry
    from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor
    from monika.application.analysis.subagent.adhoc_manager import AdHocSubagentManager
    from monika.application.analysis.subagent.isolated_harness import TreeBudgetTracker
    from monika.application.analysis.tools.handlers.interactive_question import (
        InteractiveQuestionHub,
        get_timed_question_wait,
    )
    from monika.application.analysis.tools.registry import ToolRegistry
    from monika.application.analysis.tools.tool_result_storage import ToolResultStorage
    from monika.application.plugins.engine.engine import PluginEngine
    from monika.application.plugins.engine.hooks import HookDispatcher, get_plugin_manager
    from monika.application.scheduler.unified_cron_engine import UnifiedCronEngine
    from monika.application.services.market_snapshot_service import MarketSnapshotService
    from monika.application.services.pairing_service import PairingManager
    from monika.application.skills.unified_runtime import UnifiedSkillsRuntime
    from monika.core.config.config_manager import ConfigManager
    from monika.core.telemetry.metrics_exporter import MetricsCollector
    from monika.domain.market.candle_ring_buffer import RingBufferHub
    from monika.domain.risk.approval_hub import ApprovalHub
    from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard
    from monika.infrastructure.brokers.mt5.client import MT5Client
    from monika.infrastructure.credentials.credential_pool import CredentialPool
    from monika.infrastructure.data_ingestion.sources.circuit_breaker import DataFeedCircuitBreaker
    from monika.infrastructure.data_ingestion.sources.web_search import WebSearchService
    from monika.infrastructure.llm.cycle_budget_guard import CycleBudgetGuard
    from monika.infrastructure.llm.llmlingua_compressor import AdaptiveLLMLinguaCompressor
    from monika.infrastructure.mcp.client import McpClientManager
    from monika.infrastructure.network.http_client_factory import HttpClientFactory
    from monika.infrastructure.providers.runtime_model_registry import RuntimeModelRegistry
    from monika.infrastructure.storage.spill_store import SpillStore
    from monika.interfaces.gateway.webhook_ingress import WebhookIngressRouter

    ServiceContainer.reset()
    container = build_application_container(settings={"trading": {"symbols": ["EURUSD"]}})
    assert container.get("config_manager") is ConfigManager.get_instance()
    assert container.get("approval_hub") is ApprovalHub.get_instance()
    assert container.get("idempotency_guard") is IdempotencyGuard.get_instance()
    assert container.get("plugin_manager") is HookDispatcher.get_instance()
    assert container.get("plugin_manager") is get_plugin_manager()
    engine = container.get("plugin_engine")
    assert engine is PluginEngine.get_instance()
    assert engine.hook_manager is container.get("plugin_manager")

    tool_reg = ToolRegistry.get_instance()
    prompt_reg = PromptSectionRegistry.get_instance()
    assert ToolRegistry.get_instance() is tool_reg
    assert PromptSectionRegistry.get_instance() is prompt_reg

    # Standard singletons share identity within active container and reset on ServiceContainer.reset()
    singleton_pairs = [
        (lambda: RingBufferHub.get_instance(), RingBufferHub),
        (lambda: IdempotencyGuard.get_instance(), IdempotencyGuard),
        (lambda: MT5Client.get_instance(), MT5Client),
        (lambda: RuntimeModelRegistry.get_instance(), RuntimeModelRegistry),
        (lambda: CredentialPool.get_instance(), CredentialPool),
        (lambda: AdaptiveLLMLinguaCompressor.get_instance(), AdaptiveLLMLinguaCompressor),
        (lambda: DataFeedCircuitBreaker.get_instance(), DataFeedCircuitBreaker),
        (lambda: SpillStore.get_instance(), SpillStore),
        (lambda: WebhookIngressRouter.get_instance(), WebhookIngressRouter),
        (lambda: WebSearchService.get_instance(), WebSearchService),
        (lambda: CycleBudgetGuard.get_instance(), CycleBudgetGuard),
        (lambda: HttpClientFactory.get_instance(), HttpClientFactory),
        (lambda: McpClientManager.get_instance(), McpClientManager),
        (lambda: ReadOnlyReplayCache.get_instance(), ReadOnlyReplayCache),
        (lambda: TaskRegistry.get_instance(), TaskRegistry),
        (lambda: SymbolTurnLeaseManager.get_instance(), SymbolTurnLeaseManager),
        (lambda: FrozenSnapshotManager.get_instance(), FrozenSnapshotManager),
        (lambda: StrategyDecayMonitor.get_instance(), StrategyDecayMonitor),
        (lambda: AdHocSubagentManager.get_instance(), AdHocSubagentManager),
        (lambda: TreeBudgetTracker.get_instance(), TreeBudgetTracker),
        (lambda: ToolResultStorage.get_instance(), ToolResultStorage),
        (lambda: MarketSnapshotService.get_instance(), MarketSnapshotService),
        (lambda: PairingManager.get_instance(), PairingManager),
        (lambda: UnifiedCronEngine.get_instance(), UnifiedCronEngine),
        (lambda: UnifiedSkillsRuntime.get_instance(), UnifiedSkillsRuntime),
        (lambda: InteractiveQuestionHub.get_instance(), InteractiveQuestionHub),
        (lambda: MetricsCollector(), MetricsCollector),
    ]
    before_ids = {}
    for getter, cls in singleton_pairs:
        first = getter()
        assert getter() is first
        assert first.__class__._instance is first or cls is MetricsCollector
        before_ids[cls] = first
    waiter_before = get_timed_question_wait()
    assert InteractiveQuestionHub.get_instance().waiter is waiter_before

    ServiceContainer.reset()
    # Catalog singletons preserve import-time registrations across ServiceContainer.reset()
    assert ToolRegistry.get_instance() is tool_reg
    assert PromptSectionRegistry.get_instance() is prompt_reg
    # Non-catalog singletons yield fresh instances after ServiceContainer.reset()
    for getter, cls in singleton_pairs:
        assert getter() is not before_ids[cls]
    assert get_timed_question_wait() is not waiter_before
