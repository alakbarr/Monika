# ==============================================================================
# File: bootstrap.py
# Description: Institutional Runtime Bootstrap (RFC 8305 Happy Eyeballs & Console Hardening)
# ==============================================================================

"""
Process Bootstrap & Network Hardening for Monika.

Features:
1. Windows UTF-8 console stream hardening & ANSI/VT processing.
2. True RFC 8305 Happy Eyeballs socket connection racer:
   Races IPv4 and IPv6 concurrently with non-blocking selectors and 250ms staggered launch.
   Eliminates 30-60s timeout freezes when IPv6 routes stall/blackhole on Windows networks.
3. Windows console flash guard:
   Stubs platform._syscmd_ver to prevent popup console windows when child workers spawn.
4. Urllib3 connection patcher hook for universal HTTP client acceleration.
"""

import errno
import itertools
import logging
import os
import platform
import selectors
import socket
import sys
import time
from typing import Any, Callable, List, Optional, Tuple, TypeVar

_PortT = TypeVar("_PortT")

logger = logging.getLogger("TradingAgent.Bootstrap")


class BootstrapRuntime:
    """Encapsulates runtime bootstrap state and reset hooks."""

    _initialized: bool = False

    @classmethod
    def is_initialized(cls) -> bool:
        return cls._initialized

    @classmethod
    def set_initialized(cls, val: bool = True) -> None:
        cls._initialized = val

    @classmethod
    def reset(cls) -> None:
        cls._initialized = False


_DEFAULT_TIMEOUT: Any = getattr(socket, "_GLOBAL_DEFAULT_TIMEOUT", object())
_HAPPY_EYEBALLS_DELAY_S = 0.25


def race_dual_stack_socket(
    addr_info: List[Tuple[Any, ...]],
    effective_timeout: float = 15.0,
    source_address: Optional[Tuple[str, int]] = None,
) -> socket.socket:
    """
    True non-blocking RFC 8305 Happy Eyeballs socket connection racer.
    Interleaves IPv6 and IPv4 addresses and launches connection attempts
    with a 250ms stagger. Returns the first socket that connects successfully.
    """
    v4_targets = [ai for ai in addr_info if ai[0] == socket.AF_INET]
    v6_targets = [ai for ai in addr_info if ai[0] == socket.AF_INET6]

    # Interleave: IPv6 first, then IPv4, alternating
    interleaved: List[Tuple[Any, ...]] = []
    for pair in itertools.zip_longest(v6_targets, v4_targets):
        for item in pair:
            if item is not None:
                interleaved.append(item)

    if not interleaved:
        raise OSError("No valid socket targets found.")

    selector = selectors.DefaultSelector()
    in_flight_socks: List[socket.socket] = []
    start_time = time.monotonic()
    deadline = start_time + effective_timeout

    target_idx = 0
    next_launch_time = start_time
    last_err: Optional[Exception] = None

    try:
        while time.monotonic() < deadline and (target_idx < len(interleaved) or in_flight_socks):
            now = time.monotonic()

            # Launch next candidate if interval reached
            if target_idx < len(interleaved) and now >= next_launch_time:
                af, socktype, proto, canonname, sa = interleaved[target_idx]
                target_idx += 1
                next_launch_time = now + _HAPPY_EYEBALLS_DELAY_S

                try:
                    s = socket.socket(af, socktype, proto)
                    if source_address:
                        s.bind(source_address)
                    s.setblocking(False)

                    err = s.connect_ex(sa)
                    if err == 0:
                        # Instant connection (e.g. local or fast loopback)
                        s.setblocking(True)
                        for pending in in_flight_socks:
                            try:
                                pending.close()
                            except Exception:
                                logging.getLogger("monika.suppressed").debug("suppressed")
                        return s
                    elif err in (errno.EINPROGRESS, errno.EWOULDBLOCK, 10035):  # 10035 = WSAEWOULDBLOCK on Windows
                        selector.register(s, selectors.EVENT_WRITE, data=sa)
                        in_flight_socks.append(s)
                    else:
                        s.close()
                except Exception as ex:
                    last_err = ex

            # Wait for any socket to become writable
            timeout_poll = max(
                0.01,
                min(
                    next_launch_time - time.monotonic() if target_idx < len(interleaved) else 0.5,
                    deadline - time.monotonic(),
                ),
            )
            if in_flight_socks:
                events = selector.select(timeout=timeout_poll)
            else:
                time.sleep(timeout_poll)
                events = []

            for key, mask in events:
                sock = key.fileobj
                if not isinstance(sock, socket.socket):
                    continue
                selector.unregister(sock)
                if sock in in_flight_socks:
                    in_flight_socks.remove(sock)

                # Check if connection succeeded
                err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if err == 0:
                    # Winner found!
                    sock.setblocking(True)
                    if effective_timeout is not None:
                        sock.settimeout(effective_timeout)
                    # Close all losers
                    for loser in in_flight_socks:
                        try:
                            selector.unregister(loser)
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
                        try:
                            loser.close()
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
                    return sock
                else:
                    last_err = OSError(err, os.strerror(err) if hasattr(os, "strerror") else f"Socket error {err}")
                    try:
                        sock.close()
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

        if last_err:
            raise last_err
        raise TimeoutError(f"RFC 8305 connection race timed out after {effective_timeout}s.")
    finally:
        selector.close()
        for remaining in in_flight_socks:
            try:
                remaining.close()
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")


_HAPPY_EYEBALLS_INSTALLED = False


