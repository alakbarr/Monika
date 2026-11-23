import sys
from pathlib import Path

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

if "six" not in sys.modules:
    try:
        import six

        _ = six
    except ImportError:
        import types

        six_mod = types.ModuleType("six")
        moves_mod = types.ModuleType("six.moves")
        setattr(moves_mod, "zip", zip)
        setattr(moves_mod, "xrange", range)
        setattr(six_mod, "moves", moves_mod)
        sys.modules["six"] = six_mod
        sys.modules["six.moves"] = moves_mod

import monika
import monika.infrastructure.database.models
import monika.application.services.technical_indicator_service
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
from monika.application.analysis.strategies.evidence_store import EvidenceStore
from monika.infrastructure.notifications.telegram_notifier import AgentNotifier
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.repositories.pattern_similarity_repository import (
    SqlAlchemyPatternSimilarityRepository,
)
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository

register_evidence_store_factory(lambda: EvidenceStore())


def _test_notifier_factory():
    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

    return AgentNotifier()


register_notifier(_test_notifier_factory)
register_event_publisher(TradingEventStore)
register_session_factory(get_session)
register_risk_data_provider_factory(
    lambda session=None, settings=None: SqlAlchemyRiskRepository(session=session, settings=settings)
)
register_pattern_similarity_repository(
    lambda session=None, settings=None: SqlAlchemyPatternSimilarityRepository(session=session, settings=settings)
)

from monika.application.validation.data_validator import validate_data_freshness
from monika.application.analytics.paper_tracker import PaperTracker
from monika.domain.market.playbook_screener import PlaybookRegistry
from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository

register_data_freshness_validator(validate_data_freshness)
register_suspended_symbols_provider(lambda settings=None: PaperTracker(settings))
_DEFAULT_PB_REPO = PlaybookCatalogRepository()
PlaybookRegistry.set_repository(_DEFAULT_PB_REPO)
register_playbook_catalog_repository(_DEFAULT_PB_REPO)

from monika.domain.indicators.alpha_zoo.registry import FactorRegistry
from monika.infrastructure.adapters.auth_mcp_adapter import FileAlphaCatalogAdapter

FactorRegistry.configure_catalog_port(FileAlphaCatalogAdapter())

import os

import tempfile

os.environ.setdefault("PTB_TIMEDELTA", "1")
_test_rt_dir = os.path.join(tempfile.gettempdir(), "monika_test_runtime_data")
os.makedirs(_test_rt_dir, exist_ok=True)
os.environ.setdefault("MONIKA_RUNTIME_DATA_DIR", _test_rt_dir)
_cache_dir = os.path.join(tempfile.gettempdir(), "monika_test_cache", "matplotlib")
os.makedirs(_cache_dir, exist_ok=True)
os.environ.setdefault("MPLCONFIGDIR", _cache_dir)

import atexit
import shutil

_isolated_cfg_root = Path(tempfile.mkdtemp(prefix="monika_test_cfg_"))
_isolated_example_cfg = _repo_root / "config" / "settings.example.yaml"
if _isolated_example_cfg.is_file():
    shutil.copy2(_isolated_example_cfg, _isolated_cfg_root / "settings.yaml")
os.environ.setdefault("MONIKA_CONFIG_DIR", str(_isolated_cfg_root))
atexit.register(shutil.rmtree, _isolated_cfg_root, ignore_errors=True)

from monika.application.bootstrap import ensure_infra_ports_registered

ensure_infra_ports_registered()

import _thread
import threading
import faulthandler
import asyncio
import sys
import warnings
import pytest
import pytest_asyncio
from hypothesis import HealthCheck, settings as hypothesis_settings

hypothesis_settings.register_profile(
    "ci",
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
hypothesis_settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "ci"))

try:
    import asyncpg.connection

    def _safe_clean_tasks(self):
        if hasattr(self, "_cancellations") and self._cancellations:
            for fut in list(self._cancellations):
                if not fut.done():
                    fut.cancel()
                    coro = getattr(fut, "get_coro", lambda: None)()
                    if coro is not None:
                        try:
                            coro.close()
                        except Exception:
                            pass
            self._cancellations.clear()

    asyncpg.connection.Connection._clean_tasks = _safe_clean_tasks

    _orig_conn_del = getattr(asyncpg.connection.Connection, "__del__", None)

    def _safe_conn_del(self):
        try:
            _safe_clean_tasks(self)
        except Exception:
            pass
        if _orig_conn_del:
            try:
                _orig_conn_del(self)
            except Exception:
                pass

    asyncpg.connection.Connection.__del__ = _safe_conn_del

    _orig_cancel_cmd = getattr(asyncpg.connection.Connection, "_cancel_current_command", None)
    if _orig_cancel_cmd is not None:

        def _safe_cancel_current_command(self, waiter):
            if hasattr(self, "_loop") and (self._loop.is_closed() or not self._loop.is_running()):
                coro = self._cancel(waiter)
                if coro:
                    try:
                        coro.close()
                    except Exception:
                        pass
                return
            if callable(_orig_cancel_cmd):
                _orig_cancel_cmd(self, waiter)

        setattr(asyncpg.connection.Connection, "_cancel_current_command", _safe_cancel_current_command)
