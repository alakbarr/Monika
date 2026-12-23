# ==============================================================================
# File: infrastructure/di_registry.py
# ==============================================================================

"""
Canonical Infrastructure Port & Binding Registry for Monika.
Collects infrastructure adapters, SQLAlchemy repositories, LLM helpers, and
broker bindings so application/bootstrap.py remains a concise composition root.
"""

from __future__ import annotations

import importlib
import logging
from pathlib import Path
from typing import Any, Callable, Optional

from monika.domain.ports.auth_mcp_port import AlphaCatalogPort

logger = logging.getLogger("TradingAgent.Infrastructure.DIRegistry")


class _LazyAlphaCatalogPort(AlphaCatalogPort):
    """Defer AuthMcpAdapter & catalog initialization until factor discovery/loading is actually requested."""

    def __init__(self, container: Any) -> None:
        self._container = container

    def _resolve(self) -> AlphaCatalogPort:
        return self._container.get("alpha_catalog_port")

    def load_catalog_dict(self, catalog_path: Optional[Path] = None) -> dict[str, object]:
        return self._resolve().load_catalog_dict(catalog_path=catalog_path)

    def hydrate_factor_registry(self, catalog_path: Optional[Path] = None) -> int:
        return self._resolve().hydrate_factor_registry(catalog_path=catalog_path)

    def read_factor_source(self, file_path: Path) -> str:
        return self._resolve().read_factor_source(file_path)

    def discover_factor_sources(self, factors_dir: Path) -> list[tuple[Path, str]]:
        return self._resolve().discover_factor_sources(factors_dir)

    def load_factor_compute(self, module_name: str, file_path: Path) -> object:
        return self._resolve().load_factor_compute(module_name, file_path)


def _lazy_class_factory(module_path: str, class_name: str) -> Callable[[Any], Any]:
    def _factory(_container: Any) -> Any:
        mod = importlib.import_module(module_path)
        return getattr(mod, class_name)()

    return _factory


