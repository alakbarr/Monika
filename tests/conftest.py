import asyncio
import atexit
import contextlib
import inspect
import itertools
import logging
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from hypothesis import HealthCheck, settings as hypothesis_settings

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))


_worker_id = os.environ.get("PYTEST_XDIST_WORKER", "master")
if "PYTEST_XDIST_WORKER" in os.environ and "MONIKA_RUST_THREADS" not in os.environ:
    os.environ["MONIKA_RUST_THREADS"] = "1"
os.environ.setdefault("PTB_TIMEDELTA", "1")
os.environ.setdefault("MONIKA_ISOLATE_LOGS", "1")

_test_rt_dir = os.path.join(tempfile.gettempdir(), f"monika_test_runtime_data_{_worker_id}")
os.makedirs(_test_rt_dir, exist_ok=True)
if _worker_id != "master" and os.environ.get("MONIKA_RUNTIME_DATA_DIR", "").endswith("_master"):
    os.environ["MONIKA_RUNTIME_DATA_DIR"] = _test_rt_dir
else:
    os.environ.setdefault("MONIKA_RUNTIME_DATA_DIR", _test_rt_dir)

_cache_dir = os.path.join(tempfile.gettempdir(), f"monika_test_cache_{_worker_id}", "matplotlib")
os.makedirs(_cache_dir, exist_ok=True)
if _worker_id != "master" and "_master" in os.environ.get("MPLCONFIGDIR", ""):
    os.environ["MPLCONFIGDIR"] = _cache_dir
else:
    os.environ.setdefault("MPLCONFIGDIR", _cache_dir)

_isolated_cfg_root = Path(tempfile.mkdtemp(prefix=f"monika_test_cfg_{_worker_id}_"))
_isolated_example_cfg = _repo_root / "config" / "settings.example.yaml"
if _isolated_example_cfg.is_file():
    shutil.copy2(_isolated_example_cfg, _isolated_cfg_root / "settings.yaml")
if _worker_id != "master" and "monika_test_cfg_master_" in os.environ.get("MONIKA_CONFIG_DIR", ""):
    os.environ["MONIKA_CONFIG_DIR"] = str(_isolated_cfg_root)
else:
    os.environ.setdefault("MONIKA_CONFIG_DIR", str(_isolated_cfg_root))
atexit.register(shutil.rmtree, _isolated_cfg_root, ignore_errors=True)

_worker_iso_root = Path(tempfile.gettempdir()) / f"monika_iso_{_worker_id}_{os.getpid()}"
_iso_counter = itertools.count(1)
atexit.register(shutil.rmtree, _worker_iso_root, ignore_errors=True)

hypothesis_settings.register_profile(
    "ci",
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
hypothesis_settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "ci"))

_INFRA_PORTS_REGISTERED_ONCE = False


def _lazy_conftest_port_initializer(container: object) -> None:
    """Populate canonical ports on demand even if resolved during test collection."""
    from monika.application.bootstrap import register_canonical_ports_in_container

    register_canonical_ports_in_container(container)


from monika.core.container import register_port_initializer as _conftest_reg_port_init
from monika.core.container import register_runtime_hook as _conftest_reg_runtime_hook


def _conftest_get_plugin_engine():
    from monika.application.plugins.engine.engine import get_plugin_engine

    return get_plugin_engine()


def _conftest_load_builtin_tools() -> None:
    from monika.application._bootstrap_runtime_hooks import load_builtin_tools_hook

    load_builtin_tools_hook()


def _conftest_build_executor_domain_handlers(settings=None):
    from monika.application._bootstrap_runtime_hooks import build_executor_domain_handlers_hook

    return build_executor_domain_handlers_hook(settings)


def _conftest_ensure_strategies_loaded() -> None:
    from monika.application.analysis.strategies import is_loading_strategies, load_all_strategies

    if not is_loading_strategies():
        load_all_strategies()


def _make_conftest_lazy_hook(hook_name: str):
    def _resolver():
        from monika.application.bootstrap import _resolve_lazy_runtime_hook

        return _resolve_lazy_runtime_hook(hook_name)

    return _resolver


_conftest_reg_port_init(_lazy_conftest_port_initializer)
_conftest_reg_runtime_hook("get_plugin_engine", _conftest_get_plugin_engine)
_conftest_reg_runtime_hook("get_default_tool_handler_package", lambda: "monika.application.analysis.tools.handlers")
_conftest_reg_runtime_hook("load_builtin_tools", _conftest_load_builtin_tools)
_conftest_reg_runtime_hook("build_executor_domain_handlers", _conftest_build_executor_domain_handlers)
_conftest_reg_runtime_hook("ensure_strategies_loaded", _conftest_ensure_strategies_loaded)
for _hook_name in (
    "plugin_get_prompt_section_registry",
    "plugin_get_broker_registry",
    "plugin_get_strategy_base",
    "plugin_get_strategy_registry",
    "plugin_get_tool_registry_bindings",
    "plugin_get_unified_registry_bindings",
    "analytics_get_strategy_decay_monitor_fn",
    "analytics_get_outcome_linker_cls",
    "analytics_get_promote_lesson_fn",
    "get_unified_agent_loop_cls",
    "get_dynamic_tool_loader_cls",
    "get_point_in_time_engine_cls",
    "get_walk_forward_engine_cls",
    "get_strategy_synthesis_scheduler_cls",
    "get_unified_cron_engine_fn",
    "get_system_doctor_cls",
    "get_debate_orchestrator_cls",
    "get_config_management_service_cls",
    "get_agent_runtime_facade_cls",
    "get_startup_checker_cls",
    "get_adhoc_scheduler_proxy_cls",
    "get_build_trading_graph_fn",
):
    _conftest_reg_runtime_hook(_hook_name, _make_conftest_lazy_hook(_hook_name))

