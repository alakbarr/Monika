# ==============================================================================
# File: bootstrap.py
# Description: Unified Application Composition Root & ServiceContainer Bootstrapper
# ==============================================================================

"""
Composition Root & Process Bootstrap for Monika.
Wires runtime network hardening, canonical ServiceContainer ports,
and domain/infrastructure port bindings cleanly without global singleton leaks.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from monika.application._bootstrap_runtime_hooks import (
    _LAZY_SYMBOL_HOOK_SPECS,
    register_bootstrap_runtime_hooks,
)
from monika.application.bootstrap_resolvers import (
    _INTERFACE_OVERRIDES_BUILDER,
    _UNSET,
    _build_position_sizer,
    _ensure_bootstrap_settings,
    _settings_compatible_with_container,
    get_registered_interface_overrides,
    register_interface_overrides_builder,
    resolve_execution_environment,
    resolve_shared_execution_service,
    resolve_shared_position_sizer,
    resolve_shared_risk_gate,
)
from monika.application.bootstrap_runtime_net import (
    BootstrapRuntime,
    _install_console_guards,
    _install_happy_eyeballs,
    clear_kill_switch_and_estop,
    default_is_kill_switch_active,
    race_dual_stack_socket,
)

from monika.core.container import (
    register_port_initializer,
    register_runtime_hook,
    resolve_port as resolve_port,
)

logger = logging.getLogger("TradingAgent.Bootstrap")


def get_infra_runtime_bindings() -> dict[str, Any]:
    """Lazily import and resolve concrete infrastructure runtime bindings."""
    from monika.infrastructure.di_registry import get_infra_runtime_bindings as _impl

    return _impl()


def register_canonical_infrastructure_ports(container: Any) -> None:
    """Lazily import and register canonical infrastructure ports into `container`."""
    from monika.infrastructure.di_registry import register_canonical_infrastructure_ports as _impl

    _impl(container)


def bootstrap_runtime() -> None:
    """One-shot idempotent runtime bootstrapper."""
    _register_container_hooks()
    if BootstrapRuntime.is_initialized():
        return

    _install_console_guards()
    _install_happy_eyeballs()

    try:
        from monika.core.config.profile_applicator import ProfileApplicator
        from monika.domain.indicators.alpha_zoo.registry import FactorRegistry
        from monika.infrastructure.adapters.auth_mcp_adapter import FileAlphaCatalogAdapter
        from monika.infrastructure.auth import detect_subscription_provider_flags

        ProfileApplicator.register_credential_probe(detect_subscription_provider_flags)
        FactorRegistry.configure_catalog_port(FileAlphaCatalogAdapter())
    except Exception as exc:
        logger.warning("Bootstrap optional probe/alpha wiring failed: %s", exc)

    BootstrapRuntime.set_initialized(True)
    logger.debug("Runtime bootstrap initialized: UTF-8 hardened, RFC 8305 Happy Eyeballs active.")


install_bootstrap_hardening = bootstrap_runtime


def _sync_broker_registry(
    cfg: dict[str, Any],
    *,
    dry_run: bool = False,
    adapter: Any = None,
) -> Any:
    """Connect BrokerAdapterRegistry to application container settings and active adapter."""
    from monika.application.execution.broker_registry import BrokerAdapterRegistry, _register_builtins
    from monika.core.config.settings import resolve_execution_adapter_type
    from monika.infrastructure.brokers.broker_factory import create_broker_adapter_from_settings

    if not BrokerAdapterRegistry.list_registered():
        _register_builtins()

    raw_type = resolve_execution_adapter_type(cfg if isinstance(cfg, dict) else {}, default="")
    resolved = adapter if adapter is not None else create_broker_adapter_from_settings(cfg)
    if resolved is None and raw_type and raw_type not in ("live", "mt5", "mt5_live"):
        resolved = BrokerAdapterRegistry.get(raw_type)
    if resolved is not None and raw_type:
        BrokerAdapterRegistry.register(raw_type, resolved)
    active_key = raw_type if raw_type else ("simulated" if dry_run else "mt5_live")
    if active_key in BrokerAdapterRegistry.list_registered():
        BrokerAdapterRegistry.set_active(active_key)
    return resolved


def _build_risk_gate(
    c: Any,
    *,
    data_provider: Any = None,
    position_sizer: Any = None,
    flash_crash_detector: Any = _UNSET,
) -> Any:
    from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
    from monika.domain.ports import RiskCollaborators, get_default_audit_ledger
    from monika.domain.risk.risk_gate import RiskGate
    from monika.domain.risk.risk_rule_plugin import ModularRiskRegistry
    from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository

    rg_settings = c.get("settings", {})
    mt5_cli = c.get("mt5_client")
    resolved_provider = data_provider if data_provider is not None else c.get("risk_repository")
    if resolved_provider is None:
        resolved_provider = SqlAlchemyRiskRepository(settings=rg_settings)
        c.register_instance("risk_repository", resolved_provider)

    if flash_crash_detector is _UNSET:
        fc_det = c.get("flash_crash_detector")
        if fc_det is None:
            fc_det = FlashCrashDetector(settings=rg_settings, mt5_client=mt5_cli)
            c.register_instance("flash_crash_detector", fc_det)
    else:
        fc_det = flash_crash_detector

    resolved_sizer = position_sizer if position_sizer is not None else c.get("position_sizer")
    if resolved_sizer is None:
        resolved_sizer = _build_position_sizer(c)
        c.register_instance("position_sizer", resolved_sizer)

    collaborators = RiskCollaborators(
        data_provider=resolved_provider,
        broker_client=mt5_cli,
        audit_ledger=get_default_audit_ledger(),
    )
    return RiskGate(
        settings=rg_settings,
        mt5_client=mt5_cli,
        flash_crash_detector=fc_det,
        data_provider=resolved_provider,
        modular_risk_registry=ModularRiskRegistry.get_instance(),
        collaborators=collaborators,
        is_kill_switch_active=default_is_kill_switch_active,
        clear_kill_switch_callback=clear_kill_switch_and_estop,
        position_sizer=resolved_sizer,
    )


def build_application_container(
    settings: Optional[dict[str, Any]] = None,
    overrides: Optional[dict[str, Any]] = None,
) -> Any:
    """Build and configure the canonical ServiceContainer for Monika."""
    from monika.application.agent.task_registry import TaskRegistry
    from monika.application.execution.broker_registry import BrokerAdapterRegistry
    from monika.application.execution.execution_service import ExecutionService
    from monika.application.plugins.engine.engine import PluginEngine
    from monika.application.plugins.engine.hooks import HookDispatcher
    from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
    from monika.core.config.config_manager import ConfigManager
    from monika.core.container import ServiceContainer, get_container
    from monika.core.primitives.event_bus import get_event_bus
    from monika.core.telemetry.activity_logger import ActivityLogger
    from monika.domain.market.playbook_screener import PlaybookRegistry
    from monika.domain.risk.approval_hub import ApprovalHub, configure_mandate_secret
    from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

    bindings = get_infra_runtime_bindings()
    container = get_container()

    if settings is None:
        from monika.core.config.settings import load_all_config

        cfg = load_all_config()
    else:
        cfg = settings

    container.register("settings", cfg)

    mandate_sec = os.getenv("MONIKA_MANDATE_SECRET", "").strip() or None
    prev_mandate_sec = os.getenv("MONIKA_MANDATE_PREVIOUS_SECRET", "").strip() or None
    if mandate_sec is not None or prev_mandate_sec is not None:
        configure_mandate_secret(mandate_sec, previous_secret=prev_mandate_sec)

    llm_cfg = cfg.get("llm") if isinstance(cfg, dict) else None
    if isinstance(llm_cfg, dict):
        try:
            from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter

            GeminiRateLimiter.configure_from_settings(cfg)
        except Exception as grl_err:
            logger.debug(f"Gemini rate limiter configuration skipped: {grl_err}")
        cp_cfg = llm_cfg.get("credential_pool")
        if isinstance(cp_cfg, dict):
            try:
                from monika.infrastructure.credentials.credential_pool import get_credential_pool

                pool = get_credential_pool()
                if "base_cooldown_seconds" in cp_cfg:
                    pool.base_cooldown_seconds = float(cp_cfg["base_cooldown_seconds"])
                if "max_cooldown_seconds" in cp_cfg:
                    pool.max_cooldown_seconds = float(cp_cfg["max_cooldown_seconds"])
            except Exception as cp_err:
                logger.debug(f"Credential pool configuration skipped: {cp_err}")

    container.register_factory("event_bus", lambda c: get_event_bus())
    container.register_factory("activity_logger", lambda c: ActivityLogger.get_instance())
    container.register_factory(
        "task_registry",
        lambda c: TaskRegistry.get_instance(shutdown_event=c.get("shutdown_event", None)),
    )

    register_canonical_ports_in_container(container)

    mt5_cls = bindings["MT5Client"]
    risk_repo_cls = bindings["SqlAlchemyRiskRepository"]
    playbook_repo_cls = bindings["PlaybookCatalogRepository"]

    container.register_factory("mt5_client", lambda c: mt5_cls.get_instance(settings=c.get("settings", {})))
    initial_dry_run = bool((overrides or {}).get("dry_run", resolve_paper_trading_enabled(cfg)))
    container.register("dry_run", initial_dry_run)

    container.register_instance("broker_registry", BrokerAdapterRegistry)
    _sync_broker_registry(cfg, dry_run=initial_dry_run)
    container.register_factory(
        "broker_adapter",
        lambda c: _sync_broker_registry(c.get("settings", {}), dry_run=bool(c.get("dry_run", False))),
    )
    container.register_factory("risk_repository", lambda c: risk_repo_cls(settings=c.get("settings", {})))
    container.register_factory(
        "flash_crash_detector",
        lambda c: FlashCrashDetector(settings=c.get("settings", {}), mt5_client=c.get("mt5_client")),
    )
    container.register_factory("position_sizer", _build_position_sizer)
    container.register_factory("risk_gate", _build_risk_gate)
    container.register_factory("playbook_repository", lambda c: playbook_repo_cls())
    PlaybookRegistry.register_default_repository_factory(lambda: playbook_repo_cls())
    PlaybookRegistry.set_repository(playbook_repo_cls())

    def _build_execution_service(c: ServiceContainer) -> ExecutionService:
        return ExecutionService(
            settings=c.get("settings", {}),
            mt5_client=c.get("mt5_client"),
            risk_gate=c.get("risk_gate"),
            broker_adapter=c.get("broker_adapter"),
            dry_run=bool(c.get("dry_run", False)),
            position_sizer=c.get("position_sizer"),
        )

    container.register_factory("execution_service", _build_execution_service)

    from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard
    from monika.infrastructure.credentials.credential_pool import CredentialPool

    container.register_factory("config_manager", lambda c: ConfigManager.get_instance())
    container.register_factory("approval_hub", lambda c: ApprovalHub.get_instance())
    container.register_factory("idempotency_guard", lambda c: IdempotencyGuard.get_instance())
    container.register_factory("credential_pool", lambda c: CredentialPool.get_instance())
    container.register_factory(
        "plugin_manager", lambda c: c.resolve_singleton("singleton:plugin_manager", HookDispatcher)
    )
    container.register_factory(
        "plugin_engine",
        lambda c: PluginEngine(container=c, event_bus=c.get("event_bus"), task_registry=c.get("task_registry")),
    )

    ensure_risk_ports_registered(cfg)
    if overrides:
        for k, v in overrides.items():
            container.register(k, v)
    return container


def _on_bar_closed_snapshot(event: Any) -> None:
    """Update MarketSnapshotService when MarketData emits BarClosedEvent."""
    from monika.application.services.market_snapshot_service import MarketSnapshotService

    MarketSnapshotService.get_instance().set_snapshot(
        symbol=event.symbol,
        timeframe=event.timeframe,
        timestamp=event.timestamp,
        open_=event.open,
        high=event.high,
        low=event.low,
        close=event.close,
        volume=event.volume,
    )


def ensure_infra_ports_registered(settings: dict | None = None) -> None:
    """Wire domain ports for infrastructure/llm, providers, and mcp idempotently."""
    try:
        from monika.application.agent.harness.context_compressor import ContextCompressor
        from monika.application.agent.harness.pseudo_tool_parser import extract_pseudo_tool_calls
        from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
        from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
        from monika.application.analysis.tools.mcp_bridge import register_bridged_mcp_tools
        from monika.application.analysis.tools.tool_guardrails import ToolGuardrailController
        from monika.application.analysis.tools.unified_registry import unified_tool_registry
        from monika.core.container import get_container
        from monika.domain.execution.order_creator import OrderCreator
        from monika.domain.ports import (
            QuantIntelHandlers,
            register_context_fact_extractor,
            register_llm_plugin_hook_emitter,
            register_mcp_bridge_registrar,
            register_mcp_quant_intel_handlers,
            register_mcp_tool_guardrail_factory,
            register_mcp_tool_registry,
            register_prompt_role_compiler,
            register_prompt_section_formatter,
            register_pseudo_tool_parser,
        )
        from monika.domain.ports.analysis_repository import register_analysis_data_port_factory
        from monika.domain.ports.backtest_port import register_backtest_data_port_factory
        from monika.domain.ports.benchmark_repository import register_benchmark_repository_port_factory
        from monika.domain.ports.macro_data_port import register_macro_data_port_factory
        from monika.domain.ports.memory_store_port import register_memory_store_port_factory
        from monika.domain.ports.notifier import register_notifier_factory
        from monika.domain.ports.runtime_ports import (
            register_cache_breakpoint_padder,
            register_check_db_connectivity_fn,
            register_compile_system_prompt_capacity_fn,
            register_create_client_factory,
            register_db_session_scope_factory,
            register_embedding_fn,
            register_ensure_tables_fn,
            register_execution_runtime_ports,
            register_extended_prompt_and_db_ports,
            register_json_extractor,
            register_llm_client_factory,
            register_mt5_client_factory,
            register_prefetch_and_stage_ports,
            register_prompt_ports,
            register_provider_capability_ports,
            register_safe_commit_fn,
            register_stage_extra_ports,
            register_strip_cache_anchor_fn,
            register_structured_fallback_runner,
            register_timesfm_engine_factory,
            register_validated_json_repair,
        )

        b = get_infra_runtime_bindings()
        b["BaseLLMClient"].register_agent_harness_factory(UnifiedAgentLoop)
        register_pseudo_tool_parser(extract_pseudo_tool_calls)

        async def _emit_llm_plugin_hook(hook_name: str, **payload: Any) -> None:
            from monika.application.plugins.engine.engine import get_plugin_engine

            engine = get_plugin_engine()
            if engine:
                await engine.emit_hook(hook_name, **payload)

        def _format_prompt_sections(sys_text: str, ctx_info: dict[str, Any]) -> str:
            from monika.application.analysis.prompt.prompt_section_registry import get_prompt_section_registry

            return get_prompt_section_registry().format_full_prompt(sys_text, ctx_info)

        def _extract_context_facts(msgs: list[dict[str, Any]], profile: str) -> list[str]:
            return ContextCompressor(domain_profile=profile)._extract_deterministic_facts(msgs, domain_profile=profile)

        register_llm_plugin_hook_emitter(_emit_llm_plugin_hook)
        register_prompt_section_formatter(_format_prompt_sections)
        register_context_fact_extractor(_extract_context_facts)
        register_prompt_role_compiler(PromptCompiler.compile_role_system_prompt)
        register_mcp_bridge_registrar(register_bridged_mcp_tools)
        register_mcp_tool_registry(unified_tool_registry)
        register_mcp_tool_guardrail_factory(lambda s=None: ToolGuardrailController(settings=s or {}))

        get_sess = b["get_session"]

        async def _mcp_get_macro_regime(cfg: dict[str, Any]) -> dict[str, Any]:
            from monika.application.analysis.memory.layered_memory import LayeredMemoryManager

            async with get_sess() as session:
                mgr = LayeredMemoryManager(cfg)
                return {"regime": await mgr._detect_regime(session), "core_summary": await mgr.get_core_memory(session)}

        async def _mcp_get_economic_calendar(safe_args: dict[str, Any]) -> Any:
            from monika.application.analysis.tools.handlers.macro_tools import handle_get_economic_calendar

            async with get_sess() as session:
                return await handle_get_economic_calendar(safe_args, session=session)

        async def _mcp_list_playbooks() -> Any:
            from monika.application.analysis.tools.handlers.skills_tools import handle_skills_list

            return await handle_skills_list()

        async def _mcp_get_playbook(name: str) -> Any:
            from monika.application.analysis.tools.handlers.skills_tools import handle_skill_view

            return await handle_skill_view({"skill_name": name})

        register_mcp_quant_intel_handlers(
            QuantIntelHandlers(
                get_macro_regime=_mcp_get_macro_regime,
                get_economic_calendar=_mcp_get_economic_calendar,
                list_playbooks=_mcp_list_playbooks,
                get_playbook=_mcp_get_playbook,
            )
        )

        register_analysis_data_port_factory(
            lambda sess=None: b["SqlAlchemyAnalysisDataRepository"](sess) if sess is not None else None
        )
        register_backtest_data_port_factory(
            lambda sess=None: b["SqlAlchemyBacktestDataRepository"](sess) if sess is not None else None
        )
        register_benchmark_repository_port_factory(
            lambda sess=None: b["SqlAlchemyBenchmarkRepository"](sess) if sess is not None else None
        )
        register_macro_data_port_factory(
            lambda sess=None: b["SqlAlchemyMacroDataRepository"](sess) if sess is not None else None
        )
        register_memory_store_port_factory(
            lambda sess=None: b["SqlAlchemyMemoryStoreRepository"](sess) if sess is not None else None
        )
        register_notifier_factory(b["get_notifier"])
        register_llm_client_factory(b["get_client_for_task"])
        register_create_client_factory(b["create_client"])
        register_timesfm_engine_factory(lambda: b["TimesFMEngine"])
        register_cache_breakpoint_padder(b["CacheBreakpointManager"].pad_system_prompt_to_threshold)
        register_json_extractor(b["extract_and_parse_json"])
        register_structured_fallback_runner(b["invoke_structured_or_freetext"])
        register_validated_json_repair(b["invoke_validated_json_with_repair"])
        register_db_session_scope_factory(get_sess)
        register_safe_commit_fn(b["safe_commit"])
        register_ensure_tables_fn(b["ensure_db_tables"])
        register_check_db_connectivity_fn(b["check_db_connectivity"])
        register_provider_capability_ports(
            get_capabilities=b["get_model_capabilities"],
            validate_headroom=b["validate_role_token_headroom"],
            resolve_max_tokens=b["resolve_effective_max_tokens"],
            make_role_config=b["make_role_config"],
            get_candidates=b["get_candidate_models"],
            get_tiers=b["get_tier_models"],
            get_matrix=b["get_router_matrix"],
        )
        compressor_cls = b["PromptBundleCompressor"]
        register_prompt_ports(
            execution_discipline=b["get_universal_execution_discipline"],
            estimate_tokens=b["estimate_tokens"],
            compress_bundle=lambda *a, **kw: compressor_cls().compress_stage1_bundle(*a, **kw),
            compressor_factory=compressor_cls,
            resolve_tier=b["resolve_prompt_capacity_tier"],
            filter_tools=b["filter_tool_schemas_for_capacity"],
        )
        register_execution_runtime_ports(
            event_store_factory=lambda: b["TradingEventStore"],
            order_request_factory=b["OrderRequest"],
            simulated_broker_factory=b["SimulatedBrokerAdapter"],
            pip_size_fn=b["_get_pip_size"],
        )
        register_extended_prompt_and_db_ports(
            truncate_to_budget_fn=b["truncate_to_budget"],
            model_discipline_fn=b["get_model_discipline"],
            tiered_system_prompt_cls=b["TieredSystemPrompt"],
            instruction_budgeter_cls=b["InstructionBudgeter"],
            adaptive_thinking_allocator_cls=b["PerSymbolAdaptiveThinkingAllocator"],
            cache_breakpoint_manager_cls=b["CacheBreakpointManager"],
            read_session_scope_factory=b["get_read_session"],
            write_session_scope_factory=b["get_write_session"],
            harness_experience_repo_factory=b["HarnessExperienceRepository"],
        )
        register_compile_system_prompt_capacity_fn(b["compile_system_prompt_for_capacity"])
        register_strip_cache_anchor_fn(b["strip_cache_anchor_padding"])
        register_embedding_fn(b["generate_gemini_embedding"])
        register_mt5_client_factory(b["MT5Client"])
        register_prefetch_and_stage_ports(
            compress_tool_payload_fn=b["compress_tool_payload"],
            data_feed_breaker_fn=b["get_data_feed_circuit_breaker"],
            resolve_task_client_fn=b["resolve_task_client_or_fallback"],
            crypto_orderbook_fn=b["CryptoOrderbookDepth"].fetch_snapshot,
            sovereign_spreads_fn=b["SovereignYieldSpreads"].get_spreads,
            gold_radar_fn=b["GoldPhysicalRadar"].fetch_radar,
            brent_price_fn=b["get_brent_price"],
            cost_tracker_cls=b["CostTracker"],
            quantized_allocator_cls=b["QuantizedThinkingAllocator"],
            build_tiered_prompt_fn=b["build_tiered_prompt"],
        )
        register_stage_extra_ports(
            clamp_thinking_fn=b["clamp_thinking_budget_to_answer_room"],
            claude_rate_limiter_cls=b["ClaudeRateLimiter"],
        )
        OrderCreator.set_order_class(b["Order"])
        register_canonical_ports_in_container(get_container())
    except Exception as e:
        logger.critical(f"Fatal error wiring domain infra/MCP ports at bootstrap (fail-closed): {e}")
        raise


def register_canonical_ports_in_container(container: Any) -> None:
    """Wire all strongly-typed Canonical Domain Ports into `ServiceContainer`."""
    register_canonical_infrastructure_ports(container)


def ensure_risk_ports_registered(settings: dict | None = None) -> None:
    """Wire domain risk, infra, and MCP ports with application and infrastructure providers idempotently."""
    ensure_infra_ports_registered(settings)
    try:
        from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.application.analysis.calculators.adaptive_policy import AdaptiveRiskPolicy
        from monika.application.analysis.calculators.copula_tail_risk import fit_clayton_copula
        from monika.application.analysis.calculators.evt_tail_calculator import fit_evt_peaks_over_threshold
        from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime
        from monika.application.analysis.calculators.timesfm_alpha import TimesFMAlphaCalculator
        from monika.application.analysis.calculators.unified_threshold_calculator import (
            compute_unified_confluence_threshold,
        )
        from monika.application.analysis.strategies.evidence_store import EvidenceStore
        from monika.application.analysis.strategies.registry import StrategyRegistry
        from monika.application.execution.broker_registry import get_broker
        from monika.application.plugins.engine.hooks import PluginHook, get_plugin_manager
        from monika.application.validation.data_validator import validate_data_freshness
        from monika.core.primitives.event_bus import BarClosedEvent, get_event_bus
        from monika.domain.ports import (
            register_adaptive_risk_policy_factory,
            register_audit_ledger,
            register_broker_client_factory,
            register_copula_tail_risk_fitter,
            register_data_freshness_validator,
            register_event_publisher,
            register_evidence_store_factory,
            register_evt_tail_calculator,
            register_notifier,
            register_pattern_similarity_repository,
            register_playbook_catalog_repository,
            register_regime_classifier,
            register_risk_data_provider_factory,
            register_risk_hook_emitter,
            register_session_factory,
            register_strategy_factor_family_resolver,
            register_suspended_symbols_provider,
            register_timesfm_alpha_calculator,
            register_unified_threshold_calculator,
        )

        b = get_infra_runtime_bindings()
        register_audit_ledger(lambda: b["CryptographicAuditLedger"]())
        register_risk_data_provider_factory(
            lambda session=None, settings=None: b["SqlAlchemyRiskRepository"](session=session, settings=settings)
        )
        register_regime_classifier(classify_market_regime)
        register_timesfm_alpha_calculator(TimesFMAlphaCalculator)
        register_evt_tail_calculator(fit_evt_peaks_over_threshold)
        register_adaptive_risk_policy_factory(lambda settings=None: AdaptiveRiskPolicy(settings=settings or {}))
        register_unified_threshold_calculator(compute_unified_confluence_threshold)
        register_evidence_store_factory(lambda: EvidenceStore())
        register_copula_tail_risk_fitter(fit_clayton_copula)

        def _resolve_family(strat_id: str | None) -> str:
            cls = StrategyRegistry.get_strategy(strat_id) if strat_id else None
            return str(getattr(cls, "factor_family", "trend")) if cls else "trend"

        register_strategy_factor_family_resolver(_resolve_family)
        register_broker_client_factory(
            lambda s: get_broker(s.get("broker", {}).get("active_broker", "mt5") if isinstance(s, dict) else "mt5")
        )
        register_suspended_symbols_provider(lambda settings=None: PaperTracker(settings))

        async def _emit_hook(name: str, **kw: Any) -> None:
            hook_enum = getattr(PluginHook, name, None)
            if hook_enum:
                await get_plugin_manager().emit(hook_enum, **kw)

        register_risk_hook_emitter(_emit_hook)
        register_event_publisher(b["TradingEventStore"])
        register_notifier(lambda: b["AgentNotifier"]())
        register_session_factory(b["get_session"])
        register_data_freshness_validator(validate_data_freshness)
        register_pattern_similarity_repository(
            lambda session=None, settings=None: b["SqlAlchemyPatternSimilarityRepository"](
                session=session, settings=settings
            )
        )
        register_playbook_catalog_repository(b["PlaybookCatalogRepository"]())

        bus = get_event_bus()
        bus.unsubscribe(BarClosedEvent, _on_bar_closed_snapshot)
        bus.subscribe(BarClosedEvent, _on_bar_closed_snapshot)
        b["BaseLLMClient"].register_agent_harness_factory(UnifiedAgentLoop)
    except Exception as e:
        logger.critical(f"Fatal error wiring domain risk ports at bootstrap (fail-closed): {e}")
        raise


def bootstrap_application(
    settings: Optional[dict[str, Any]] = None,
    overrides: Optional[dict[str, Any]] = None,
) -> Any:
    """Unified one-shot application composition root."""
    bootstrap_runtime()
    try:
        from monika.application.analysis.strategies import load_all_strategies

        load_all_strategies()
    except Exception as e:
        logger.debug(f"[Bootstrap] Notice loading strategies: {e}")
    try:
        from monika.infrastructure.database.telemetry_sinks import enable_batched_telemetry

        enable_batched_telemetry(flush_interval_seconds=2.0)
    except Exception as e:
        logger.debug(f"[Bootstrap] Notice enabling batched telemetry: {e}")
    return build_application_container(settings=settings, overrides=overrides)


async def preseed_market_state(container: Any) -> None:
    """Pre-seeds OHLCV bars and technical indicators on startup for all universe symbols."""
    settings = container.get("settings", {}) if hasattr(container, "get") else {}
    client = container.get("mt5_client") if hasattr(container, "get") else None
    universe = settings.get("trading", {}).get("asset_universe") or ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
    timeframes = ["M15", "H1", "H4", "D1"]
    if client and hasattr(client, "ensure_connected") and await client.ensure_connected():
        from monika.application.services.technical_indicator_service import TechnicalIndicatorService
        from monika.infrastructure.database.db import get_write_session

        async with get_write_session() as session:
            logger.info(f"[Bootstrap] Pre-seeding OHLCV data for {len(universe)} universe assets...")
            if hasattr(client, "fetch_and_save_all"):
                await client.fetch_and_save_all(session, symbols=universe, timeframes=timeframes, count=200)
            svc = TechnicalIndicatorService(session=session, settings=settings)
            if hasattr(svc, "compute_all_symbols"):
                await svc.compute_all_symbols(symbols=universe, timeframes=timeframes, force=False)
            logger.info("[Bootstrap] Market data pre-seeding completed.")


def _resolve_lazy_runtime_hook(name: str) -> Any:
    """Resolve configured module symbol(s) at call time to avoid eager imports and preserve monkeypatching."""
    import importlib

    mod_path, attr_names = _LAZY_SYMBOL_HOOK_SPECS[name]
    mod = importlib.import_module(mod_path)
    if len(attr_names) == 1:
        return getattr(mod, attr_names[0])
    return tuple(getattr(mod, attr) for attr in attr_names)


def _register_container_hooks() -> None:
    """Expose bootstrap resolvers to `monika.core.container` without upward imports."""
    register_port_initializer(register_canonical_ports_in_container)
    register_runtime_hook("build_risk_gate", _build_risk_gate)
    register_runtime_hook("ensure_infra_ports", ensure_infra_ports_registered)
    register_runtime_hook("ensure_risk_ports", ensure_risk_ports_registered)
    register_runtime_hook("resolve_position_sizer", resolve_shared_position_sizer)
    register_runtime_hook("resolve_risk_gate", resolve_shared_risk_gate)
    register_runtime_hook("resolve_execution_service", resolve_shared_execution_service)
    register_runtime_hook("bootstrap_application", bootstrap_application)
    register_bootstrap_runtime_hooks(register_runtime_hook, _resolve_lazy_runtime_hook)


_register_container_hooks()


__all__ = [
    "BootstrapRuntime",
    "_INTERFACE_OVERRIDES_BUILDER",
    "_UNSET",
    "_build_position_sizer",
    "_ensure_bootstrap_settings",
    "_install_console_guards",
    "_install_happy_eyeballs",
    "_settings_compatible_with_container",
    "bootstrap_application",
    "bootstrap_runtime",
    "build_application_container",
    "clear_kill_switch_and_estop",
    "default_is_kill_switch_active",
    "ensure_infra_ports_registered",
    "ensure_risk_ports_registered",
    "get_registered_interface_overrides",
    "install_bootstrap_hardening",
    "preseed_market_state",
    "race_dual_stack_socket",
    "register_canonical_ports_in_container",
    "register_interface_overrides_builder",
    "resolve_execution_environment",
    "resolve_port",
    "resolve_shared_execution_service",
    "resolve_shared_position_sizer",
    "resolve_shared_risk_gate",
]