_PORT_FACTORY_SPECS: dict[str, tuple[str, str]] = {
    "unit_of_work": ("monika.infrastructure.database.repositories.unit_of_work", "SqlAlchemyUnitOfWork"),
    "uow_factory": ("monika.infrastructure.adapters", "SqlAlchemyUnitOfWorkFactory"),
    "persistence_port": ("monika.infrastructure.adapters", "SqlAlchemyPersistenceAdapter"),
    "broker_gateway_port": ("monika.infrastructure.adapters", "InfrastructureBrokerGatewayAdapter"),
    "market_data_feed_port": ("monika.infrastructure.adapters", "InfrastructureMarketDataFeedAdapter"),
    "notification_port": ("monika.infrastructure.adapters", "InfrastructureNotificationAdapter"),
    "model_provider_port": ("monika.infrastructure.adapters", "InfrastructureModelProviderAdapter"),
    "model_discovery_port": ("monika.infrastructure.adapters", "InfrastructureModelDiscoveryAdapter"),
    "llm_runtime_port": ("monika.infrastructure.adapters", "InfrastructureLlmRuntimeAdapter"),
    "sandbox_storage_port": ("monika.infrastructure.adapters", "InfrastructureSandboxStorageAdapter"),
    "auth_mcp_port": ("monika.infrastructure.adapters", "InfrastructureAuthMcpAdapter"),
    "settings_runtime_ops": (
        "monika.infrastructure.adapters.settings_runtime_adapter",
        "InfrastructureSettingsRuntimeAdapter",
    ),
    "market_structure_store": (
        "monika.infrastructure.database.repositories.market_structure_repository",
        "SqlAlchemyMarketStructureRepository",
    ),
    "technical_indicator_store": (
        "monika.infrastructure.database.repositories.technical_indicator_repository",
        "SqlAlchemyTechnicalIndicatorRepository",
    ),
    "token_audit_store": (
        "monika.infrastructure.database.repositories.token_audit_repository",
        "SqlAlchemyTokenAuditRepository",
    ),
    "analytics_query_store": (
        "monika.infrastructure.database.repositories.analytics_query_repository",
        "SqlAlchemyAnalyticsQueryRepository",
    ),
    "paper_tracker_store": (
        "monika.infrastructure.database.repositories.paper_tracker_repository",
        "SqlAlchemyPaperTrackerRepository",
    ),
    "execution_order_store": (
        "monika.infrastructure.database.repositories.execution_order_store_repository",
        "SqlAlchemyExecutionOrderStoreRepository",
    ),
    "execution_sync_store": (
        "monika.infrastructure.database.repositories.execution_sync_store_repository",
        "SqlAlchemyExecutionSyncStoreRepository",
    ),
    "learning_outbox_store": (
        "monika.infrastructure.database.repositories.learning_outbox_repository",
        "SqlAlchemyLearningOutboxRepository",
    ),
    "service_market_store": (
        "monika.infrastructure.database.repositories.service_market_store_repository",
        "SqlAlchemyServiceMarketStoreRepository",
    ),
    "service_benchmark_store": (
        "monika.infrastructure.database.repositories.service_benchmark_store_repository",
        "SqlAlchemyServiceBenchmarkStoreRepository",
    ),
    "service_operator_store": (
        "monika.infrastructure.database.repositories.service_operator_store_repository",
        "SqlAlchemyServiceOperatorStoreRepository",
    ),
    "programmatic_migration_port": (
        "monika.infrastructure.database.repositories.service_operator_store_repository",
        "SqlAlchemyServiceOperatorStoreRepository",
    ),
    "device_pairing_store": (
        "monika.infrastructure.database.repositories.device_pairing_repository",
        "SqlAlchemyDevicePairingRepository",
    ),
    "account_lease_store": (
        "monika.infrastructure.database.repositories.device_pairing_repository",
        "SqlAlchemyAccountLeaseRepository",
    ),
    "service_cli_store": (
        "monika.infrastructure.database.repositories.service_cli_store_repository",
        "SqlAlchemyServiceCliStoreRepository",
    ),
    "service_dashboard_query_store": (
        "monika.infrastructure.database.repositories.service_dashboard_query_repository",
        "SqlAlchemyServiceDashboardQueryRepository",
    ),
    "service_dashboard_intel_store": (
        "monika.infrastructure.database.repositories.service_dashboard_intel_repository",
        "SqlAlchemyServiceDashboardIntelRepository",
    ),
    "service_dashboard_trading_store": (
        "monika.infrastructure.database.repositories.service_dashboard_trading_repository",
        "SqlAlchemyServiceDashboardTradingRepository",
    ),
    "service_trading_store": (
        "monika.infrastructure.database.repositories.service_trading_store_repository",
        "SqlAlchemyServiceTradingStoreRepository",
    ),
    "terminal_store": (
        "monika.infrastructure.database.repositories.terminal_store_repository",
        "SqlAlchemyTerminalStoreRepository",
    ),
    "service_telegram_query_store": (
        "monika.infrastructure.database.repositories.service_telegram_query_repository",
        "SqlAlchemyServiceTelegramQueryRepository",
    ),
    "protocol_store": (
        "monika.infrastructure.database.repositories.protocol_repository",
        "SqlAlchemyProtocolRepository",
    ),
    "orchestrator_store": (
        "monika.infrastructure.database.repositories.orchestrator_repository",
        "SqlAlchemyOrchestratorRepository",
    ),
    "scheduler_research_store": (
        "monika.infrastructure.database.repositories.scheduler_research_repository",
        "SqlAlchemySchedulerResearchRepository",
    ),
    "scheduler_market_store": (
        "monika.infrastructure.database.repositories.scheduler_market_repository",
        "SqlAlchemySchedulerMarketRepository",
    ),
    "agent_room_store": (
        "monika.infrastructure.database.repositories.agent_workspace_repositories",
        "SqlAlchemyAgentRoomRepository",
    ),
    "orchestration_store": (
        "monika.infrastructure.database.repositories.orchestration_repository",
        "SqlAlchemyOrchestrationRepository",
    ),
    "agent_memory_store": (
        "monika.infrastructure.database.repositories.agent_workspace_repositories",
        "SqlAlchemyAgentMemoryRepository",
    ),
    "skill_binding_store": (
        "monika.infrastructure.database.repositories.agent_workspace_repositories",
        "SqlAlchemySkillBindingRepository",
    ),
    "brief_data_hub_store": (
        "monika.infrastructure.database.repositories.brief_data_hub_repository",
        "SqlAlchemyBriefDataHubRepository",
    ),
    "scheduler_ingestion_port": (
        "monika.infrastructure.adapters.scheduler_ingestion_adapter",
        "InfrastructureSchedulerIngestionAdapter",
    ),
    "scheduler_risk_store": (
        "monika.infrastructure.database.repositories.scheduler_risk_repository",
        "SqlAlchemySchedulerRiskRepository",
    ),
    "scheduler_trade_store": (
        "monika.infrastructure.database.repositories.scheduler_trade_repository",
        "SqlAlchemySchedulerTradeRepository",
    ),
    "scheduler_trigger_store": (
        "monika.infrastructure.database.repositories.scheduler_trigger_repository",
        "SqlAlchemySchedulerTriggerRepository",
    ),
    "scheduler_cycle_store": (
        "monika.infrastructure.database.repositories.scheduler_cycle_repository",
        "SqlAlchemySchedulerCycleRepository",
    ),
    "delivery_ledger_port": (
        "monika.infrastructure.database.repositories.delivery_ledger_repo",
        "SqlAlchemyDeliveryLedgerRepository",
    ),
    "mission_store_port": (
        "monika.infrastructure.database.repositories.mission_store_repo",
        "SqlAlchemyMissionStoreRepository",
    ),
    "cron_store": (
        "monika.infrastructure.database.repositories.cron_repository",
        "SqlAlchemyCronRepository",
    ),
    "turn_journal_store": (
        "monika.infrastructure.database.repositories.turn_journal_repository",
        "SqlAlchemyTurnJournalRepository",
    ),
    "task_board_store": (
        "monika.infrastructure.database.repositories.task_board_repository",
        "SqlAlchemyTaskBoardRepository",
    ),
    "tool_runtime_port": (
        "monika.infrastructure.adapters.tool_runtime_adapter",
        "InfrastructureToolRuntimeAdapter",
    ),
    "tool_submission_store": (
        "monika.infrastructure.database.repositories.tool_submission_repository",
        "SqlAlchemyToolSubmissionRepository",
    ),
    "tool_submission_runtime_port": (
        "monika.infrastructure.adapters.tool_submission_runtime_adapter",
        "InfrastructureToolSubmissionRuntimeAdapter",
    ),
    "tool_market_store": (
        "monika.infrastructure.database.repositories.tool_market_repository",
        "SqlAlchemyToolMarketRepository",
    ),
    "tool_market_runtime_port": (
        "monika.infrastructure.adapters.tool_market_runtime_adapter",
        "InfrastructureToolMarketRuntimeAdapter",
    ),
    "tool_trade_intel_store": (
        "monika.infrastructure.database.repositories.tool_trade_intel_repository",
        "SqlAlchemyToolTradeIntelRepository",
    ),
    "tool_trade_intel_runtime_port": (
        "monika.infrastructure.adapters.tool_trade_intel_runtime_adapter",
        "InfrastructureToolTradeIntelRuntimeAdapter",
    ),
    "calibration_validation_store": (
        "monika.infrastructure.database.repositories.calibration_validation_repository",
        "SqlAlchemyCalibrationValidationRepository",
    ),
    "custom_indicator_store": (
        "monika.infrastructure.database.repositories.custom_indicator_store_repository",
        "SqlAlchemyCustomIndicatorRepository",
    ),
    "diagnostics_runtime_port": (
        "monika.infrastructure.adapters.diagnostics_runtime_adapter",
        "InfrastructureDiagnosticsRuntimeAdapter",
    ),
    "agent_runtime_store": (
        "monika.infrastructure.database.repositories.agent_runtime_repository",
        "SqlAlchemyAgentRuntimeRepository",
    ),
    "agent_runtime_ops_port": (
        "monika.infrastructure.adapters.agent_runtime_ops_adapter",
        "InfrastructureAgentRuntimeOpsAdapter",
    ),
    "agent_chat_store": (
        "monika.infrastructure.database.repositories.agent_chat_repository",
        "SqlAlchemyAgentChatRepository",
    ),
    "agent_chat_runtime_port": (
        "monika.infrastructure.adapters.agent_chat_runtime_adapter",
        "InfrastructureAgentChatRuntimeAdapter",
    ),
    "graph_store": (
        "monika.infrastructure.database.repositories.graph_repository",
        "SqlAlchemyGraphRepository",
    ),
    "graph_runtime_port": (
        "monika.infrastructure.adapters.graph_runtime_adapter",
        "InfrastructureGraphRuntimeAdapter",
    ),
    "runtime_introspection_port": (
        "monika.infrastructure.adapters.runtime_introspection_adapter",
        "InfrastructureRuntimeIntrospectionAdapter",
    ),
    "broker_ea_installer_port": (
        "monika.infrastructure.brokers.ea_bridge.ea_installer",
        "EaInstallerAdapter",
    ),
    "remote_tunnel_port": (
        "monika.infrastructure.network.remote_tunnel_manager",
        "RemoteTunnelAdapter",
    ),
    "tier_migration_port": (
        "monika.infrastructure.database.tier_migration_engine",
        "SqlAlchemyTierMigrationEngine",
    ),
}


