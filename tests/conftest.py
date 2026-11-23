import asyncio
import atexit
import logging
import os
import shutil
import sys
import tempfile
import threading
import faulthandler
import _thread
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from hypothesis import HealthCheck, settings as hypothesis_settings

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

import monika
import monika.infrastructure.database.models
import monika.application.services.technical_indicator_service

_PRELOADED_TEST_MODULES = (
    monika,
    monika.infrastructure.database.models,
    monika.application.services.technical_indicator_service,
)
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.core.telemetry.activity_logger import configure_suppressed_logger
from monika.domain.indicators.alpha_zoo.registry import FactorRegistry
from monika.domain.market.playbook_screener import PlaybookRegistry
from monika.infrastructure.adapters.auth_mcp_adapter import FileAlphaCatalogAdapter
from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository

configure_suppressed_logger()


def _test_notifier_factory():
    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

    return AgentNotifier()


def _register_test_ports() -> None:
    """Register baseline infra/repo test ports without overriding per-test regime/threshold mocks."""
    from monika.application.analysis.strategies.evidence_store import EvidenceStore
    from monika.application.analytics.paper_tracker import PaperTracker
    from monika.application.validation.data_validator import validate_data_freshness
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
    from monika.infrastructure.database.db import get_session
    from monika.infrastructure.database.event_store import TradingEventStore
    from monika.infrastructure.database.repositories.pattern_similarity_repository import (
        SqlAlchemyPatternSimilarityRepository,
    )
    from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository

    ensure_infra_ports_registered()
    register_evidence_store_factory(lambda: EvidenceStore())
    register_notifier(_test_notifier_factory)
    register_event_publisher(TradingEventStore)
    register_session_factory(get_session)
    register_risk_data_provider_factory(
        lambda session=None, settings=None: SqlAlchemyRiskRepository(session=session, settings=settings)
    )
    register_pattern_similarity_repository(
        lambda session=None, settings=None: SqlAlchemyPatternSimilarityRepository(session=session, settings=settings)
    )
    register_data_freshness_validator(validate_data_freshness)
    register_suspended_symbols_provider(lambda settings=None: PaperTracker(settings))
    pb_repo = PlaybookCatalogRepository()
    PlaybookRegistry.set_repository(pb_repo)
    register_playbook_catalog_repository(pb_repo)


os.environ.setdefault("PTB_TIMEDELTA", "1")
_test_rt_dir = os.path.join(tempfile.gettempdir(), "monika_test_runtime_data")
os.makedirs(_test_rt_dir, exist_ok=True)
os.environ.setdefault("MONIKA_RUNTIME_DATA_DIR", _test_rt_dir)
_cache_dir = os.path.join(tempfile.gettempdir(), "monika_test_cache", "matplotlib")
os.makedirs(_cache_dir, exist_ok=True)
os.environ.setdefault("MPLCONFIGDIR", _cache_dir)

_isolated_cfg_root = Path(tempfile.mkdtemp(prefix="monika_test_cfg_"))
_isolated_example_cfg = _repo_root / "config" / "settings.example.yaml"
if _isolated_example_cfg.is_file():
    shutil.copy2(_isolated_example_cfg, _isolated_cfg_root / "settings.yaml")
os.environ.setdefault("MONIKA_CONFIG_DIR", str(_isolated_cfg_root))
atexit.register(shutil.rmtree, _isolated_cfg_root, ignore_errors=True)

FactorRegistry.configure_catalog_port(FileAlphaCatalogAdapter())
_register_test_ports()

hypothesis_settings.register_profile(
    "ci",
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
hypothesis_settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "ci"))


@pytest.fixture(autouse=True)
def per_test_timeout_watchdog(request):
    """Ensure no test hangs indefinitely; interrupts after 30s (60s CI) with traceback."""
    interrupted = threading.Event()
    test_node = request.node.nodeid

    def on_timeout():
        interrupted.set()
        sys.stderr.write(f"\n[WATCHDOG TIMEOUT] Test exceeded limit: {test_node}\n")
        try:
            faulthandler.dump_traceback(file=sys.stderr)
        except OSError:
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
            pytest.fail(f"Test exceeded {timeout_secs:.0f}s execution limit (stuck/hanging detected): {test_node}")
        raise
    finally:
        timer.cancel()