# Permanently locked at zero: implicit mock-DB fallback is completely removed across all tests.
# Every test that touches the database must request `db_session` / `wal_db_engine` or mock `AsyncSessionLocal` explicitly.
_LEGACY_IMPLICIT_MOCK_DB_ALLOWLIST: frozenset[str] = frozenset()


def _test_notifier_factory():
    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

    return AgentNotifier()


def _register_test_ports() -> None:
    """Register baseline infra/repo test ports lazily without eager startup overhead."""
    global _INFRA_PORTS_REGISTERED_ONCE
    from monika.application.bootstrap import ensure_infra_ports_registered, register_canonical_ports_in_container
    from monika.core.container import get_container
    from monika.domain.market.playbook_screener import PlaybookRegistry
    from monika.domain.ports import (
        register_data_freshness_validator,
        register_event_publisher,
        register_evidence_store_factory,
        register_notifier,
        register_pattern_similarity_repository,
        register_playbook_catalog_repository,
        register_risk_data_provider_factory,
        register_session_factory,
        register_suspended_symbols_provider,
    )

    if not _INFRA_PORTS_REGISTERED_ONCE:
        ensure_infra_ports_registered()
        _INFRA_PORTS_REGISTERED_ONCE = True
    else:
        register_canonical_ports_in_container(get_container())

    def _evidence_store_factory():
        from monika.application.analysis.strategies.evidence_store import EvidenceStore

        return EvidenceStore()

    def _event_publisher_proxy(*args, **kwargs):
        from monika.infrastructure.database.event_store import TradingEventStore

        return TradingEventStore(*args, **kwargs)

    def _session_factory(*args, **kwargs):
        from monika.infrastructure.database.db import get_session

        return get_session(*args, **kwargs)

    def _risk_provider_factory(session=None, settings=None):
        from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository

        return SqlAlchemyRiskRepository(session=session, settings=settings)

    def _pattern_similarity_factory(session=None, settings=None):
        from monika.infrastructure.database.repositories.pattern_similarity_repository import (
            SqlAlchemyPatternSimilarityRepository,
        )

        return SqlAlchemyPatternSimilarityRepository(session=session, settings=settings)

    def _freshness_validator(*args, **kwargs):
        from monika.application.validation.data_validator import validate_data_freshness

        return validate_data_freshness(*args, **kwargs)

    def _suspended_provider(settings=None):
        from monika.application.analytics.paper_tracker import PaperTracker

        return PaperTracker(settings)

    def _playbook_repo_factory():
        from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository

        return PlaybookCatalogRepository()

    register_evidence_store_factory(_evidence_store_factory)
    register_notifier(_test_notifier_factory)
    register_event_publisher(_event_publisher_proxy)
    register_session_factory(_session_factory)
    register_risk_data_provider_factory(_risk_provider_factory)
    register_pattern_similarity_repository(_pattern_similarity_factory)
    register_data_freshness_validator(_freshness_validator)
    register_suspended_symbols_provider(_suspended_provider)
    PlaybookRegistry.register_default_repository_factory(_playbook_repo_factory)
    register_playbook_catalog_repository(_playbook_repo_factory)


def _ensure_lazy_test_ports() -> None:
    """Wire FactorRegistry, PlaybookRegistry, and baseline domain ports only for modules already loaded."""
    if "monika.domain.indicators.alpha_zoo.registry" in sys.modules:
        from monika.domain.indicators.alpha_zoo.registry import FactorRegistry

        if FactorRegistry._CATALOG_PORT is None:
            from monika.infrastructure.adapters.auth_mcp_adapter import FileAlphaCatalogAdapter

            FactorRegistry.configure_catalog_port(FileAlphaCatalogAdapter())

    if "monika.domain.market._playbook_models" in sys.modules:
        from monika.domain.market._playbook_models import PlaybookRegistry

        if PlaybookRegistry._repository is None:
            from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository

            PlaybookRegistry.set_repository(PlaybookCatalogRepository())

    if (
        "monika.domain.ports.risk_ports" in sys.modules
        or "monika.domain.ports" in sys.modules
        or "monika.application.bootstrap" in sys.modules
    ):
        _register_test_ports()