def register_canonical_infrastructure_ports(container: Any) -> None:
    """Wire all canonical repository stores and infrastructure adapter ports lazily into `ServiceContainer`."""
    from monika.domain.indicators.alpha_zoo.registry import FactorRegistry

    for port_name, (mod_path, cls_name) in _PORT_FACTORY_SPECS.items():
        container.register_factory(port_name, _lazy_class_factory(mod_path, cls_name))

    container.register_factory("alpha_catalog_port", lambda c: c.get("auth_mcp_port").alpha_catalog)
    FactorRegistry.configure_catalog_port(_LazyAlphaCatalogPort(container))


def get_infra_runtime_bindings() -> dict[str, Any]:
    """Return concrete infrastructure callbacks, adapters, and factories for runtime port wiring."""
    from monika.infrastructure.brokers.broker_adapter import OrderRequest, _get_pip_size
    from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
    from monika.infrastructure.brokers.mt5.client import MT5Client
    from monika.infrastructure.data_ingestion.sources.brent_yfinance import get_brent_price
    from monika.infrastructure.data_ingestion.sources.circuit_breaker import get_data_feed_circuit_breaker
    from monika.infrastructure.data_ingestion.sources.crypto_orderbook_depth import CryptoOrderbookDepth
    from monika.infrastructure.data_ingestion.sources.gold_physical_radar import GoldPhysicalRadar
    from monika.infrastructure.data_ingestion.sources.sovereign_yield_spreads import SovereignYieldSpreads
    from monika.infrastructure.database.cost_tracker import CostTracker
    from monika.infrastructure.database.db import get_read_session, get_session, get_write_session
    from monika.infrastructure.database.event_store import TradingEventStore
    from monika.infrastructure.database.models import Order
    from monika.infrastructure.database.repositories.analysis_data_repository import (
        SqlAlchemyAnalysisDataRepository,
    )
    from monika.infrastructure.database.repositories.backtest_repository import SqlAlchemyBacktestDataRepository
    from monika.infrastructure.database.repositories.benchmark_repository import SqlAlchemyBenchmarkRepository
    from monika.infrastructure.database.repositories.harness_experience_repository import (
        HarnessExperienceRepository,
    )
    from monika.infrastructure.database.repositories.macro_data_repository import SqlAlchemyMacroDataRepository
    from monika.infrastructure.database.repositories.memory_store_repository import SqlAlchemyMemoryStoreRepository
    from monika.infrastructure.database.repositories.pattern_similarity_repository import (
        SqlAlchemyPatternSimilarityRepository,
    )
    from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
    from monika.infrastructure.database.safe_ops import safe_commit
    from monika.infrastructure.llm.adaptive_thinking import (
        PerSymbolAdaptiveThinkingAllocator,
        QuantizedThinkingAllocator,
        clamp_thinking_budget_to_answer_room,
    )
    from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
    from monika.core.llm.caveman_compressor import compress_tool_payload
    from monika.infrastructure.llm.embedding import generate_gemini_embedding
    from monika.infrastructure.llm.instruction_budgeter import InstructionBudgeter
    from monika.core.llm.prompt_disciplines import get_model_discipline
    from monika.infrastructure.llm.prompt_compressor import (
        PromptBundleCompressor,
        estimate_tokens,
        truncate_to_budget,
    )
    from monika.core.llm.prompt_disciplines import get_universal_execution_discipline
    from monika.infrastructure.llm.prompt_tiers import (
        TieredSystemPrompt,
        build_tiered_prompt,
        compile_system_prompt_for_capacity,
        filter_tool_schemas_for_capacity,
        resolve_prompt_capacity_tier,
        strip_cache_anchor_padding,
    )
    from monika.infrastructure.llm.rate_limiting.claude_rate_limiter import ClaudeRateLimiter
    from monika.infrastructure.ml.timesfm_engine import TimesFMEngine
    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier, get_notifier
    from monika.infrastructure.providers.base_provider import BaseLLMClient, extract_and_parse_json
    from monika.infrastructure.providers.capabilities import (
        get_model_capabilities,
        resolve_effective_max_tokens,
        validate_role_token_headroom,
    )
    from monika.infrastructure.providers.llm_factory import (
        create_client,
        get_client_for_task,
        resolve_task_client_or_fallback,
    )
    from monika.core.models.candidates import (
        get_candidate_models,
        get_router_matrix,
        get_tier_models,
        make_role_config,
    )
    from monika.infrastructure.providers.structured_fallback import (
        invoke_structured_or_freetext,
        invoke_validated_json_with_repair,
    )
    from monika.infrastructure.storage.crypto_audit_ledger import CryptographicAuditLedger
    from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository

    async def ensure_db_tables() -> None:
        from monika.infrastructure.adapters import SqlAlchemyPersistenceAdapter

        await SqlAlchemyPersistenceAdapter().maintenance.ensure_tables()

    async def check_db_connectivity() -> None:
        from monika.infrastructure.adapters import SqlAlchemyPersistenceAdapter

        status = await SqlAlchemyPersistenceAdapter().maintenance.check_health()
        if not status.healthy:
            raise RuntimeError(status.detail or "Database connectivity check failed")

    return {
        "BaseLLMClient": BaseLLMClient,
        "ensure_db_tables": ensure_db_tables,
        "check_db_connectivity": check_db_connectivity,
        "SqlAlchemyAnalysisDataRepository": SqlAlchemyAnalysisDataRepository,
        "SqlAlchemyBacktestDataRepository": SqlAlchemyBacktestDataRepository,
        "SqlAlchemyBenchmarkRepository": SqlAlchemyBenchmarkRepository,
        "SqlAlchemyMacroDataRepository": SqlAlchemyMacroDataRepository,
        "SqlAlchemyMemoryStoreRepository": SqlAlchemyMemoryStoreRepository,
        "SqlAlchemyPatternSimilarityRepository": SqlAlchemyPatternSimilarityRepository,
        "SqlAlchemyRiskRepository": SqlAlchemyRiskRepository,
        "HarnessExperienceRepository": HarnessExperienceRepository,
        "CryptographicAuditLedger": CryptographicAuditLedger,
        "PlaybookCatalogRepository": PlaybookCatalogRepository,
        "get_notifier": get_notifier,
        "AgentNotifier": AgentNotifier,
        "get_client_for_task": get_client_for_task,
        "create_client": create_client,
        "resolve_task_client_or_fallback": resolve_task_client_or_fallback,
        "TimesFMEngine": TimesFMEngine,
        "CacheBreakpointManager": CacheBreakpointManager,
        "extract_and_parse_json": extract_and_parse_json,
        "invoke_structured_or_freetext": invoke_structured_or_freetext,
        "invoke_validated_json_with_repair": invoke_validated_json_with_repair,
        "get_session": get_session,
        "get_read_session": get_read_session,
        "get_write_session": get_write_session,
        "safe_commit": safe_commit,
        "get_model_capabilities": get_model_capabilities,
        "validate_role_token_headroom": validate_role_token_headroom,
        "resolve_effective_max_tokens": resolve_effective_max_tokens,
        "make_role_config": make_role_config,
        "get_candidate_models": get_candidate_models,
        "get_tier_models": get_tier_models,
        "get_router_matrix": get_router_matrix,
        "get_universal_execution_discipline": get_universal_execution_discipline,
        "estimate_tokens": estimate_tokens,
        "PromptBundleCompressor": PromptBundleCompressor,
        "resolve_prompt_capacity_tier": resolve_prompt_capacity_tier,
        "filter_tool_schemas_for_capacity": filter_tool_schemas_for_capacity,
        "TradingEventStore": TradingEventStore,
        "OrderRequest": OrderRequest,
        "SimulatedBrokerAdapter": SimulatedBrokerAdapter,
        "_get_pip_size": _get_pip_size,
        "Order": Order,
        "truncate_to_budget": truncate_to_budget,
        "get_model_discipline": get_model_discipline,
        "TieredSystemPrompt": TieredSystemPrompt,
        "InstructionBudgeter": InstructionBudgeter,
        "PerSymbolAdaptiveThinkingAllocator": PerSymbolAdaptiveThinkingAllocator,
        "compile_system_prompt_for_capacity": compile_system_prompt_for_capacity,
        "strip_cache_anchor_padding": strip_cache_anchor_padding,
        "generate_gemini_embedding": generate_gemini_embedding,
        "MT5Client": MT5Client,
        "compress_tool_payload": compress_tool_payload,
        "get_data_feed_circuit_breaker": get_data_feed_circuit_breaker,
        "CryptoOrderbookDepth": CryptoOrderbookDepth,
        "SovereignYieldSpreads": SovereignYieldSpreads,
        "GoldPhysicalRadar": GoldPhysicalRadar,
        "get_brent_price": get_brent_price,
        "CostTracker": CostTracker,
        "QuantizedThinkingAllocator": QuantizedThinkingAllocator,
        "build_tiered_prompt": build_tiered_prompt,
        "clamp_thinking_budget_to_answer_room": clamp_thinking_budget_to_answer_room,
        "ClaudeRateLimiter": ClaudeRateLimiter,
    }