except Exception:
    pass


# (pytest-asyncio loop factory handled by pytest-asyncio default configuration)

if sys.platform == "win32":
    try:
        from asyncio.proactor_events import _ProactorBasePipeTransport

        _orig_pipe_del = getattr(_ProactorBasePipeTransport, "__del__", None)
        if _orig_pipe_del is not None:

            def _safe_pipe_del(self):
                if callable(_orig_pipe_del):
                    try:
                        _orig_pipe_del(self)
                    except ValueError, OSError:
                        pass

            _ProactorBasePipeTransport.__del__ = _safe_pipe_del
    except Exception:
        pass


@pytest.fixture(autouse=True)
def test_timeout_watchdog(request):
    """Ensure no test hangs indefinitely; interrupts after 30s with full thread traceback."""
    interrupted = threading.Event()
    test_node = request.node.nodeid

    def on_timeout():
        interrupted.set()
        sys.stderr.write(f"\n[WATCHDOG TIMEOUT] Test exceeded 30s limit: {test_node}\n")
        try:
            faulthandler.dump_traceback(file=sys.stderr)
        except Exception:
            pass
        _thread.interrupt_main()

    timeout_secs = 60.0 if os.environ.get("CI") else 30.0
    timer = threading.Timer(timeout_secs, on_timeout)
    timer.daemon = True
    timer.start()
    try:
        yield
    except KeyboardInterrupt:
        if interrupted.is_set():
            pytest.fail(f"Test exceeded 30s execution limit (stuck/hanging detected): {test_node}")
        raise
    finally:
        timer.cancel()


@pytest.fixture(autouse=True)
def isolate_risk_port_registry():
    """Preserve and restore RiskPortRegistry baseline state to prevent cross-test pollution."""
    from monika.domain.ports import RiskPortRegistry

    snapshot = {k: getattr(RiskPortRegistry, k) for k in dir(RiskPortRegistry) if not k.startswith("_")}
    yield
    for k, v in snapshot.items():
        setattr(RiskPortRegistry, k, v)


@pytest.fixture(autouse=True)
def isolate_llm_circuit_breakers():
    """Ensure in-memory circuit breakers and model blacklists do not leak across tests."""
    try:
        from monika.infrastructure.providers.llm_factory import EndpointBlackhole, ProviderCircuitBreaker

        ProviderCircuitBreaker.reset()
        EndpointBlackhole.reset()
    except Exception:
        pass
    yield
    try:
        from monika.infrastructure.providers.llm_factory import EndpointBlackhole, ProviderCircuitBreaker

        ProviderCircuitBreaker.reset()
        EndpointBlackhole.reset()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def protect_live_db_from_test_activity_logs(monkeypatch):
    """
    Mencegah seluruh unit test memanggil database live untuk ActivityLog saat session=None.
    Jika test membutuhkan pengujian save ActivityLog, test tersebut harus menyediakan db_session / mock_session.
    """
    try:
        from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop

        if hasattr(UnifiedAgentLoop, "_log_tool_call"):
            orig_log = UnifiedAgentLoop._log_tool_call

            async def guarded_log(self, session, *args, **kwargs):
                if session is None:
                    return None
                return await orig_log(self, session, *args, **kwargs)

            monkeypatch.setattr(UnifiedAgentLoop, "_log_tool_call", guarded_log)
    except Exception:
        pass

    try:
        from unittest.mock import Mock
        import monika.infrastructure.database.db as database_db
        from monika.infrastructure.providers.base_provider import BaseLLMClient

        orig_llm_log = BaseLLMClient._log_tool_call

        async def guarded_llm_log(self, session, *args, **kwargs):
            if not isinstance(database_db.get_session, Mock):
                return None
            return await orig_llm_log(self, session, *args, **kwargs)

        monkeypatch.setattr(BaseLLMClient, "_log_tool_call", guarded_llm_log)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def protect_live_db_from_test_token_logs(monkeypatch):
    """
    Mencegah seluruh unit test menulis record token_usage_log ke database live.
    Jika test membutuhkan pengujian save_token_usage, test tersebut harus menyediakan mock_session.
    """
    try:
        from monika.infrastructure.providers.base_provider import BaseLLMClient

        orig_save = BaseLLMClient._save_token_usage

        async def guarded_save(self, *args, **kwargs):
            if "session" not in kwargs or kwargs.get("session") is None:
                return None
            return await orig_save(self, *args, **kwargs)

        monkeypatch.setattr(BaseLLMClient, "_save_token_usage", guarded_save)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def protect_live_telegram_in_tests(monkeypatch, request):
    """
    Mencegah seluruh unit test memicu socket / HTTP request / transport leak ke live Telegram API.
    Kecuali test_bot.py yang secara eksplisit menguji TelegramBot integration/mocking.
    """
    if "test_bot.py" in request.node.nodeid or "test_notifier.py" in request.node.nodeid:
        return
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "")

    from monika.domain.ports import register_notifier

    def _isolated_notifier_factory():
        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

        return AgentNotifier()

    register_notifier(_isolated_notifier_factory)