def _reset_singletons() -> None:
    """Reset only singletons whose modules are already loaded in sys.modules (zero eager imports/log spam)."""
    container_logger = logging.getLogger("TradingAgent.Container")
    prev_container_level = container_logger.level
    container_logger.setLevel(logging.WARNING)
    try:
        if "monika.core.container" in sys.modules:
            from monika.core.container import ServiceContainer

            ServiceContainer.reset()

        if "monika.domain.ports.risk_ports" in sys.modules:
            from monika.domain.ports.risk_ports import RiskPortRegistry

            RiskPortRegistry.reset()

        _ensure_lazy_test_ports()

        if "monika.application.analytics.paper_position_book" in sys.modules:
            from monika.application.analytics.paper_position_book import PaperPositionBook

            PaperPositionBook.clear_all_sl_watermarks()

        if "monika.infrastructure.llm.rate_limiting.claude_rate_limiter" in sys.modules:
            from monika.infrastructure.llm.rate_limiting.claude_rate_limiter import ClaudeRateLimiter

            ClaudeRateLimiter.reset()

        if "monika.infrastructure.llm.rate_limiting.gemini_rate_limiter" in sys.modules:
            from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter

            GeminiRateLimiter.reset_state()

        if "monika.infrastructure.data_ingestion.sources.bond_yields_fetcher" in sys.modules:
            from monika.infrastructure.data_ingestion.sources.bond_yields_fetcher import BondYieldFetcher

            BondYieldFetcher.reset_ecb_cooldown()

        if "monika.infrastructure.database.telemetry_sinks" in sys.modules:
            from monika.infrastructure.database import telemetry_sinks

            if telemetry_sinks._GLOBAL_BATCHED_SINK is not None:
                sink = telemetry_sinks._GLOBAL_BATCHED_SINK
                if sink._flusher_task and not sink._flusher_task.done():
                    sink._flusher_task.cancel()
                telemetry_sinks._GLOBAL_BATCHED_SINK = None

        if "monika.interfaces.dashboard.routes.ws.common" in sys.modules:
            from monika.interfaces.dashboard.routes.ws import common as ws_common

            ws_common._PENDING_WS_RESERVATIONS.clear()

        if "monika.core.telemetry.sinks" in sys.modules:
            from monika.core.telemetry.sinks import set_telemetry_sink

            set_telemetry_sink(None)

        if "monika.domain.market.market_data_bus" in sys.modules:
            from monika.domain.market.market_data_bus import MarketDataBus

            MarketDataBus.reset()

        if "monika.domain.market.candle_ring_buffer" in sys.modules:
            from monika.domain.market.candle_ring_buffer import RingBufferHub

            RingBufferHub.reset()

        if "monika.infrastructure.database.cost_tracker" in sys.modules:
            from monika.infrastructure.database.cost_tracker import CostTracker

            CostTracker.invalidate_cache()

        if "monika.infrastructure.brokers.mt5.broker_time" in sys.modules:
            from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver

            BrokerTimeResolver.reset_cache()

        if "monika.application.analysis.strategies.decay_monitor" in sys.modules:
            from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor

            StrategyDecayMonitor.reset()

        if "monika.application.analysis.prompt.prompt_section_registry" in sys.modules:
            from monika.application.analysis.prompt.prompt_section_registry import PromptSectionRegistry

            if PromptSectionRegistry._instance is not None:
                PromptSectionRegistry._instance._static_sections.clear()
                PromptSectionRegistry._instance._dynamic_contexts.clear()
                PromptSectionRegistry._instance._sections.clear()

        if "monika.application.agent.harness.turn_journal" in sys.modules:
            from monika.application.agent.harness.turn_journal import close_turn_journal

            close_turn_journal()

        if "monika.application.graph.nodes.debate.helpers" in sys.modules:
            from monika.application.graph.nodes.debate.helpers import sync_facade_patches

            sync_facade_patches()

        if "monika.application.execution.service.order_executor" in sys.modules:
            from monika.application.execution.service.order_executor import _EXECUTED_ANALYSIS_IDS

            _EXECUTED_ANALYSIS_IDS.clear()
    finally:
        container_logger.setLevel(prev_container_level)