@pytest.fixture(autouse=True)
def isolate_runtime_environment_and_state(monkeypatch, tmp_path, tmp_path_factory, request):
    """Hermetic isolation for env vars, settings.yaml, DATA_DIR/ESTOP, vault, container, logs, and caches."""
    orig_env = dict(os.environ)
    monkeypatch.setenv("DASHBOARD_API_KEY", "")
    monkeypatch.setenv("DASHBOARD_API_KEYS", "")

    nodeid = request.node.nodeid
    if "test_paths.py" not in nodeid and not os.environ.get("MONIKA_CONFIG_DIR"):
        monkeypatch.setenv("MONIKA_CONFIG_DIR", str(_isolated_cfg_root))

    clean_data_dir = None
    initial_home = os.environ.get("MONIKA_HOME", "").strip()
    if "test_paths.py" not in nodeid:
        import monika.application.agent.estop as estop_mod
        import monika.core.paths as core_paths
        import monika.core.security.estop as core_estop_mod

        clean_data_dir = tmp_path_factory.mktemp("isolated_data")
        monkeypatch.setattr(core_paths, "DATA_DIR", clean_data_dir)

        def _isolated_estop() -> Path:
            cur_home = os.environ.get("MONIKA_HOME", "").strip()
            if cur_home and cur_home != initial_home:
                return Path(cur_home) / "ESTOP"
            return clean_data_dir / "ESTOP"

        monkeypatch.setattr(core_estop_mod, "get_estop_file_path", _isolated_estop)
        monkeypatch.setattr(estop_mod, "get_estop_file_path", _isolated_estop)
        if "test_trading_safety_and_estop_invariants" not in nodeid:
            monkeypatch.setattr(core_estop_mod, "get_estop_candidate_paths", lambda: [_isolated_estop()])
            monkeypatch.setattr(estop_mod, "get_estop_candidate_paths", lambda: [_isolated_estop()])

    ta_logger = logging.getLogger("TradingAgent")
    monika_logger = logging.getLogger("monika")
    prev_ta = (ta_logger.propagate, ta_logger.level)
    prev_m = (monika_logger.propagate, monika_logger.level)
    ta_logger.propagate = True
    ta_logger.setLevel(logging.DEBUG)
    monika_logger.propagate = True
    monika_logger.setLevel(logging.DEBUG)

    from monika.core.security.credential_vault import reset_redaction_state_for_testing, vault
    from monika.core.telemetry.activity_logger import shutdown_logging

    isolated_vault_dir = tmp_path / "_isolated_vault"
    monkeypatch.setattr(vault._win_mgr, "available", False, raising=False)
    monkeypatch.setattr(vault._file_vault, "_explicit_vault_path", isolated_vault_dir / "vault.enc", raising=False)
    monkeypatch.setattr(vault._file_vault, "_explicit_key_path", isolated_vault_dir / "vault.key", raising=False)
    monkeypatch.setattr(vault._file_vault, "_initialized", False, raising=False)
    monkeypatch.setattr(vault._file_vault, "_initialized_path", None, raising=False)
    reset_redaction_state_for_testing()

    def _reset_singletons() -> None:
        from monika.core.container import ServiceContainer
        from monika.core.telemetry.sinks import set_telemetry_sink
        from monika.domain.ports import RiskPortRegistry
        from monika.infrastructure.database import telemetry_sinks
        from monika.domain.market.candle_ring_buffer import RingBufferHub
        from monika.domain.market.market_data_bus import MarketDataBus
        from monika.application.analysis.prompt.prompt_section_registry import PromptSectionRegistry
        from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor
        from monika.infrastructure.database.cost_tracker import CostTracker

        from monika.application.analytics.paper_position_book import PaperPositionBook
        from monika.infrastructure.llm.rate_limiting.claude_rate_limiter import ClaudeRateLimiter

        ServiceContainer.reset()
        RiskPortRegistry.reset()
        _register_test_ports()
        PaperPositionBook.clear_all_sl_watermarks()
        ClaudeRateLimiter.reset()
        if telemetry_sinks._GLOBAL_BATCHED_SINK is not None:
            sink = telemetry_sinks._GLOBAL_BATCHED_SINK
            if sink._flusher_task and not sink._flusher_task.done():
                sink._flusher_task.cancel()
            telemetry_sinks._GLOBAL_BATCHED_SINK = None
        set_telemetry_sink(None)
        MarketDataBus.reset()
        RingBufferHub.reset()
        CostTracker.invalidate_cache()
        StrategyDecayMonitor.reset()
        if PromptSectionRegistry._instance is not None:
            PromptSectionRegistry._instance._static_sections.clear()
            PromptSectionRegistry._instance._dynamic_contexts.clear()
            PromptSectionRegistry._instance._sections.clear()

    _reset_singletons()
    try:
        yield
    finally:
        _reset_singletons()
        reset_redaction_state_for_testing()
        shutdown_logging()
        ta_logger.propagate, ta_logger.level = prev_ta
        monika_logger.propagate, monika_logger.level = prev_m
        if clean_data_dir is not None:
            (clean_data_dir / "ESTOP").unlink(missing_ok=True)
            cur_home = os.environ.get("MONIKA_HOME", "").strip()
            if cur_home and cur_home != initial_home:
                (Path(cur_home) / "ESTOP").unlink(missing_ok=True)
        os.environ.clear()
        os.environ.update(orig_env)