@pytest.fixture(autouse=True)
def protect_llm_provider_network_and_pools(monkeypatch, request):
    """
    Mencegah provider LLM (OpenRouter, OpenAI, Gemini, dll.) menginstansiasi transport jaringan nyata
    dan membersihkan client pool antar pengujian untuk mencegah kebocoran socket / transport unclosed.
    """
    try:
        from monika.infrastructure.providers.openrouter_provider import OpenRouterProvider

        OpenRouterProvider._client_pool.clear()
    except Exception:
        pass

    try:
        from monika.infrastructure.providers.llm_factory import FallbackClientWrapper

        FallbackClientWrapper._shared_role_slot_cooldowns.clear()
    except Exception:
        pass

    try:
        from unittest.mock import MagicMock, AsyncMock

        def make_mock_async_openai(*args, **kwargs):
            mock_inst = MagicMock()
            mock_inst.base_url = kwargs.get("base_url", "https://api.openai.com/v1")
            mock_inst.default_headers = kwargs.get("default_headers", {})
            mock_inst.chat.completions.create = AsyncMock()
            mock_inst.close = AsyncMock()
            return mock_inst

        monkeypatch.setattr("openai.AsyncOpenAI", MagicMock(side_effect=make_mock_async_openai))
    except Exception:
        pass

    is_live_or_network = (
        request.node.get_closest_marker("live") is not None or request.node.get_closest_marker("network") is not None
    )
    if not is_live_or_network:
        try:
            from unittest.mock import AsyncMock
            import monika.infrastructure.providers.gemini_provider as gem_mod

            monkeypatch.setattr(
                gem_mod,
                "streaming_request",
                AsyncMock(side_effect=RuntimeError("Offline test environment: live Gemini streaming blocked")),
            )
            monkeypatch.setattr(
                gem_mod,
                "fetch_with_retry",
                AsyncMock(return_value=None),
            )
        except Exception:
            pass

    yield

    try:
        from monika.infrastructure.providers.openrouter_provider import OpenRouterProvider

        OpenRouterProvider._client_pool.clear()
    except Exception:
        pass

    try:
        from monika.infrastructure.providers.llm_factory import FallbackClientWrapper

        FallbackClientWrapper._shared_role_slot_cooldowns.clear()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def reset_service_container():
    """
    Reset singleton ServiceContainer sebelum dan sesudah setiap unit test
    untuk menjamin isolasi konfigurasi dan dependensi hermetik (AGENTS.md §5.6).
    """
    try:
        from monika.core.container import ServiceContainer

        ServiceContainer.reset()
    except Exception:
        pass

    try:
        from monika.core.telemetry.sinks import set_telemetry_sink
        from monika.infrastructure.database import telemetry_sinks

        if telemetry_sinks._GLOBAL_BATCHED_SINK is not None:
            sink = telemetry_sinks._GLOBAL_BATCHED_SINK
            if sink._flusher_task and not sink._flusher_task.done():
                sink._flusher_task.cancel()
            telemetry_sinks._GLOBAL_BATCHED_SINK = None
        set_telemetry_sink(None)
    except Exception:
        pass

    yield

    try:
        from monika.core.container import ServiceContainer

        ServiceContainer.reset()
    except Exception:
        pass

    try:
        from monika.core.telemetry.sinks import set_telemetry_sink
        from monika.infrastructure.database import telemetry_sinks

        if telemetry_sinks._GLOBAL_BATCHED_SINK is not None:
            sink = telemetry_sinks._GLOBAL_BATCHED_SINK
            if sink._flusher_task and not sink._flusher_task.done():
                sink._flusher_task.cancel()
            telemetry_sinks._GLOBAL_BATCHED_SINK = None
        set_telemetry_sink(None)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def drain_orphan_async_tasks():
    """Drain any lingering background async tasks before event loop teardown."""
    yield
    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = asyncio.get_event_loop()
        if not loop.is_closed() and not loop.is_running():
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            if pending:
                for t in pending:
                    t.cancel()
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
    except RuntimeError, Exception:
        pass