@pytest.fixture(autouse=True)
def isolate_runtime_environment_and_state(monkeypatch, request):
    """Hermetic isolation for env vars, settings.yaml, DATA_DIR/ESTOP, vault, container, logs, and caches."""
    orig_env = dict(os.environ)
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    nodeid = request.node.nodeid
    if "test_paths.py" not in nodeid and not os.environ.get("MONIKA_CONFIG_DIR"):
        monkeypatch.setenv("MONIKA_CONFIG_DIR", str(_isolated_cfg_root))

    clean_data_dir: Path | None = None
    initial_home = os.environ.get("MONIKA_HOME", "").strip()
    if "test_paths.py" not in nodeid:
        clean_data_dir = _worker_iso_root / f"t{next(_iso_counter)}"

        if "monika.core.paths" in sys.modules:
            import monika.core.paths as core_paths

            monkeypatch.setattr(core_paths, "DATA_DIR", clean_data_dir)

        def _isolated_estop() -> Path:
            cur_home = os.environ.get("MONIKA_HOME", "").strip()
            if cur_home and cur_home != initial_home:
                return Path(cur_home) / "ESTOP"
            return clean_data_dir / "ESTOP"

        if "monika.core.security.estop" in sys.modules:
            import monika.core.security.estop as core_estop_mod

            monkeypatch.setattr(core_estop_mod, "get_estop_file_path", _isolated_estop)
            if "test_trading_safety_and_estop_invariants" not in nodeid:
                monkeypatch.setattr(core_estop_mod, "get_estop_candidate_paths", lambda: [_isolated_estop()])

        if "monika.application.agent.estop" in sys.modules:
            import monika.application.agent.estop as estop_mod

            monkeypatch.setattr(estop_mod, "get_estop_file_path", _isolated_estop)
            if "test_trading_safety_and_estop_invariants" not in nodeid:
                monkeypatch.setattr(estop_mod, "get_estop_candidate_paths", lambda: [_isolated_estop()])

    if "monika.core.security.credential_vault" in sys.modules:
        from monika.core.security.credential_vault import reset_redaction_state_for_testing, vault

        vault_base = clean_data_dir if clean_data_dir is not None else (_worker_iso_root / f"v{next(_iso_counter)}")
        isolated_vault_dir = vault_base / "_isolated_vault"
        monkeypatch.setattr(vault._win_mgr, "available", False, raising=False)
        monkeypatch.setattr(vault._file_vault, "_explicit_vault_path", isolated_vault_dir / "vault.enc", raising=False)
        monkeypatch.setattr(vault._file_vault, "_explicit_key_path", isolated_vault_dir / "vault.key", raising=False)
        monkeypatch.setattr(vault._file_vault, "_initialized", False, raising=False)
        monkeypatch.setattr(vault._file_vault, "_initialized_path", None, raising=False)
        if not any(
            s in nodeid for s in ("test_credential_vault", "test_security_full_coverage", "test_wave1_fail_closed")
        ):
            orig_restrict = type(vault._file_vault)._restrict_file_permissions

            def _skip_icacls_for_isolated_temp(path: Path) -> None:
                try:
                    if path.resolve().is_relative_to(_worker_iso_root.resolve()):
                        return
                except OSError:
                    pass
                orig_restrict(path)

            monkeypatch.setattr(vault._file_vault, "_restrict_file_permissions", _skip_icacls_for_isolated_temp)
        reset_redaction_state_for_testing()

    _reset_singletons()

    ta_logger = logging.getLogger("TradingAgent")
    monika_logger = logging.getLogger("monika")
    prev_ta = (ta_logger.propagate, ta_logger.level)
    prev_m = (monika_logger.propagate, monika_logger.level)
    ta_logger.propagate = True
    monika_logger.propagate = True
    if "caplog" in request.fixturenames:
        ta_logger.setLevel(logging.DEBUG)
        monika_logger.setLevel(logging.DEBUG)

    try:
        yield
    finally:
        ta_logger.propagate, ta_logger.level = prev_ta
        monika_logger.propagate, monika_logger.level = prev_m
        _reset_singletons()
        if "monika.core.security.credential_vault" in sys.modules:
            from monika.core.security.credential_vault import reset_redaction_state_for_testing

            reset_redaction_state_for_testing()
        if "monika.core.telemetry.activity_logger" in sys.modules:
            from monika.core.telemetry.activity_logger import shutdown_logging

            shutdown_logging()
        if clean_data_dir is not None and clean_data_dir.exists():
            shutil.rmtree(clean_data_dir, ignore_errors=True)
        cur_home = os.environ.get("MONIKA_HOME", "").strip()
        if cur_home and cur_home != initial_home:
            with contextlib.suppress(OSError):
                (Path(cur_home) / "ESTOP").unlink(missing_ok=True)
        for k in list(os.environ.keys()):
            if k not in orig_env:
                os.environ.pop(k, None)
        for k, orig_val in orig_env.items():
            if os.environ.get(k) != orig_val:
                os.environ[k] = orig_val


def _clear_provider_pools() -> None:
    if "monika.infrastructure.providers.openrouter" in sys.modules:
        from monika.infrastructure.providers.openrouter import OpenRouterProvider

        OpenRouterProvider._client_pool.clear()
    if "monika.infrastructure.providers.llm_factory" in sys.modules:
        from monika.infrastructure.providers.llm_factory import (
            EndpointBlackhole,
            FallbackClientWrapper,
            ProviderCircuitBreaker,
        )

        FallbackClientWrapper._shared_role_slot_cooldowns.clear()
        FallbackClientWrapper._shared_role_backoff.clear()
        ProviderCircuitBreaker.reset()
        EndpointBlackhole.reset()
        from monika.domain.risk.evaluators._daily_heat_checks import clear_daily_heat_reservations

        clear_daily_heat_reservations()


_ORIG_ASYNCIO_SLEEP = asyncio.sleep
_ORIG_SOCKET_CONNECT = socket.socket.connect
_ORIG_SOCKET_CONNECT_EX = socket.socket.connect_ex
_ORIG_LOOP_CREATE_CONNECTION = asyncio.BaseEventLoop.create_connection
_ORIG_LOOP_SOCK_CONNECT = asyncio.BaseEventLoop.sock_connect
_MT5_BLOCK_ACTIVE = False
_MT5_BLOCKERS_INSTALLED = False
_NET_BLOCK_ACTIVE = False
_NET_BLOCKERS_INSTALLED = False
_CURRENT_NODEID = ""
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "0.0.0.0", "", "::"})
_MT5_BLOCKED_ATTRS = (
    "initialize",
    "login",
    "shutdown",
    "order_send",
    "order_check",
    "account_info",
    "terminal_info",
    "positions_get",
    "orders_get",
    "history_deals_get",
    "history_orders_get",
    "symbol_info",
    "symbol_info_tick",
    "symbol_select",
    "copy_rates_from_pos",
    "copy_rates_range",
    "copy_ticks_from",
    "market_book_get",
    "market_book_add",
    "market_book_release",
)