def _install_happy_eyeballs() -> None:
    """Install RFC 8305 Dual-Stack Socket Connection Racer into socket.create_connection (idempotent)."""
    global _HAPPY_EYEBALLS_INSTALLED
    if _HAPPY_EYEBALLS_INSTALLED:
        return
    orig_create_connection = socket.create_connection

    def happy_eyeballs_create_connection(
        address,
        timeout=_DEFAULT_TIMEOUT,
        source_address=None,
        *args,
        **kwargs,
    ):
        host, port = address[:2]
        # Skip for numeric IP addresses or localhost
        if host in ("localhost", "127.0.0.1", "::1"):
            return orig_create_connection(address, timeout, source_address, *args, **kwargs)

        try:
            addr_info = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
        except Exception:
            return orig_create_connection(address, timeout, source_address, *args, **kwargs)

        effective_timeout = 60.0 if (timeout is _DEFAULT_TIMEOUT or timeout is None) else float(timeout)

        try:
            return race_dual_stack_socket(addr_info, effective_timeout=effective_timeout, source_address=source_address)
        except OSError:
            raise
        except Exception:
            return orig_create_connection(address, timeout, source_address, *args, **kwargs)

    socket.create_connection = happy_eyeballs_create_connection
    _HAPPY_EYEBALLS_INSTALLED = True


def _install_console_guards() -> None:
    """Harden Windows console and prevent process flashing."""
    if sys.platform != "win32":
        return

    os.environ["PYTHONUTF8"] = "1"
    os.environ["PYTHONIOENCODING"] = "utf-8"

    # Reconfigure streams if supported
    for s_name in ("stdout", "stderr"):
        stream = getattr(sys, s_name, None)
        if stream and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

    # Stub platform._syscmd_ver on Windows to prevent console flashing on subprocess calls
    if hasattr(platform, "_syscmd_ver"):
        try:
            setattr(platform, "_syscmd_ver", lambda *a, **k: ("Windows", "10.0.0", "", ""))
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")


def bootstrap_runtime() -> None:
    """One-shot idempotent runtime bootstrapper."""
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
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")

    BootstrapRuntime.set_initialized(True)
    logger.debug("Runtime bootstrap initialized: UTF-8 hardened, RFC 8305 Happy Eyeballs active.")


# Alias for backward compatibility
install_bootstrap_hardening = bootstrap_runtime


def default_is_kill_switch_active() -> bool:
    from monika.application.agent.estop import is_estop_active
    from monika.core.paths import get_data_dir

    return (get_data_dir() / "kill_switch.flag").exists() or is_estop_active()


def clear_kill_switch_and_estop() -> None:
    from monika.application.agent.estop import disarm_estop
    from monika.core.paths import get_data_dir

    flag_path = get_data_dir() / "kill_switch.flag"
    if flag_path.exists():
        flag_path.unlink(missing_ok=True)
    disarm_estop()


_UNSET = object()


def _settings_compatible_with_container(container: Any, settings: Optional[dict[str, Any]]) -> bool:
    """Return True if caller omitted settings or container holds identical settings."""
    if not settings:
        return True
    if not container.has("settings"):
        return False
    return bool(container.get("settings") == settings)


def _sync_broker_registry(
    cfg: dict[str, Any],
    *,
    dry_run: bool = False,
    adapter: Any = None,
) -> Any:
    """Connect BrokerAdapterRegistry to application container settings and active adapter."""
    from monika.application.execution.broker_registry import BrokerAdapterRegistry, _register_builtins
    from monika.infrastructure.brokers.broker_adapter import create_broker_adapter_from_settings

    if not BrokerAdapterRegistry.list_registered():
        _register_builtins()

    exec_cfg = cfg.get("execution", {}) if isinstance(cfg, dict) else {}
    raw_type = str(exec_cfg.get("adapter_type", "") or "").strip().lower()
    resolved = adapter if adapter is not None else create_broker_adapter_from_settings(cfg)
    if resolved is None and raw_type and raw_type not in ("live", "mt5", "mt5_live"):
        resolved = BrokerAdapterRegistry.get(raw_type)
    if resolved is not None and raw_type:
        BrokerAdapterRegistry.register(raw_type, resolved)
    active_key = raw_type if raw_type else ("simulated" if dry_run else "mt5_live")
    if active_key in BrokerAdapterRegistry.list_registered():
        BrokerAdapterRegistry.set_active(active_key)
    return resolved