@pytest.fixture(autouse=True)
def isolate_environment_mutations():
    """Protect process environment from direct in-place mutations during tests."""
    orig_env = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(orig_env)


@pytest.fixture(autouse=True)
def isolate_dashboard_credentials_in_tests(monkeypatch):
    """
    Mencegah kebocoran kredensial DASHBOARD_API_KEYS dari .env lokal ke test client (AGENTS.md §5.6).
    Memungkinkan unit test default mengakses localhost tanpa 401 Unauthorized.
    """
    monkeypatch.setenv("DASHBOARD_API_KEY", "")
    monkeypatch.setenv("DASHBOARD_API_KEYS", "")


@pytest.fixture(autouse=True)
def isolate_disk_kill_switch_flag(monkeypatch, tmp_path_factory, request):
    """
    Mencegah file flag kill switch lokal pada disk (data/kill_switch.flag)
    dan file sentinel ESTOP mempolusi unit test (AGENTS.md §5.6).
    Mengarahkan DATA_DIR dan sentinel ESTOP ke direktori sementara yang bersih.
    """
    if "test_paths.py" in request.node.nodeid:
        yield
        return

    import os
    import monika.application.agent.estop as estop_mod
    import monika.core.paths as core_paths
    import monika.core.security.estop as core_estop_mod

    clean_data_dir = tmp_path_factory.mktemp("isolated_data")
    monkeypatch.setattr(core_paths, "DATA_DIR", clean_data_dir)

    initial_monika_home = os.environ.get("MONIKA_HOME", "").strip()

    def _isolated_estop_file() -> Path:
        current_monika_home = os.environ.get("MONIKA_HOME", "").strip()
        if current_monika_home and current_monika_home != initial_monika_home:
            return Path(current_monika_home) / "ESTOP"
        return clean_data_dir / "ESTOP"

    monkeypatch.setattr(core_estop_mod, "get_estop_file_path", _isolated_estop_file)
    monkeypatch.setattr(estop_mod, "get_estop_file_path", _isolated_estop_file)
    if "test_trading_safety_and_estop_invariants" not in request.node.nodeid:
        monkeypatch.setattr(
            core_estop_mod,
            "get_estop_candidate_paths",
            lambda: [_isolated_estop_file()],
        )
        monkeypatch.setattr(
            estop_mod,
            "get_estop_candidate_paths",
            lambda: [_isolated_estop_file()],
        )

    try:
        yield
    finally:
        (clean_data_dir / "ESTOP").unlink(missing_ok=True)
        current_monika_home = os.environ.get("MONIKA_HOME", "").strip()
        if current_monika_home and current_monika_home != initial_monika_home:
            (Path(current_monika_home) / "ESTOP").unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def allow_tradingagent_log_propagation():
    """Memastikan log dari hierarki logger TradingAgent dan monika merambat ke root logger untuk caplog pytest."""
    import logging

    ta_logger = logging.getLogger("TradingAgent")
    monika_logger = logging.getLogger("monika")
    prev_propagate = ta_logger.propagate
    prev_level = ta_logger.level
    prev_m_propagate = monika_logger.propagate
    prev_m_level = monika_logger.level

    ta_logger.propagate = True
    ta_logger.setLevel(logging.DEBUG)
    monika_logger.propagate = True
    monika_logger.setLevel(logging.DEBUG)
    yield
    ta_logger.propagate = prev_propagate
    ta_logger.setLevel(prev_level)
    monika_logger.propagate = prev_m_propagate
    monika_logger.setLevel(prev_m_level)


import pytest_asyncio


@pytest.fixture(autouse=True)
def isolate_repo_local_settings_in_tests(monkeypatch, request):
    """Prevent untracked/gitignored developer config/settings.yaml from leaking into unit tests (AGENTS.md §5.6)."""
    if "test_paths.py" in request.node.nodeid:
        return
    if not os.environ.get("MONIKA_CONFIG_DIR"):
        monkeypatch.setenv("MONIKA_CONFIG_DIR", str(_isolated_cfg_root))