def _is_loopback_address(address: object) -> bool:
    if isinstance(address, (str, bytes)):
        return True
    if isinstance(address, tuple) and address:
        host = address[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if isinstance(host, str):
            norm = host.strip().lower()
            return norm in _LOOPBACK_HOSTS or norm.startswith("127.")
    return False


def _install_network_blockers_once() -> None:
    global _NET_BLOCKERS_INSTALLED
    if _NET_BLOCKERS_INSTALLED:
        return
    _NET_BLOCKERS_INSTALLED = True

    def _guarded_connect(self: socket.socket, address: object):
        if _NET_BLOCK_ACTIVE and not _is_loopback_address(address):
            raise RuntimeError(
                f"Offline test environment: outbound socket.connect({address!r}) blocked in '{_CURRENT_NODEID}'"
            )
        return _ORIG_SOCKET_CONNECT(self, address)

    def _guarded_connect_ex(self: socket.socket, address: object):
        if _NET_BLOCK_ACTIVE and not _is_loopback_address(address):
            raise RuntimeError(
                f"Offline test environment: outbound socket.connect_ex({address!r}) blocked in '{_CURRENT_NODEID}'"
            )
        return _ORIG_SOCKET_CONNECT_EX(self, address)

    socket.socket.connect = _guarded_connect
    socket.socket.connect_ex = _guarded_connect_ex

    async def _guarded_create_connection(
        self: asyncio.BaseEventLoop, protocol_factory, host=None, port=None, *args, **kwargs
    ):
        if _NET_BLOCK_ACTIVE and host is not None and not _is_loopback_address((host, port)):
            raise RuntimeError(
                f"Offline test environment: outbound asyncio.create_connection({host!r}, {port!r}) blocked in '{_CURRENT_NODEID}'"
            )
        return await _ORIG_LOOP_CREATE_CONNECTION(self, protocol_factory, host, port, *args, **kwargs)

    async def _guarded_sock_connect(self: asyncio.BaseEventLoop, sock: socket.socket, address: object):
        if _NET_BLOCK_ACTIVE and not _is_loopback_address(address):
            raise RuntimeError(
                f"Offline test environment: outbound asyncio.sock_connect({address!r}) blocked in '{_CURRENT_NODEID}'"
            )
        return await _ORIG_LOOP_SOCK_CONNECT(self, sock, address)

    asyncio.BaseEventLoop.create_connection = _guarded_create_connection
    asyncio.BaseEventLoop.sock_connect = _guarded_sock_connect


_ASYNCPG_BLOCKERS_INSTALLED = False


def _install_asyncpg_blockers_once() -> None:
    global _ASYNCPG_BLOCKERS_INSTALLED
    if _ASYNCPG_BLOCKERS_INSTALLED:
        return
    try:
        import asyncpg as _real_asyncpg
    except ImportError:
        _ASYNCPG_BLOCKERS_INSTALLED = True
        return
    if not isinstance(_real_asyncpg, types.ModuleType):
        return
    _ASYNCPG_BLOCKERS_INSTALLED = True

    _orig_connect = _real_asyncpg.connect
    _orig_create_pool = _real_asyncpg.create_pool

    async def _guarded_asyncpg_connect(*args: object, **kwargs: object):
        if _NET_BLOCK_ACTIVE:
            raise RuntimeError(f"Offline test environment: live asyncpg.connect blocked in '{_CURRENT_NODEID}'")
        return await _orig_connect(*args, **kwargs)

    async def _guarded_asyncpg_create_pool(*args: object, **kwargs: object):
        if _NET_BLOCK_ACTIVE:
            raise RuntimeError(f"Offline test environment: live asyncpg.create_pool blocked in '{_CURRENT_NODEID}'")
        return await _orig_create_pool(*args, **kwargs)

    _real_asyncpg.connect = _guarded_asyncpg_connect
    _real_asyncpg.create_pool = _guarded_asyncpg_create_pool


def _install_mt5_blockers_once() -> None:
    global _MT5_BLOCKERS_INSTALLED
    if _MT5_BLOCKERS_INSTALLED:
        return
    try:
        import MetaTrader5 as _real_mt5
    except ImportError:
        _MT5_BLOCKERS_INSTALLED = True
        return
    if not isinstance(_real_mt5, types.ModuleType):
        return
    _MT5_BLOCKERS_INSTALLED = True

    for _mt5_attr in _MT5_BLOCKED_ATTRS:
        if hasattr(_real_mt5, _mt5_attr):
            _orig_fn = getattr(_real_mt5, _mt5_attr)

            def _make_guard(name: str, orig: object):
                def _guarded_mt5(*args: object, **kwargs: object):
                    if _MT5_BLOCK_ACTIVE:
                        raise RuntimeError(
                            f"Offline test environment: unmocked MetaTrader5.{name} blocked in '{_CURRENT_NODEID}'"
                        )
                    return orig(*args, **kwargs)

                return _guarded_mt5

            setattr(_real_mt5, _mt5_attr, _make_guard(_mt5_attr, _orig_fn))


async def _fast_offline_yield(_delay: float) -> None:
    await _ORIG_ASYNCIO_SLEEP(0)


@pytest.fixture(autouse=True)
def protect_external_boundaries(monkeypatch, request):
    """Block live Telegram, external LLM HTTP/OpenAI sockets, MT5 IPC, outbound network, and live DB sessionmaker."""
    global _MT5_BLOCK_ACTIVE, _NET_BLOCK_ACTIVE, _CURRENT_NODEID
    nodeid = request.node.nodeid
    _CURRENT_NODEID = nodeid
    if "test_bot.py" not in nodeid and "test_notifier.py" not in nodeid:
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
        monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "")

    _clear_provider_pools()

    def _make_mock_async_openai(*args, **kwargs):
        inst = MagicMock()
        inst.base_url = kwargs.get("base_url", "https://api.openai.com/v1")
        inst.default_headers = kwargs.get("default_headers", {})
        inst.chat.completions.create = AsyncMock()
        inst.close = AsyncMock()
        return inst

    if "openai" in sys.modules:
        monkeypatch.setattr("openai.AsyncOpenAI", MagicMock(side_effect=_make_mock_async_openai))

    is_live = request.node.get_closest_marker("live") is not None
    is_network = request.node.get_closest_marker("network") is not None
    _install_network_blockers_once()
    _install_asyncpg_blockers_once()
    prev_net = _NET_BLOCK_ACTIVE
    _NET_BLOCK_ACTIVE = not is_live and not is_network

    if _NET_BLOCK_ACTIVE:
        if "monika.infrastructure.providers.gemini_provider" in sys.modules:
            import monika.infrastructure.providers.gemini_provider as gem_mod

            monkeypatch.setattr(
                gem_mod,
                "streaming_request",
                AsyncMock(side_effect=RuntimeError("Offline test environment: live Gemini streaming blocked")),
            )
            monkeypatch.setattr(gem_mod, "fetch_with_retry", AsyncMock(return_value=None))

        if "curl_cffi.requests" in sys.modules:
            import curl_cffi.requests as _cc_req

            def _blocked_cc_req(self, method: str, url: str, *_a: object, **_kw: object):
                if isinstance(url, str) and ("127.0.0.1" in url or "localhost" in url or "[::1]" in url):
                    raise RuntimeError(f"Offline loopback curl_cffi unexpectedly reached: {url}")
                raise RuntimeError(
                    f"Offline test environment: outbound curl_cffi {method} {url!r} blocked in '{nodeid}'"
                )

            async def _blocked_cc_areq(self, method: str, url: str, *_a: object, **_kw: object):
                raise RuntimeError(
                    f"Offline test environment: outbound async curl_cffi {method} {url!r} blocked in '{nodeid}'"
                )

            monkeypatch.setattr(_cc_req.Session, "request", _blocked_cc_req)
            monkeypatch.setattr(_cc_req.AsyncSession, "request", _blocked_cc_areq)

    _install_mt5_blockers_once()
    prev_mt5 = _MT5_BLOCK_ACTIVE
    _MT5_BLOCK_ACTIVE = not is_live

    if not is_live and "monika.infrastructure.brokers.mt5.connection" in sys.modules:
        import monika.infrastructure.brokers.mt5.connection as mt5_conn_mod

        monkeypatch.setattr(mt5_conn_mod, "_reconnect_sleep", _fast_offline_yield)

    if request.node.get_closest_marker("real_sleep") is None:
        if "monika.application.agent.harness.turn_runner" in sys.modules:
            import monika.application.agent.harness.turn_runner as _tr_mod

            monkeypatch.setattr(_tr_mod, "_retry_sleep", _fast_offline_yield)
        if "monika.infrastructure.llm.rate_limiting.gemini_rate_limiter" in sys.modules:
            import monika.infrastructure.llm.rate_limiting.gemini_rate_limiter as _grl_mod

            monkeypatch.setattr(_grl_mod, "_flush_sleep", _fast_offline_yield)

    _install_fast_create_all_once()

    rel_test_path = nodeid.split("::", 1)[0].replace("\\", "/")
    is_e2e_test = rel_test_path.startswith("tests/e2e/")
    if (
        "db_session" not in request.fixturenames
        and "setup_sqlite_concurrency_db" not in request.fixturenames
        and "wal_db_engine" not in request.fixturenames
        and (is_e2e_test or "monika.infrastructure.database.db" in sys.modules)
    ):
        import monika.infrastructure.database.db as database_db

        def safe_get_sessionmaker():
            sm = getattr(database_db, "AsyncSessionLocal", None)
            if sm is not None and not isinstance(sm, database_db._AsyncSessionLocalProxy):
                return sm
            raise RuntimeError(
                f"Implicit DB sessionmaker access blocked (fail-closed) in '{nodeid}'. "
                "Request the `db_session` fixture or mock `AsyncSessionLocal` explicitly."
            )

        monkeypatch.setattr(database_db, "get_sessionmaker", safe_get_sessionmaker)

    try:
        yield
    finally:
        _MT5_BLOCK_ACTIVE = prev_mt5
        _NET_BLOCK_ACTIVE = prev_net
        _clear_provider_pools()
        is_async_node = (
            request.node.get_closest_marker("asyncio") is not None
            or "event_loop" in request.fixturenames
            or inspect.iscoroutinefunction(getattr(request.node, "function", None))
        )
        if is_async_node:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is None:
                try:
                    loop = asyncio.get_event_loop()
                    if not loop.is_closed() and not loop.is_running():
                        pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                        if pending:
                            for t in pending:
                                t.cancel()
                            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                except RuntimeError as exc:
                    logging.getLogger("monika.tests").debug("Event loop cleanup skipped: %s", exc)