def _build_position_sizer(c: Any) -> Any:
    from monika.domain.risk.position_sizing import PositionSizer

    return PositionSizer(settings=c.get("settings", {}), mt5_client=c.get("mt5_client"))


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
    """
    Build and configure the canonical ServiceContainer for Monika.
    Registers domain ports, infrastructure adapters, and application services.
    """
    from monika.core.container import ServiceContainer, get_container

    container = get_container()

    if settings is None:
        from monika.core.config.settings import load_all_config

        cfg = load_all_config()
    else:
        cfg = settings

    container.register("settings", cfg)

    # Configure domain mandate secret without disk/env leakage in domain/
    import os
    from monika.domain.risk.approval_hub import configure_mandate_secret

    mandate_sec = os.getenv("MONIKA_MANDATE_SECRET", "").strip() or None
    prev_mandate_sec = os.getenv("MONIKA_MANDATE_PREVIOUS_SECRET", "").strip() or None
    if mandate_sec is not None or prev_mandate_sec is not None:
        configure_mandate_secret(mandate_sec, previous_secret=prev_mandate_sec)

    # Configure credential pool cooldowns if declared in settings
    llm_cfg = cfg.get("llm") if isinstance(cfg, dict) else None
    if isinstance(llm_cfg, dict):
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

    # Core singletons and factories
    from monika.core.primitives.event_bus import get_event_bus

    container.register_factory("event_bus", lambda c: get_event_bus())

    from monika.core.telemetry.activity_logger import ActivityLogger

    container.register_factory("activity_logger", lambda c: ActivityLogger.get_instance())

    from monika.application.agent.task_registry import TaskRegistry

    container.register_factory(
        "task_registry",
        lambda c: TaskRegistry.get_instance(shutdown_event=c.get("shutdown_event", None)),
    )

    # Infrastructure ports & adapters — 8 Canonical Domain Ports wired in ServiceContainer (PR R3.1)
    register_canonical_ports_in_container(container)

    from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled
    from monika.infrastructure.brokers.mt5.client import MT5Client

    container.register_factory("mt5_client", lambda c: MT5Client(settings=c.get("settings", {})))
    initial_dry_run = bool((overrides or {}).get("dry_run", resolve_paper_trading_enabled(cfg)))
    container.register("dry_run", initial_dry_run)

    from monika.application.execution.broker_registry import BrokerAdapterRegistry

    container.register_instance("broker_registry", BrokerAdapterRegistry)
    _sync_broker_registry(cfg, dry_run=initial_dry_run)

    container.register_factory(
        "broker_adapter",
        lambda c: _sync_broker_registry(
            c.get("settings", {}),
            dry_run=bool(c.get("dry_run", False)),
        ),
    )

    from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository

    container.register_factory(
        "risk_repository",
        lambda c: SqlAlchemyRiskRepository(settings=c.get("settings", {})),
    )

    from monika.application.scheduler.flash_crash_detector import FlashCrashDetector

    container.register_factory(
        "flash_crash_detector",
        lambda c: FlashCrashDetector(settings=c.get("settings", {}), mt5_client=c.get("mt5_client")),
    )

    container.register_factory("position_sizer", _build_position_sizer)
    container.register_factory("risk_gate", _build_risk_gate)

    from monika.domain.market.playbook_screener import PlaybookRegistry
    from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository

    container.register_factory("playbook_repository", lambda c: PlaybookCatalogRepository())
    PlaybookRegistry.register_default_repository_factory(lambda: PlaybookCatalogRepository())
    PlaybookRegistry.set_repository(PlaybookCatalogRepository())

    # Execution service
    from monika.application.execution.execution_service import ExecutionService

    def _build_execution_service(c: ServiceContainer) -> ExecutionService:
        exec_settings = c.get("settings", {})
        return ExecutionService(
            settings=exec_settings,
            mt5_client=c.get("mt5_client"),
            risk_gate=c.get("risk_gate"),
            broker_adapter=c.get("broker_adapter"),
            dry_run=bool(c.get("dry_run", False)),
            position_sizer=c.get("position_sizer"),
        )

    container.register_factory("execution_service", _build_execution_service)

    from monika.core.config.config_manager import ConfigManager
    from monika.domain.risk.approval_hub import ApprovalHub
    from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard
    from monika.infrastructure.credentials.credential_pool import CredentialPool
    from monika.application.plugins.engine.hooks import HookDispatcher

    container.register_factory("config_manager", lambda c: ConfigManager.get_instance())
    container.register_factory("approval_hub", lambda c: ApprovalHub.get_instance())
    container.register_factory("idempotency_guard", lambda c: IdempotencyGuard.get_instance())
    container.register_factory("credential_pool", lambda c: CredentialPool.get_instance())
    container.register_factory(
        "plugin_manager",
        lambda c: c.resolve_singleton("singleton:plugin_manager", HookDispatcher),
    )

    from monika.application.plugins.engine.engine import PluginEngine

    container.register_factory(
        "plugin_engine",
        lambda c: PluginEngine(
            container=c,
            event_bus=c.get("event_bus"),
            task_registry=c.get("task_registry"),
        ),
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
        from monika.infrastructure.providers.base_provider import BaseLLMClient

        BaseLLMClient.register_agent_harness_factory(UnifiedAgentLoop)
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

        async def _mcp_get_macro_regime(cfg: dict[str, Any]) -> dict[str, Any]:
            from monika.application.analysis.memory.layered_memory import LayeredMemoryManager
            from monika.infrastructure.database.db import get_session

            async with get_session() as session:
                mgr = LayeredMemoryManager(cfg)
                regime = await mgr._detect_regime(session)
                core_mem = await mgr.get_core_memory(session)
                return {"regime": regime, "core_summary": core_mem}

        async def _mcp_get_economic_calendar(safe_args: dict[str, Any]) -> Any:
            from monika.application.analysis.tools.handlers.macro_tools import handle_get_economic_calendar
            from monika.infrastructure.database.db import get_session

            async with get_session() as session:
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

        # Register Fase 8 Hexagonal Ports (Analysis, Macro, Memory, Benchmark, Runtime)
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
        from monika.infrastructure.brokers.broker_adapter import OrderRequest, SimulatedBrokerAdapter, _get_pip_size
        from monika.infrastructure.brokers.mt5.client import MT5Client
        from monika.infrastructure.data_ingestion.sources.brent_yfinance import get_brent_price
        from monika.infrastructure.data_ingestion.sources.circuit_breaker import get_data_feed_circuit_breaker
        from monika.infrastructure.data_ingestion.sources.crypto_orderbook_depth import CryptoOrderbookDepth
        from monika.infrastructure.data_ingestion.sources.gold_physical_radar import GoldPhysicalRadar
        from monika.infrastructure.data_ingestion.sources.sovereign_yield_spreads import SovereignYieldSpreads
        from monika.infrastructure.adapters import SqlAlchemyPersistenceAdapter
        from monika.infrastructure.database.cost_tracker import CostTracker
        from monika.infrastructure.database.db import get_read_session, get_session, get_write_session
        from monika.infrastructure.database.event_store import TradingEventStore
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
        from monika.infrastructure.notifications.telegram_notifier import get_notifier
        from monika.infrastructure.providers.base_provider import extract_and_parse_json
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

        _maintenance = SqlAlchemyPersistenceAdapter().maintenance

        async def _ensure_db_tables() -> None:
            await _maintenance.ensure_tables()

        async def _check_db_connectivity() -> None:
            status = await _maintenance.check_health()
            if not status.healthy:
                raise RuntimeError(status.detail or "Database connectivity check failed")

        register_analysis_data_port_factory(
            lambda sess=None: SqlAlchemyAnalysisDataRepository(sess) if sess is not None else None
        )
        register_backtest_data_port_factory(
            lambda sess=None: SqlAlchemyBacktestDataRepository(sess) if sess is not None else None
        )
        register_benchmark_repository_port_factory(
            lambda sess=None: SqlAlchemyBenchmarkRepository(sess) if sess is not None else None
        )
        register_macro_data_port_factory(
            lambda sess=None: SqlAlchemyMacroDataRepository(sess) if sess is not None else None
        )
        register_memory_store_port_factory(
            lambda sess=None: SqlAlchemyMemoryStoreRepository(sess) if sess is not None else None
        )
        register_notifier_factory(get_notifier)
        register_llm_client_factory(get_client_for_task)
        register_create_client_factory(create_client)
        register_timesfm_engine_factory(lambda: TimesFMEngine)
        register_cache_breakpoint_padder(CacheBreakpointManager.pad_system_prompt_to_threshold)
        register_json_extractor(extract_and_parse_json)
        register_structured_fallback_runner(invoke_structured_or_freetext)
        register_validated_json_repair(invoke_validated_json_with_repair)
        register_db_session_scope_factory(get_session)
        register_safe_commit_fn(safe_commit)
        register_ensure_tables_fn(_ensure_db_tables)
        register_check_db_connectivity_fn(_check_db_connectivity)
        register_provider_capability_ports(
            get_capabilities=get_model_capabilities,
            validate_headroom=validate_role_token_headroom,
            resolve_max_tokens=resolve_effective_max_tokens,
            make_role_config=make_role_config,
            get_candidates=get_candidate_models,
            get_tiers=get_tier_models,
            get_matrix=get_router_matrix,
        )
        register_prompt_ports(
            execution_discipline=get_universal_execution_discipline,
            estimate_tokens=estimate_tokens,
            compress_bundle=lambda *a, **kw: PromptBundleCompressor().compress_stage1_bundle(*a, **kw),
            compressor_factory=PromptBundleCompressor,
            resolve_tier=resolve_prompt_capacity_tier,
            filter_tools=filter_tool_schemas_for_capacity,
        )
        register_execution_runtime_ports(
            event_store_factory=lambda: TradingEventStore,
            order_request_factory=OrderRequest,
            simulated_broker_factory=SimulatedBrokerAdapter,
            pip_size_fn=_get_pip_size,
        )
        register_extended_prompt_and_db_ports(
            truncate_to_budget_fn=truncate_to_budget,
            model_discipline_fn=get_model_discipline,
            tiered_system_prompt_cls=TieredSystemPrompt,
            instruction_budgeter_cls=InstructionBudgeter,
            adaptive_thinking_allocator_cls=PerSymbolAdaptiveThinkingAllocator,
            cache_breakpoint_manager_cls=CacheBreakpointManager,
            read_session_scope_factory=get_read_session,
            write_session_scope_factory=get_write_session,
            harness_experience_repo_factory=HarnessExperienceRepository,
        )
        register_compile_system_prompt_capacity_fn(compile_system_prompt_for_capacity)
        register_strip_cache_anchor_fn(strip_cache_anchor_padding)
        register_embedding_fn(generate_gemini_embedding)
        register_mt5_client_factory(MT5Client)
        register_prefetch_and_stage_ports(
            compress_tool_payload_fn=compress_tool_payload,
            data_feed_breaker_fn=get_data_feed_circuit_breaker,
            resolve_task_client_fn=resolve_task_client_or_fallback,
            crypto_orderbook_fn=CryptoOrderbookDepth.fetch_snapshot,
            sovereign_spreads_fn=SovereignYieldSpreads.get_spreads,
            gold_radar_fn=GoldPhysicalRadar.fetch_radar,
            brent_price_fn=get_brent_price,
            cost_tracker_cls=CostTracker,
            quantized_allocator_cls=QuantizedThinkingAllocator,
            build_tiered_prompt_fn=build_tiered_prompt,
        )
        register_stage_extra_ports(
            clamp_thinking_fn=clamp_thinking_budget_to_answer_room,
            claude_rate_limiter_cls=ClaudeRateLimiter,
        )

        from monika.core.container import get_container
        from monika.domain.execution.order_creator import OrderCreator
        from monika.infrastructure.database.models import Order

        OrderCreator.set_order_class(Order)
        register_canonical_ports_in_container(get_container())
    except Exception as e:
        logger.critical(f"Fatal error wiring domain infra/MCP ports at bootstrap (fail-closed): {e}")
        raise


def register_canonical_ports_in_container(container: Any) -> None:
    """Wire all 8 strongly-typed Canonical Domain Ports into `ServiceContainer` (zero global singletons)."""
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
    from monika.infrastructure.adapters.agent_chat_runtime_adapter import (
        InfrastructureAgentChatRuntimeAdapter,
    )
    from monika.infrastructure.adapters.agent_runtime_ops_adapter import (
        InfrastructureAgentRuntimeOpsAdapter,
    )
    from monika.infrastructure.adapters.diagnostics_runtime_adapter import (
        InfrastructureDiagnosticsRuntimeAdapter,
    )
    from monika.infrastructure.adapters.graph_runtime_adapter import (
        InfrastructureGraphRuntimeAdapter,
    )
    from monika.infrastructure.adapters.scheduler_ingestion_adapter import (
        InfrastructureSchedulerIngestionAdapter,
    )
    from monika.infrastructure.adapters.tool_market_runtime_adapter import (
        InfrastructureToolMarketRuntimeAdapter,
    )
    from monika.infrastructure.adapters.tool_runtime_adapter import (
        InfrastructureToolRuntimeAdapter,
    )
    from monika.infrastructure.adapters.tool_submission_runtime_adapter import (
        InfrastructureToolSubmissionRuntimeAdapter,
    )
    from monika.infrastructure.adapters.tool_trade_intel_runtime_adapter import (
        InfrastructureToolTradeIntelRuntimeAdapter,
    )
    from monika.infrastructure.database.repositories.agent_chat_repository import (
        SqlAlchemyAgentChatRepository,
    )
    from monika.infrastructure.database.repositories.agent_runtime_repository import (
        SqlAlchemyAgentRuntimeRepository,
    )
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
    from monika.infrastructure.database.repositories.graph_repository import (
        SqlAlchemyGraphRepository,
    )
    from monika.infrastructure.database.repositories.market_structure_repository import (
        SqlAlchemyMarketStructureRepository,
    )
    from monika.infrastructure.database.repositories.orchestrator_repository import (
        SqlAlchemyOrchestratorRepository,
    )
    from monika.infrastructure.database.repositories.paper_tracker_repository import (
        SqlAlchemyPaperTrackerRepository,
    )
    from monika.infrastructure.database.repositories.protocol_repository import (
        SqlAlchemyProtocolRepository,
    )
    from monika.infrastructure.database.repositories.scheduler_market_repository import (
        SqlAlchemySchedulerMarketRepository,
    )
    from monika.infrastructure.database.repositories.scheduler_cycle_repository import (
        SqlAlchemySchedulerCycleRepository,
    )
    from monika.infrastructure.database.repositories.scheduler_research_repository import (
        SqlAlchemySchedulerResearchRepository,
    )
    from monika.infrastructure.database.repositories.scheduler_risk_repository import (
        SqlAlchemySchedulerRiskRepository,
    )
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
    from monika.infrastructure.database.repositories.token_audit_repository import (
        SqlAlchemyTokenAuditRepository,
    )
    from monika.infrastructure.database.repositories.tool_market_repository import (
        SqlAlchemyToolMarketRepository,
    )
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
    from monika.domain.indicators.alpha_zoo.registry import FactorRegistry

    FactorRegistry.configure_catalog_port(InfrastructureAuthMcpAdapter().alpha_catalog)
    container.register_factory("market_structure_store", lambda c: SqlAlchemyMarketStructureRepository())
    container.register_factory("technical_indicator_store", lambda c: SqlAlchemyTechnicalIndicatorRepository())
    container.register_factory("token_audit_store", lambda c: SqlAlchemyTokenAuditRepository())
    container.register_factory("analytics_query_store", lambda c: SqlAlchemyAnalyticsQueryRepository())
    container.register_factory("paper_tracker_store", lambda c: SqlAlchemyPaperTrackerRepository())
    container.register_factory("execution_order_store", lambda c: SqlAlchemyExecutionOrderStoreRepository())
    container.register_factory("execution_sync_store", lambda c: SqlAlchemyExecutionSyncStoreRepository())
    container.register_factory("service_market_store", lambda c: SqlAlchemyServiceMarketStoreRepository())
    container.register_factory("service_benchmark_store", lambda c: SqlAlchemyServiceBenchmarkStoreRepository())
    container.register_factory("service_operator_store", lambda c: SqlAlchemyServiceOperatorStoreRepository())
    container.register_factory("service_cli_store", lambda c: SqlAlchemyServiceCliStoreRepository())
    container.register_factory("service_dashboard_query_store", lambda c: SqlAlchemyServiceDashboardQueryRepository())
    container.register_factory("service_dashboard_intel_store", lambda c: SqlAlchemyServiceDashboardIntelRepository())
    container.register_factory(
        "service_dashboard_trading_store", lambda c: SqlAlchemyServiceDashboardTradingRepository()
    )
    container.register_factory("service_trading_store", lambda c: SqlAlchemyServiceTradingStoreRepository())
    container.register_factory("service_telegram_query_store", lambda c: SqlAlchemyServiceTelegramQueryRepository())
    container.register_factory("protocol_store", lambda c: SqlAlchemyProtocolRepository())
    container.register_factory("orchestrator_store", lambda c: SqlAlchemyOrchestratorRepository())
    container.register_factory("scheduler_research_store", lambda c: SqlAlchemySchedulerResearchRepository())
    container.register_factory("scheduler_market_store", lambda c: SqlAlchemySchedulerMarketRepository())
    container.register_factory("scheduler_ingestion_port", lambda c: InfrastructureSchedulerIngestionAdapter())
    container.register_factory("scheduler_risk_store", lambda c: SqlAlchemySchedulerRiskRepository())
    container.register_factory("scheduler_trade_store", lambda c: SqlAlchemySchedulerTradeRepository())
    container.register_factory("scheduler_trigger_store", lambda c: SqlAlchemySchedulerTriggerRepository())
    container.register_factory("scheduler_cycle_store", lambda c: SqlAlchemySchedulerCycleRepository())
    container.register_factory("tool_runtime_port", lambda c: InfrastructureToolRuntimeAdapter())
    container.register_factory("tool_submission_store", lambda c: SqlAlchemyToolSubmissionRepository())
    container.register_factory("tool_submission_runtime_port", lambda c: InfrastructureToolSubmissionRuntimeAdapter())
    container.register_factory("tool_market_store", lambda c: SqlAlchemyToolMarketRepository())
    container.register_factory("tool_market_runtime_port", lambda c: InfrastructureToolMarketRuntimeAdapter())
    container.register_factory("tool_trade_intel_store", lambda c: SqlAlchemyToolTradeIntelRepository())
    container.register_factory("tool_trade_intel_runtime_port", lambda c: InfrastructureToolTradeIntelRuntimeAdapter())
    container.register_factory("calibration_validation_store", lambda c: SqlAlchemyCalibrationValidationRepository())
    container.register_factory("diagnostics_runtime_port", lambda c: InfrastructureDiagnosticsRuntimeAdapter())
    container.register_factory("agent_runtime_store", lambda c: SqlAlchemyAgentRuntimeRepository())
    container.register_factory("agent_runtime_ops_port", lambda c: InfrastructureAgentRuntimeOpsAdapter())
    container.register_factory("agent_chat_store", lambda c: SqlAlchemyAgentChatRepository())
    container.register_factory("agent_chat_runtime_port", lambda c: InfrastructureAgentChatRuntimeAdapter())
    container.register_factory("graph_store", lambda c: SqlAlchemyGraphRepository())
    container.register_factory("graph_runtime_port", lambda c: InfrastructureGraphRuntimeAdapter())


def resolve_port(name: str, expected_type: type[_PortT], explicit: Optional[_PortT] = None) -> _PortT:
    """Resolve a strictly-typed port from explicit DI or ServiceContainer, bootstrapping lazily if reset."""
    if explicit is not None:
        return explicit
    from monika.core.container import get_container

    container = get_container()
    if not container.has(name):
        register_canonical_ports_in_container(container)
    resolved = container.get(name)
    if not isinstance(resolved, expected_type):
        raise RuntimeError(f"Port '{name}' is not an instance of {expected_type.__name__}")
    return resolved


def ensure_risk_ports_registered(settings: dict | None = None) -> None:
    """Wire domain risk, infra, and MCP ports with application and infrastructure providers idempotently."""
    ensure_infra_ports_registered(settings)
    try:
        from monika.domain.ports import (
            register_adaptive_risk_policy_factory,
            register_audit_ledger,
            register_broker_client_factory,
            register_copula_tail_risk_fitter,
            register_evidence_store_factory,
            register_evt_tail_calculator,
            register_regime_classifier,
            register_risk_data_provider_factory,
            register_risk_hook_emitter,
            register_strategy_factor_family_resolver,
            register_timesfm_alpha_calculator,
            register_unified_threshold_calculator,
        )
        from monika.infrastructure.storage.crypto_audit_ledger import CryptographicAuditLedger

        register_audit_ledger(lambda: CryptographicAuditLedger())
        from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository

        register_risk_data_provider_factory(
            lambda session=None, settings=None: SqlAlchemyRiskRepository(session=session, settings=settings)
        )

        from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime

        register_regime_classifier(classify_market_regime)

        from monika.application.analysis.calculators.timesfm_alpha import TimesFMAlphaCalculator

        register_timesfm_alpha_calculator(TimesFMAlphaCalculator)

        from monika.application.analysis.calculators.evt_tail_calculator import fit_evt_peaks_over_threshold

        register_evt_tail_calculator(fit_evt_peaks_over_threshold)

        from monika.application.analysis.calculators.adaptive_policy import AdaptiveRiskPolicy

        register_adaptive_risk_policy_factory(lambda settings=None: AdaptiveRiskPolicy(settings=settings or {}))

        from monika.application.analysis.calculators.unified_threshold_calculator import (
            compute_unified_confluence_threshold,
        )

        register_unified_threshold_calculator(compute_unified_confluence_threshold)

        from monika.application.analysis.strategies.evidence_store import EvidenceStore

        register_evidence_store_factory(lambda: EvidenceStore())

        from monika.application.analysis.calculators.copula_tail_risk import fit_clayton_copula

        register_copula_tail_risk_fitter(fit_clayton_copula)

        from monika.application.analysis.strategies.registry import StrategyRegistry

        def _resolve_family(strat_id: str | None) -> str:
            cls = StrategyRegistry.get_strategy(strat_id) if strat_id else None
            return str(getattr(cls, "factor_family", "trend")) if cls else "trend"

        register_strategy_factor_family_resolver(_resolve_family)

        from monika.application.execution.broker_registry import get_broker

        register_broker_client_factory(
            lambda s: get_broker(s.get("broker", {}).get("active_broker", "mt5") if isinstance(s, dict) else "mt5")
        )

        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.domain.ports import register_suspended_symbols_provider

        register_suspended_symbols_provider(lambda settings=None: PaperTracker(settings))

        from monika.application.plugins.engine.hooks import PluginHook, get_plugin_manager

        async def _emit_hook(name: str, **kw: Any) -> None:
            hook_enum = getattr(PluginHook, name, None)
            if hook_enum:
                await get_plugin_manager().emit(hook_enum, **kw)

        register_risk_hook_emitter(_emit_hook)

        from monika.domain.ports import (
            register_event_publisher,
            register_notifier,
            register_session_factory,
        )
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.event_store import TradingEventStore
        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

        register_event_publisher(TradingEventStore)

        def _notifier_factory():
            from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

            return AgentNotifier()

        register_notifier(_notifier_factory)
        register_session_factory(get_session)

        from monika.application.validation.data_validator import validate_data_freshness
        from monika.domain.ports import (
            register_data_freshness_validator,
            register_pattern_similarity_repository,
            register_playbook_catalog_repository,
        )
        from monika.infrastructure.database.repositories.pattern_similarity_repository import (
            SqlAlchemyPatternSimilarityRepository,
        )
        from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository

        register_data_freshness_validator(validate_data_freshness)
        register_pattern_similarity_repository(
            lambda session=None, settings=None: SqlAlchemyPatternSimilarityRepository(
                session=session, settings=settings
            )
        )
        register_playbook_catalog_repository(PlaybookCatalogRepository())

        from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
        from monika.core.primitives.event_bus import BarClosedEvent, get_event_bus
        from monika.infrastructure.providers.base_provider import BaseLLMClient

        bus = get_event_bus()
        bus.unsubscribe(BarClosedEvent, _on_bar_closed_snapshot)
        bus.subscribe(BarClosedEvent, _on_bar_closed_snapshot)

        BaseLLMClient.register_agent_harness_factory(UnifiedAgentLoop)
    except Exception as e:
        logger.critical(f"Fatal error wiring domain risk ports at bootstrap (fail-closed): {e}")
        raise


_INTERFACE_OVERRIDES_BUILDER: Optional[Callable[..., dict[str, Any]]] = None


def register_interface_overrides_builder(builder: Callable[..., dict[str, Any]]) -> None:
    """Register presentation-layer interface overrides factory without creating upward imports."""
    global _INTERFACE_OVERRIDES_BUILDER
    _INTERFACE_OVERRIDES_BUILDER = builder


def get_registered_interface_overrides(*, is_dry_run: bool) -> dict[str, Any]:
    """Build interface overrides if registered, defaulting cleanly to dry_run flag."""
    if callable(_INTERFACE_OVERRIDES_BUILDER):
        built = _INTERFACE_OVERRIDES_BUILDER(is_dry_run=is_dry_run)
        if isinstance(built, dict):
            return dict(built)
    return {"dry_run": bool(is_dry_run)}


def _ensure_bootstrap_settings(container: Any, settings: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not container.has("settings"):
        if settings is not None:
            container.register("settings", settings)
        else:
            from monika.core.config.settings import load_settings

            container.register("settings", load_settings())
    return container.get("settings", {})


def resolve_shared_position_sizer(
    settings: Optional[dict[str, Any]] = None,
    mt5_client: Any = _UNSET,
) -> Any:
    """Resolve the singleton PositionSizer from ServiceContainer, falling back cleanly for custom contexts."""
    from monika.core.container import ServiceContainer, get_container

    container = get_container()
    existing = container.get("position_sizer")
    if existing is not None:
        settings_ok = _settings_compatible_with_container(container, settings)
        mt5_ok = mt5_client is _UNSET or getattr(existing, "mt5", None) is mt5_client
        if settings_ok and mt5_ok:
            return existing
        eff_cfg = settings if settings is not None else container.get("settings", {})
        isolated = ServiceContainer()
        isolated.register("settings", eff_cfg)
        isolated.register("mt5_client", None if mt5_client is _UNSET else mt5_client)
        return _build_position_sizer(isolated)

    if settings is not None and container.has("settings") and container.get("settings") != settings:
        isolated = ServiceContainer()
        isolated.register("settings", settings)
        isolated.register("mt5_client", None if mt5_client is _UNSET else mt5_client)
        return _build_position_sizer(isolated)

    _ensure_bootstrap_settings(container, settings)
    if mt5_client is not _UNSET and mt5_client is not None and not container.has("mt5_client"):
        container.register("mt5_client", mt5_client)
    elif mt5_client is not _UNSET and mt5_client is not container.get("mt5_client"):
        isolated = ServiceContainer()
        isolated.register("settings", settings if settings is not None else container.get("settings", {}))
        isolated.register("mt5_client", mt5_client)
        return _build_position_sizer(isolated)

    sizer = _build_position_sizer(container)
    container.register_instance("position_sizer", sizer)
    return sizer


def resolve_shared_risk_gate(
    settings: Optional[dict[str, Any]] = None,
    mt5_client: Any = _UNSET,
    data_provider: Any = None,
    flash_crash_detector: Any = _UNSET,
) -> Any:
    """Resolve the singleton RiskGate from ServiceContainer, wiring shared ports lazily if needed."""
    from monika.core.container import ServiceContainer, get_container

    container = get_container()
    existing = container.get("risk_gate")
    if existing is not None:
        settings_ok = _settings_compatible_with_container(container, settings)
        mt5_ok = mt5_client is _UNSET or getattr(existing, "_mt5", None) is mt5_client
        dp_ok = data_provider is None or getattr(existing, "_data_provider", None) is data_provider
        fc_ok = (
            flash_crash_detector is _UNSET or getattr(existing, "flash_crash_detector", None) is flash_crash_detector
        )
        if settings_ok and mt5_ok and dp_ok and fc_ok:
            return existing
        eff_cfg = settings if settings is not None else container.get("settings", {})
        ensure_risk_ports_registered(eff_cfg)
        isolated = ServiceContainer()
        isolated.register("settings", eff_cfg)
        isolated.register("mt5_client", None if mt5_client is _UNSET else mt5_client)
        return _build_risk_gate(
            isolated,
            data_provider=data_provider,
            flash_crash_detector=flash_crash_detector,
        )

    custom_deps = data_provider is not None or flash_crash_detector is not _UNSET
    if custom_deps or (settings is not None and container.has("settings") and container.get("settings") != settings):
        eff_cfg = settings if settings is not None else container.get("settings", {})
        ensure_risk_ports_registered(eff_cfg)
        isolated = ServiceContainer()
        isolated.register("settings", eff_cfg)
        isolated.register("mt5_client", None if mt5_client is _UNSET else mt5_client)
        return _build_risk_gate(
            isolated,
            data_provider=data_provider,
            flash_crash_detector=flash_crash_detector,
        )

    eff_settings = _ensure_bootstrap_settings(container, settings)
    if mt5_client is not _UNSET and mt5_client is not None and not container.has("mt5_client"):
        container.register("mt5_client", mt5_client)
    elif mt5_client is not _UNSET and mt5_client is not container.get("mt5_client"):
        ensure_risk_ports_registered(eff_settings)
        isolated = ServiceContainer()
        isolated.register("settings", eff_settings)
        isolated.register("mt5_client", mt5_client)
        return _build_risk_gate(isolated)

    ensure_risk_ports_registered(eff_settings)
    if not container.has("position_sizer"):
        container.register_instance("position_sizer", _build_position_sizer(container))

    rg = _build_risk_gate(container)
    container.register_instance("risk_gate", rg)
    return rg


def resolve_shared_execution_service(
    settings: Optional[dict[str, Any]] = None,
    mt5_client: Any = _UNSET,
    dry_run: Any = _UNSET,
    broker_adapter: Any = _UNSET,
    risk_gate: Any = _UNSET,
    position_sizer: Any = _UNSET,
) -> Any:
    """Resolve the singleton ExecutionService from ServiceContainer or build for isolated context."""
    from monika.application.execution.execution_service import ExecutionService
    from monika.core.container import get_container
    from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

    container = get_container()
    existing = container.get("execution_service")
    if existing is not None:
        settings_ok = _settings_compatible_with_container(container, settings)
        mt5_ok = mt5_client is _UNSET or getattr(existing, "mt5", None) is mt5_client
        dry_ok = dry_run is _UNSET or bool(getattr(existing, "dry_run", False)) == bool(dry_run)
        adapter_ok = broker_adapter is _UNSET or getattr(existing, "broker_adapter", None) is broker_adapter
        rg_ok = risk_gate is _UNSET or getattr(existing, "gate", None) is risk_gate
        sizer_ok = position_sizer is _UNSET or getattr(existing, "sizer", None) is position_sizer
        if settings_ok and mt5_ok and dry_ok and adapter_ok and rg_ok and sizer_ok:
            return existing
        eff_cfg = settings if settings is not None else container.get("settings", {})
        eff_mt5 = getattr(existing, "mt5", None) if mt5_client is _UNSET else mt5_client
        eff_dry = resolve_paper_trading_enabled(eff_cfg) if dry_run is _UNSET else bool(dry_run)
        eff_rg = resolve_shared_risk_gate(eff_cfg, mt5_client=eff_mt5) if risk_gate is _UNSET else risk_gate
        eff_sizer = (
            resolve_shared_position_sizer(eff_cfg, mt5_client=eff_mt5) if position_sizer is _UNSET else position_sizer
        )
        return ExecutionService(
            settings=eff_cfg,
            mt5_client=eff_mt5,
            dry_run=eff_dry,
            broker_adapter=None if broker_adapter is _UNSET else broker_adapter,
            risk_gate=eff_rg,
            position_sizer=eff_sizer,
        )

    eff_cfg = settings if settings is not None else (container.get("settings", {}) if container.has("settings") else {})
    eff_mt5 = container.get("mt5_client") if mt5_client is _UNSET else mt5_client
    eff_dry = (
        bool(container.get("dry_run"))
        if dry_run is _UNSET and container.has("dry_run")
        else (resolve_paper_trading_enabled(eff_cfg) if dry_run is _UNSET else bool(dry_run))
    )
    eff_adapter = container.get("broker_adapter") if broker_adapter is _UNSET else broker_adapter
    eff_rg = (
        resolve_shared_risk_gate(eff_cfg, mt5_client=eff_mt5 if eff_mt5 is not None else _UNSET)
        if risk_gate is _UNSET
        else risk_gate
    )
    eff_sizer = (
        resolve_shared_position_sizer(eff_cfg, mt5_client=eff_mt5 if eff_mt5 is not None else _UNSET)
        if position_sizer is _UNSET
        else position_sizer
    )
    svc = ExecutionService(
        settings=eff_cfg,
        mt5_client=eff_mt5,
        dry_run=eff_dry,
        broker_adapter=eff_adapter,
        risk_gate=eff_rg,
        position_sizer=eff_sizer,
    )
    if (
        not container.has("execution_service")
        and _settings_compatible_with_container(container, settings)
        and mt5_client is _UNSET
        and dry_run is _UNSET
        and broker_adapter is _UNSET
        and risk_gate is _UNSET
        and position_sizer is _UNSET
    ):
        _ensure_bootstrap_settings(container, eff_cfg)
        container.register_instance("execution_service", svc)
    return svc


def bootstrap_application(
    settings: Optional[dict[str, Any]] = None,
    overrides: Optional[dict[str, Any]] = None,
) -> Any:
    """
    Unified one-shot application composition root.
    Hardens runtime/networking and configures the canonical ServiceContainer.
    """
    bootstrap_runtime()
    try:
        from monika.infrastructure.database.telemetry_sinks import enable_batched_telemetry

        enable_batched_telemetry(flush_interval_seconds=2.0)
    except Exception as e:
        logger.debug(f"[Bootstrap] Notice enabling batched telemetry: {e}")
    container = build_application_container(settings=settings, overrides=overrides)
    return container


async def preseed_market_state(container: Any) -> None:
    """Pre-seeds OHLCV bars and technical indicators on startup for all universe symbols."""
    settings = container.get("settings", {}) if hasattr(container, "get") else {}
    client = container.get("mt5_client") if hasattr(container, "get") else None
    universe = settings.get("trading", {}).get("asset_universe") or ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
    timeframes = ["M15", "H1", "H4", "D1"]
    if client and hasattr(client, "ensure_connected") and await client.ensure_connected():
        from monika.infrastructure.database.db import get_write_session

        async with get_write_session() as session:
            logger.info(f"[Bootstrap] Pre-seeding OHLCV data for {len(universe)} universe assets...")
            if hasattr(client, "fetch_and_save_all"):
                await client.fetch_and_save_all(session, symbols=universe, timeframes=timeframes, count=200)
            from monika.application.services.technical_indicator_service import TechnicalIndicatorService

            svc = TechnicalIndicatorService(session=session, settings=settings)
            if hasattr(svc, "compute_all_symbols"):
                await svc.compute_all_symbols(symbols=universe, timeframes=timeframes, force=False)
            logger.info("[Bootstrap] Market data pre-seeding completed.")


def resolve_execution_environment(settings: Optional[dict[str, Any]] = None) -> Any:
    """Resolve the active sandboxed code execution environment (Tier 3 Docker or Tier 2 Kernel)."""
    from monika.application.analysis.tools.environments.tier3_docker import get_execution_environment

    eff_settings = settings
    if eff_settings is None:
        from monika.core.config.settings import load_settings
        from monika.core.container import get_container

        container = get_container()
        eff_settings = container.get("settings") if container.has("settings") else load_settings()

    sandbox_cfg = (eff_settings or {}).get("sandbox", {}) if isinstance(eff_settings, dict) else {}
    prefer_docker = bool(sandbox_cfg.get("prefer_docker", False))
    backend = "docker" if prefer_docker else str(sandbox_cfg.get("backend", "host"))
    allow_fallback = bool(sandbox_cfg.get("allow_fallback", False))
    return get_execution_environment(backend=backend, allow_fallback=allow_fallback)


__all__ = [
    "BootstrapRuntime",
    "race_dual_stack_socket",
    "bootstrap_runtime",
    "install_bootstrap_hardening",
    "build_application_container",
    "resolve_shared_risk_gate",
    "resolve_execution_environment",
    "bootstrap_application",
    "preseed_market_state",
]