@pytest_asyncio.fixture
async def db_session():
    """Async database session fixture using in-memory SQLite."""
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
    from monika.core.telemetry.sinks import get_telemetry_sink, set_telemetry_sink
    from monika.infrastructure.database.models import Base
    from monika.infrastructure.database.telemetry_sinks import DbTelemetrySink

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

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


from unittest.mock import AsyncMock, MagicMock


def create_mock_async_session():
    """Create a fully compliant AsyncSession mock that avoids unawaited coroutine warnings for sync methods."""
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


@pytest.fixture(autouse=True)
def protect_live_database_in_tests(monkeypatch, request):
    """
    Mencegah seluruh unit test memicu koneksi socket asyncpg ke live PostgreSQL port 5432
    kecuali jika pengujian secara eksplisit meminta fixture `db_session`.
    """
    if "db_session" in request.fixturenames or "setup_sqlite_concurrency_db" in request.fixturenames:
        return

    try:
        import monika.infrastructure.database.db as database_db

        def make_mock_session(*args, **kwargs):
            return create_mock_async_session()

        def safe_get_sessionmaker():
            sm = getattr(database_db, "AsyncSessionLocal", None)
            if sm is not None and not isinstance(sm, database_db._AsyncSessionLocalProxy):
                return sm
            return make_mock_session

        monkeypatch.setattr(database_db, "get_sessionmaker", safe_get_sessionmaker)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def reset_executed_analysis_ids():
    """Ensure in-memory executed analysis cache is cleanly reset between test runs."""
    yield
    try:
        from monika.application.execution.execution_service import _EXECUTED_ANALYSIS_IDS

        _EXECUTED_ANALYSIS_IDS.clear()
    except Exception:
        pass
    try:
        from monika.application.analytics.paper_tracker import _SL_UPDATED_AT

        _SL_UPDATED_AT.clear()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def isolate_market_data_bus():
    """Ensure in-memory MarketDataBus and RingBufferHub singletons do not leak across tests."""
    try:
        from monika.domain.market.candle_ring_buffer import RingBufferHub
        from monika.domain.market.market_data_bus import MarketDataBus

        MarketDataBus.reset()
        RingBufferHub.reset()
    except Exception:
        pass
    yield
    try:
        from monika.domain.market.candle_ring_buffer import RingBufferHub
        from monika.domain.market.market_data_bus import MarketDataBus

        MarketDataBus.reset()
        RingBufferHub.reset()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def isolate_prompt_section_registry():
    """Ensure PromptSectionRegistry singleton does not leak registered sections across tests."""

    def _clear() -> None:
        try:
            from monika.application.analysis.prompt.prompt_section_registry import PromptSectionRegistry

            if PromptSectionRegistry._instance is not None:
                PromptSectionRegistry._instance._static_sections.clear()
                PromptSectionRegistry._instance._dynamic_contexts.clear()
                PromptSectionRegistry._instance._sections.clear()
        except Exception:
            pass

    _clear()
    yield
    _clear()


@pytest.fixture(autouse=True)
def isolate_credential_vault_and_logging(monkeypatch, tmp_path):
    """Isolate global CredentialVault caches, OS/file backends, and logging handlers between tests."""
    from monika.core.security.credential_vault import reset_redaction_state_for_testing, vault
    from monika.core.telemetry.activity_logger import shutdown_logging

    isolated_vault_dir = tmp_path / "_isolated_vault"
    monkeypatch.setattr(vault._win_mgr, "available", False, raising=False)
    monkeypatch.setattr(vault._file_vault, "_explicit_vault_path", isolated_vault_dir / "vault.enc", raising=False)
    monkeypatch.setattr(vault._file_vault, "_explicit_key_path", isolated_vault_dir / "vault.key", raising=False)
    monkeypatch.setattr(vault._file_vault, "_initialized", False, raising=False)
    monkeypatch.setattr(vault._file_vault, "_initialized_path", None, raising=False)

    reset_redaction_state_for_testing()
    yield
    reset_redaction_state_for_testing()
    shutdown_logging()


@pytest.fixture(autouse=True)
def isolate_cost_tracker():
    """Ensure CostTracker global pause cache does not leak across tests."""
    from monika.infrastructure.database.cost_tracker import CostTracker

    CostTracker.invalidate_cache()
    yield
    CostTracker.invalidate_cache()


@pytest.fixture(autouse=True)
def isolate_strategy_decay_monitor():
    """Ensure StrategyDecayMonitor singleton state (_db_load_failed/_health_map) does not leak across tests."""
    from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor

    StrategyDecayMonitor.reset()
    yield
    StrategyDecayMonitor.reset()