_SCHEMA_TEMPLATE_LOCK = threading.Lock()
_SCHEMA_TEMPLATE_CONN: sqlite3.Connection | None = None
_BUILDING_SCHEMA_TEMPLATE = False
_FAST_CREATE_ALL_INSTALLED = False
_FAST_CREATE_ALL_SKIP_FILES = (
    "test_schema_completeness_and_migrations",
    "test_db.py",
    "test_db_core_and_models_full_coverage",
    "test_db_ops_and_migrations_full_coverage",
    "test_sqlite_concurrency_fix",
    "test_layer_contracts",
)
_ORIG_METADATA_CREATE_ALL = None


def _unwrap_sqlite3_conn(dbapi_conn: object) -> sqlite3.Connection | None:
    if isinstance(dbapi_conn, sqlite3.Connection):
        return dbapi_conn
    inner = getattr(dbapi_conn, "_conn", None)
    if isinstance(inner, sqlite3.Connection):
        return inner
    nested = getattr(getattr(dbapi_conn, "_connection", None), "_conn", None)
    if isinstance(nested, sqlite3.Connection):
        return nested
    return None


def _install_fast_create_all_once() -> None:
    """Seed empty SQLite Base.metadata.create_all() calls via worker template backup (~120x faster DDL)."""
    global _FAST_CREATE_ALL_INSTALLED, _ORIG_METADATA_CREATE_ALL
    if _FAST_CREATE_ALL_INSTALLED:
        return
    if "sqlalchemy" not in sys.modules or "monika.infrastructure.database.models" not in sys.modules:
        return
    from sqlalchemy import MetaData

    _FAST_CREATE_ALL_INSTALLED = True
    _ORIG_METADATA_CREATE_ALL = MetaData.create_all

    def _fast_create_all(self, bind, tables=None, checkfirst: bool = True):
        if (
            _BUILDING_SCHEMA_TEMPLATE
            or tables is not None
            or not checkfirst
            or any(tag in _CURRENT_NODEID for tag in _FAST_CREATE_ALL_SKIP_FILES)
        ):
            return _ORIG_METADATA_CREATE_ALL(self, bind, tables=tables, checkfirst=checkfirst)
        if getattr(getattr(bind, "dialect", None), "name", None) != "sqlite":
            return _ORIG_METADATA_CREATE_ALL(self, bind, tables=tables, checkfirst=checkfirst)
        from monika.infrastructure.database.models import Base

        if self is not Base.metadata:
            return _ORIG_METADATA_CREATE_ALL(self, bind, tables=tables, checkfirst=checkfirst)

        def _try_backup_on_conn(sa_conn) -> bool:
            try:
                has_table = sa_conn.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").first()
                if has_table is not None:
                    return False
                dbapi_conn = getattr(getattr(sa_conn, "connection", None), "driver_connection", None)
                if dbapi_conn is None:
                    dbapi_conn = getattr(getattr(sa_conn, "connection", None), "connection", None)
                raw_conn = _unwrap_sqlite3_conn(dbapi_conn)
                if raw_conn is None:
                    return False
                if raw_conn.in_transaction:
                    raw_conn.rollback()
                tpl_conn = _get_worker_schema_template_conn()
                with _SCHEMA_TEMPLATE_LOCK:
                    tpl_conn.backup(raw_conn)
                return True
            except sqlite3.Error, AttributeError, ValueError:
                return False

        if hasattr(bind, "exec_driver_sql"):
            if _try_backup_on_conn(bind):
                return None
            return _ORIG_METADATA_CREATE_ALL(self, bind, tables=tables, checkfirst=checkfirst)
        if hasattr(bind, "connect"):
            with bind.connect() as sa_conn:
                if _try_backup_on_conn(sa_conn):
                    return None
        return _ORIG_METADATA_CREATE_ALL(self, bind, tables=tables, checkfirst=checkfirst)

    MetaData.create_all = _fast_create_all