@pytest.fixture(autouse=True)
def protect_external_boundaries(monkeypatch, request):
    """Block live Telegram, external LLM HTTP/OpenAI sockets, and live DB sessionmaker unless opted in."""
    nodeid = request.node.nodeid
    if "test_bot.py" not in nodeid and "test_notifier.py" not in nodeid:
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
        monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "")

    from monika.infrastructure.providers.llm_factory import (
        EndpointBlackhole,
        FallbackClientWrapper,
        ProviderCircuitBreaker,
    )
    from monika.infrastructure.providers.openrouter_provider import OpenRouterProvider

    OpenRouterProvider._client_pool.clear()
    FallbackClientWrapper._shared_role_slot_cooldowns.clear()
    FallbackClientWrapper._shared_role_backoff.clear()
    ProviderCircuitBreaker.reset()
    EndpointBlackhole.reset()

    def _make_mock_async_openai(*args, **kwargs):
        inst = MagicMock()
        inst.base_url = kwargs.get("base_url", "https://api.openai.com/v1")
        inst.default_headers = kwargs.get("default_headers", {})
        inst.chat.completions.create = AsyncMock()
        inst.close = AsyncMock()
        return inst

    monkeypatch.setattr("openai.AsyncOpenAI", MagicMock(side_effect=_make_mock_async_openai))

    if request.node.get_closest_marker("live") is None and request.node.get_closest_marker("network") is None:
        import monika.infrastructure.providers.gemini_provider as gem_mod

        monkeypatch.setattr(
            gem_mod,
            "streaming_request",
            AsyncMock(side_effect=RuntimeError("Offline test environment: live Gemini streaming blocked")),
        )
        monkeypatch.setattr(gem_mod, "fetch_with_retry", AsyncMock(return_value=None))

    if "db_session" not in request.fixturenames and "setup_sqlite_concurrency_db" not in request.fixturenames:
        import monika.infrastructure.database.db as database_db

        def safe_get_sessionmaker():
            sm = getattr(database_db, "AsyncSessionLocal", None)
            if sm is not None and not isinstance(sm, database_db._AsyncSessionLocalProxy):
                return sm
            return lambda *a, **kw: create_mock_async_session()

        monkeypatch.setattr(database_db, "get_sessionmaker", safe_get_sessionmaker)

    yield

    OpenRouterProvider._client_pool.clear()
    FallbackClientWrapper._shared_role_slot_cooldowns.clear()
    FallbackClientWrapper._shared_role_backoff.clear()
    ProviderCircuitBreaker.reset()
    EndpointBlackhole.reset()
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
        except RuntimeError:
            pass


@pytest_asyncio.fixture
async def db_session():
    """Async database session fixture using in-memory SQLite."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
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
