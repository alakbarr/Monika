# ==============================================================================
# File: infrastructure/di_registry.py
# ==============================================================================

"""
Canonical Infrastructure Port & Binding Registry for Monika.
Collects infrastructure adapters, SQLAlchemy repositories, LLM helpers, and
broker bindings so application/bootstrap.py remains a concise composition root.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("TradingAgent.Infrastructure.DIRegistry")


def register_canonical_infrastructure_ports(container: Any) -> None:
    """Wire all canonical repository stores and infrastructure adapter ports into `ServiceContainer`."""
    from monika.domain.indicators.alpha_zoo.registry import FactorRegistry
    from monika.infrastructure.adapters import (
        InfrastructureAuthMcpAdapter,
        InfrastructureBrokerGatewayAdapter,
        InfrastructureLlmRuntimeAdapter,
        InfrastructureMarketDataFeedAdapter,
        InfrastructureModelProviderAdapter,
        InfrastructureNotificationAdapter,
        InfrastructureSandboxStorageAdapter,
        SqlAlchemyPersistenceAdapter,
        SqlAlchemyUnitOfWorkFactory,
    )
    from monika.infrastructure.adapters.agent_chat_runtime_adapter import InfrastructureAgentChatRuntimeAdapter
    from monika.infrastructure.adapters.agent_runtime_ops_adapter import InfrastructureAgentRuntimeOpsAdapter
    from monika.infrastructure.adapters.diagnostics_runtime_adapter import InfrastructureDiagnosticsRuntimeAdapter
    from monika.infrastructure.adapters.graph_runtime_adapter import InfrastructureGraphRuntimeAdapter
    from monika.infrastructure.adapters.scheduler_ingestion_adapter import InfrastructureSchedulerIngestionAdapter
    from monika.infrastructure.adapters.tool_market_runtime_adapter import InfrastructureToolMarketRuntimeAdapter
    from monika.infrastructure.adapters.tool_runtime_adapter import InfrastructureToolRuntimeAdapter
    from monika.infrastructure.adapters.tool_submission_runtime_adapter import (
        InfrastructureToolSubmissionRuntimeAdapter,
    )
    from monika.infrastructure.adapters.tool_trade_intel_runtime_adapter import (
        InfrastructureToolTradeIntelRuntimeAdapter,
    )
    from monika.infrastructure.database.repositories.agent_chat_repository import SqlAlchemyAgentChatRepository
    from monika.infrastructure.database.repositories.agent_runtime_repository import SqlAlchemyAgentRuntimeRepository
    from monika.infrastructure.database.repositories.analytics_query_repository import (
        SqlAlchemyAnalyticsQueryRepository,
    )
    from monika.infrastructure.database.repositories.calibration_validation_repository import (
        SqlAlchemyCalibrationValidationRepository,
    )
    from monika.infrastructure.database.repositories.execution_order_store_repository import (
        SqlAlchemyExecutionOrderStoreRepository,
    )
    from monika.infrastructure.database.repositories.execution_sync_store_repository import (
        SqlAlchemyExecutionSyncStoreRepository,
    )
    from monika.infrastructure.database.repositories.graph_repository import SqlAlchemyGraphRepository
    from monika.infrastructure.database.repositories.market_structure_repository import (
        SqlAlchemyMarketStructureRepository,
    )
    from monika.infrastructure.database.repositories.orchestrator_repository import SqlAlchemyOrchestratorRepository
    from monika.infrastructure.database.repositories.paper_tracker_repository import SqlAlchemyPaperTrackerRepository
    from monika.infrastructure.database.repositories.protocol_repository import SqlAlchemyProtocolRepository
    from monika.infrastructure.database.repositories.scheduler_cycle_repository import (
        SqlAlchemySchedulerCycleRepository,
    )
    from monika.infrastructure.database.repositories.scheduler_market_repository import (
        SqlAlchemySchedulerMarketRepository,
    )
    from monika.infrastructure.database.repositories.scheduler_research_repository import (
        SqlAlchemySchedulerResearchRepository,
    )
    from monika.infrastructure.database.repositories.scheduler_risk_repository import SqlAlchemySchedulerRiskRepository
    from monika.infrastructure.database.repositories.scheduler_trade_repository import (
        SqlAlchemySchedulerTradeRepository,
    )
    from monika.infrastructure.database.repositories.scheduler_trigger_repository import (
        SqlAlchemySchedulerTriggerRepository,
    )
    from monika.infrastructure.database.repositories.service_benchmark_store_repository import (
        SqlAlchemyServiceBenchmarkStoreRepository,
    )
    from monika.infrastructure.database.repositories.service_cli_store_repository import (
        SqlAlchemyServiceCliStoreRepository,
    )
    from monika.infrastructure.database.repositories.service_dashboard_intel_repository import (
        SqlAlchemyServiceDashboardIntelRepository,
    )
    from monika.infrastructure.database.repositories.service_dashboard_query_repository import (
        SqlAlchemyServiceDashboardQueryRepository,
    )
    from monika.infrastructure.database.repositories.service_dashboard_trading_repository import (
        SqlAlchemyServiceDashboardTradingRepository,
    )
    from monika.infrastructure.database.repositories.service_market_store_repository import (
        SqlAlchemyServiceMarketStoreRepository,
    )
    from monika.infrastructure.database.repositories.service_operator_store_repository import (
        SqlAlchemyServiceOperatorStoreRepository,
    )
    from monika.infrastructure.database.repositories.service_telegram_query_repository import (
        SqlAlchemyServiceTelegramQueryRepository,
    )
    from monika.infrastructure.database.repositories.service_trading_store_repository import (
        SqlAlchemyServiceTradingStoreRepository,
    )
    from monika.infrastructure.database.repositories.technical_indicator_repository import (
        SqlAlchemyTechnicalIndicatorRepository,
    )
    from monika.infrastructure.database.repositories.token_audit_repository import SqlAlchemyTokenAuditRepository
    from monika.infrastructure.database.repositories.tool_market_repository import SqlAlchemyToolMarketRepository
    from monika.infrastructure.database.repositories.tool_submission_repository import (
        SqlAlchemyToolSubmissionRepository,
    )
    from monika.infrastructure.database.repositories.tool_trade_intel_repository import (
        SqlAlchemyToolTradeIntelRepository,
    )
    from monika.infrastructure.database.repositories.unit_of_work import SqlAlchemyUnitOfWork

    container.register_factory("unit_of_work", lambda c: SqlAlchemyUnitOfWork())
    container.register_factory("uow_factory", lambda c: SqlAlchemyUnitOfWorkFactory())
    container.register_factory("persistence_port", lambda c: SqlAlchemyPersistenceAdapter())
    container.register_factory("broker_gateway_port", lambda c: InfrastructureBrokerGatewayAdapter())
    container.register_factory("market_data_feed_port", lambda c: InfrastructureMarketDataFeedAdapter())
    container.register_factory("notification_port", lambda c: InfrastructureNotificationAdapter())
    container.register_factory("model_provider_port", lambda c: InfrastructureModelProviderAdapter())
    container.register_factory("llm_runtime_port", lambda c: InfrastructureLlmRuntimeAdapter())
    container.register_factory("sandbox_storage_port", lambda c: InfrastructureSandboxStorageAdapter())
    container.register_factory("auth_mcp_port", lambda c: InfrastructureAuthMcpAdapter())
    container.register_factory("alpha_catalog_port", lambda c: c.get("auth_mcp_port").alpha_catalog)
    FactorRegistry.configure_catalog_port(InfrastructureAuthMcpAdapter().alpha_catalog)

    factory_map: dict[str, Any] = {
        "market_structure_store": SqlAlchemyMarketStructureRepository,
        "technical_indicator_store": SqlAlchemyTechnicalIndicatorRepository,
        "token_audit_store": SqlAlchemyTokenAuditRepository,
        "analytics_query_store": SqlAlchemyAnalyticsQueryRepository,
        "paper_tracker_store": SqlAlchemyPaperTrackerRepository,
        "execution_order_store": SqlAlchemyExecutionOrderStoreRepository,
        "execution_sync_store": SqlAlchemyExecutionSyncStoreRepository,
        "service_market_store": SqlAlchemyServiceMarketStoreRepository,
        "service_benchmark_store": SqlAlchemyServiceBenchmarkStoreRepository,
        "service_operator_store": SqlAlchemyServiceOperatorStoreRepository,
        "service_cli_store": SqlAlchemyServiceCliStoreRepository,
        "service_dashboard_query_store": SqlAlchemyServiceDashboardQueryRepository,
        "service_dashboard_intel_store": SqlAlchemyServiceDashboardIntelRepository,
        "service_dashboard_trading_store": SqlAlchemyServiceDashboardTradingRepository,
        "service_trading_store": SqlAlchemyServiceTradingStoreRepository,
        "service_telegram_query_store": SqlAlchemyServiceTelegramQueryRepository,
        "protocol_store": SqlAlchemyProtocolRepository,
        "orchestrator_store": SqlAlchemyOrchestratorRepository,
        "scheduler_research_store": SqlAlchemySchedulerResearchRepository,
        "scheduler_market_store": SqlAlchemySchedulerMarketRepository,
        "scheduler_ingestion_port": InfrastructureSchedulerIngestionAdapter,
        "scheduler_risk_store": SqlAlchemySchedulerRiskRepository,
        "scheduler_trade_store": SqlAlchemySchedulerTradeRepository,
        "scheduler_trigger_store": SqlAlchemySchedulerTriggerRepository,
        "scheduler_cycle_store": SqlAlchemySchedulerCycleRepository,
        "tool_runtime_port": InfrastructureToolRuntimeAdapter,
        "tool_submission_store": SqlAlchemyToolSubmissionRepository,
        "tool_submission_runtime_port": InfrastructureToolSubmissionRuntimeAdapter,
        "tool_market_store": SqlAlchemyToolMarketRepository,
        "tool_market_runtime_port": InfrastructureToolMarketRuntimeAdapter,
        "tool_trade_intel_store": SqlAlchemyToolTradeIntelRepository,
        "tool_trade_intel_runtime_port": InfrastructureToolTradeIntelRuntimeAdapter,
        "calibration_validation_store": SqlAlchemyCalibrationValidationRepository,
        "diagnostics_runtime_port": InfrastructureDiagnosticsRuntimeAdapter,
        "agent_runtime_store": SqlAlchemyAgentRuntimeRepository,
        "agent_runtime_ops_port": InfrastructureAgentRuntimeOpsAdapter,
        "agent_chat_store": SqlAlchemyAgentChatRepository,
        "agent_chat_runtime_port": InfrastructureAgentChatRuntimeAdapter,
        "graph_store": SqlAlchemyGraphRepository,
        "graph_runtime_port": InfrastructureGraphRuntimeAdapter,
    }
    for port_name, cls in factory_map.items():
        container.register_factory(port_name, lambda c, target=cls: target())


def get_infra_runtime_bindings() -> dict[str, Any]:
    """Return concrete infrastructure callbacks, adapters, and factories for runtime port wiring."""
    from monika.infrastructure.adapters import SqlAlchemyPersistenceAdapter
    from monika.infrastructure.brokers.broker_adapter import OrderRequest, SimulatedBrokerAdapter, _get_pip_size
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
    from monika.infrastructure.llm.caveman_compressor import compress_tool_payload
    from monika.infrastructure.llm.embedding import generate_gemini_embedding
    from monika.infrastructure.llm.instruction_budgeter import InstructionBudgeter
    from monika.infrastructure.llm.model_discipline import get_model_discipline
    from monika.infrastructure.llm.prompt_compressor import (
        PromptBundleCompressor,
        estimate_tokens,
        truncate_to_budget,
    )
    from monika.infrastructure.llm.prompt_disciplines import get_universal_execution_discipline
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
    from monika.infrastructure.providers.runtime_model_registry import (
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

    maintenance = SqlAlchemyPersistenceAdapter().maintenance

    async def ensure_db_tables() -> None:
        await maintenance.ensure_tables()

    async def check_db_connectivity() -> None:
        status = await maintenance.check_health()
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