def _get_worker_schema_template_conn() -> sqlite3.Connection:
    """Create schema ONCE per worker into an in-memory SQLite template connection."""
    global _SCHEMA_TEMPLATE_CONN, _BUILDING_SCHEMA_TEMPLATE
    with _SCHEMA_TEMPLATE_LOCK:
        if _SCHEMA_TEMPLATE_CONN is None:
            from sqlalchemy import create_engine
            from sqlalchemy.pool import StaticPool

            from monika.infrastructure.database.models import Base

            tpl_conn = sqlite3.connect(":memory:", check_same_thread=False)
            sync_eng = create_engine(
                "sqlite://",
                creator=lambda: tpl_conn,
                poolclass=StaticPool,
            )
            _BUILDING_SCHEMA_TEMPLATE = True
            try:
                if _ORIG_METADATA_CREATE_ALL is not None:
                    _ORIG_METADATA_CREATE_ALL(Base.metadata, sync_eng)
                else:
                    Base.metadata.create_all(sync_eng)
            finally:
                _BUILDING_SCHEMA_TEMPLATE = False
            _SCHEMA_TEMPLATE_CONN = tpl_conn
            atexit.register(tpl_conn.close)
        return _SCHEMA_TEMPLATE_CONN


def _configure_sqlite_sync_engine(sync_engine, *, wal_mode: bool = False) -> None:
    """Attach SQLite pragmas and BEGIN IMMEDIATE / DEFERRED transaction hooks matching db.py."""
    from sqlalchemy import event

    @event.listens_for(sync_engine, "connect")
    def _on_connect(dbapi_connection, _connection_record):
        with contextlib.suppress(AttributeError, ValueError):
            dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        if wal_mode:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=60000")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA cache_size=-4000")
        cursor.close()

    @event.listens_for(sync_engine, "begin")
    def _on_begin(conn):
        opts = conn.get_execution_options()
        if opts.get("immediate_write", False):
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            conn.exec_driver_sql("BEGIN DEFERRED")

    from monika.infrastructure.database.db import attach_sqlite_dml_tracker

    attach_sqlite_dml_tracker(sync_engine)


@pytest_asyncio.fixture
async def db_session():
    """Fast async in-memory SQLite session seeded via worker-template sqlite3.Connection.backup()."""
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import StaticPool

    from monika.core.telemetry.sinks import get_telemetry_sink, set_telemetry_sink
    from monika.infrastructure.database.telemetry_sinks import DbTelemetrySink

    tpl_conn = _get_worker_schema_template_conn()
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        echo=False,
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _seed_from_template(dbapi_connection, _connection_record):
        raw_conn = getattr(getattr(dbapi_connection, "_connection", None), "_conn", None)
        if raw_conn is None:
            raw_conn = getattr(getattr(dbapi_connection, "driver_connection", None), "_conn", None)
        if raw_conn is not None:
            with _SCHEMA_TEMPLATE_LOCK:
                tpl_conn.backup(raw_conn)

    _configure_sqlite_sync_engine(engine.sync_engine, wal_mode=False)

    prev_sink = get_telemetry_sink()
    if prev_sink is None:
        set_telemetry_sink(DbTelemetrySink())

    async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with async_session() as session:
            yield session
    finally:
        set_telemetry_sink(prev_sink)
        await engine.dispose()


@pytest_asyncio.fixture
async def wal_db_engine(tmp_path: Path):
    """File-backed WAL-mode SQLite AsyncEngine for multi-connection concurrency tests."""
    from sqlalchemy.ext.asyncio import create_async_engine

    db_file = tmp_path / "wal_concurrency.db"
    tpl_conn = _get_worker_schema_template_conn()
    dst_conn = sqlite3.connect(db_file)
    try:
        with _SCHEMA_TEMPLATE_LOCK:
            tpl_conn.backup(dst_conn)
    finally:
        dst_conn.close()

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        echo=False,
        pool_size=5,
        max_overflow=5,
        pool_timeout=15.0,
        pool_pre_ping=True,
        connect_args={"timeout": 60.0},
    )
    _configure_sqlite_sync_engine(engine.sync_engine, wal_mode=True)
    try:
        yield engine
    finally:
        await engine.dispose()


def create_mock_async_session():
    """Create a compliant AsyncSession stub avoiding unawaited coroutine warnings for sync methods."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.add_all = MagicMock()
    mock_session.delete = MagicMock()
    mock_session.expunge = MagicMock()
    mock_session.expunge_all = MagicMock()
    mock_session.refresh = AsyncMock()
    mock_session.commit = AsyncMock()
    mock_session.rollback = AsyncMock()
    mock_session.flush = AsyncMock()
    mock_session.close = AsyncMock()
    mock_nested = AsyncMock()
    mock_nested.__aenter__.return_value = mock_nested
    mock_nested.__aexit__.return_value = None
    mock_session.begin_nested = MagicMock(return_value=mock_nested)
    mock_bind = MagicMock()
    mock_bind.dialect.name = "postgresql"
    mock_session.get_bind = MagicMock(return_value=mock_bind)
    mock_session.bind = mock_bind
    mock_res = MagicMock()
    mock_res.scalar_one_or_none.return_value = None
    mock_res.scalars.return_value.all.return_value = []
    mock_res.scalars.return_value.first.return_value = None
    mock_res.scalars.return_value.one_or_none.return_value = None
    mock_res.scalar.return_value = None
    mock_res.all.return_value = []
    mock_res.first.return_value = None
    mock_res.mappings.return_value.all.return_value = []
    mock_session.execute = AsyncMock(return_value=mock_res)
    mock_session.scalar = AsyncMock(return_value=None)
    mock_session.scalars = AsyncMock(return_value=mock_res.scalars.return_value)
    mock_session.get = AsyncMock(return_value=None)
    mock_session.__aenter__.return_value = mock_session
    mock_session.__aexit__.return_value = None
    return mock_session


@pytest.fixture
def mock_async_session():
    return create_mock_async_session()
