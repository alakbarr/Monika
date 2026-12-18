# ==============================================================================
# File: database/db.py
# ==============================================================================

import asyncio
import contextvars
import logging
import os
import threading
from contextlib import asynccontextmanager, contextmanager
import weakref
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncGenerator, Iterator, Optional, Union

from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

_FAST_BUSY_TIMEOUT_MS: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "_FAST_BUSY_TIMEOUT_MS", default=None
)


@contextmanager
def sqlite_fast_busy_timeout(timeout_ms: int = 5) -> Iterator[None]:
    """Temporarily clamp SQLite busy_timeout for emergency fail-fast writes."""
    token = _FAST_BUSY_TIMEOUT_MS.set(max(1, int(timeout_ms)))
    try:
        yield
    finally:
        _FAST_BUSY_TIMEOUT_MS.reset(token)


from monika.infrastructure.database.models import Base

# Setup logger
logger = logging.getLogger(__name__)

from monika.core.paths import get_monika_env_file, get_tier_marker_path, is_packaged_runtime

# Search canonical MONIKA_HOME/.env when isolated; fallback to CWD + package-local .env in dev mode
_cur_dir = Path(__file__).resolve().parent
if os.environ.get("MONIKA_HOME", "").strip() or is_packaged_runtime():
    _env_candidates = [get_monika_env_file()]
else:
    _env_candidates = [
        Path.cwd() / ".env",
        _cur_dir.parent.parent / ".env",
        _cur_dir.parent / ".env",
        _cur_dir / ".env",
    ]
for _cand in _env_candidates:
    if _cand.exists():
        load_dotenv(dotenv_path=_cand, override=False)


def get_database_url() -> str:
    """
    Retrieve configured database connection URL lazily.
    Checks:
    1. settings.database.url (from central settings)
    2. DATABASE_URL environment variable
    3. Fallback: sqlite+aiosqlite:///monika.db
    """
    try:
        from monika.core.config.settings import load_settings

        settings = load_settings()
        cfg_url = (settings.get("database") or {}).get("url")
        if cfg_url and isinstance(cfg_url, str) and cfg_url.strip():
            return cfg_url.strip()
    except Exception as exc:
        logger.debug("Settings database.url lookup skipped: %s", exc)

    env_url = os.getenv("DATABASE_URL")
    if env_url and env_url.strip():
        return env_url.strip()

    if (os.environ.get("MONIKA_HOME", "").strip() or is_packaged_runtime()) and not is_running_under_test_suite():
        return f"sqlite+aiosqlite:///{get_canonical_db_path().as_posix()}"
    return "sqlite+aiosqlite:///monika.db"


if TYPE_CHECKING:
    DATABASE_URL: str


def __getattr__(name: str) -> Any:
    if name == "DATABASE_URL":
        return get_database_url()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


engine = None
_engine_loop = None
_async_session_factory = None
_engine_lock = threading.RLock()


class _AsyncSessionLocalProxy:
    """
    Callable proxy ensuring AsyncSessionLocal can be imported and called at any time,
    even before or after get_sessionmaker()/close_db().
    """

    def __call__(self, *args, **kwargs):
        factory = get_sessionmaker()
        return factory(*args, **kwargs)

    def __getattr__(self, name):
        import sys

        mod = sys.modules.get("monika.infrastructure.database.db") or sys.modules.get("database.db")
        if mod is not None:
            current = getattr(mod, "AsyncSessionLocal", None)
            if current is not None and current is not self:
                return getattr(current, name)
        factory = _async_session_factory if _async_session_factory is not None else get_sessionmaker()
        return getattr(factory, name)

    def __bool__(self):
        return True

    def __repr__(self):
        return f"<AsyncSessionLocalProxy target={_async_session_factory}>"


AsyncSessionLocal = _AsyncSessionLocalProxy()


def is_running_under_test_suite() -> bool:
    """Check if process or active root logger is attached to a test runner."""
    if any("LogCaptureHandler" in type(h).__name__ for h in logging.getLogger().handlers):
        return True
    try:
        import psutil

        curr = psutil.Process()
        if "pytest" in curr.name().lower():
            return True
        for p in curr.parents():
            name = p.name().lower()
            if "pytest" in name:
                return True
    except Exception as exc:
        logger.debug("Parent pytest process detection fallback: %s", exc)
    return False


def verify_safe_database_url(url: str) -> None:
    """Ensure test runner doesn't accidentally connect to production database."""
    if is_running_under_test_suite():
        lower_url = url.lower()
        if "prod" in lower_url and not os.environ.get("MONIKA_ALLOW_PROD_DB_IN_TEST"):
            raise RuntimeError(
                f"SAFETY GUARD: Test process detected trying to connect to production database ({url}). Aborting."
            )


def get_tier() -> str:
    """Detect configured tier via canonical settings resolver with fallback to trial."""
    try:
        from monika.core.config.settings import get_installation_tier

        return get_installation_tier()
    except Exception:
        tier = os.getenv("MONIKA_TIER")
        if tier:
            return tier.strip().lower()
        from pathlib import Path

        _cur = Path(__file__).resolve().parent
        if os.environ.get("MONIKA_HOME", "").strip() or is_packaged_runtime():
            candidates = [get_tier_marker_path()]
        else:
            candidates = [
                Path.cwd() / ".monika_tier",
                Path.cwd().parent / ".monika_tier",
                _cur.parent / ".monika_tier",
                _cur.parent.parent / ".monika_tier",
                _cur / ".monika_tier",
            ]
        for cand in candidates:
            if cand.exists():
                try:
                    t = cand.read_text(encoding="utf-8").strip().lower()
                    if t:
                        return t
                except Exception as exc:
                    logger.debug("Reading tier marker %s failed: %s", cand, exc)
        return "trial"


def get_canonical_db_path() -> Path:
    """Return absolute canonical database file path for Monika SQLite database."""
    from monika.core.paths import get_data_dir

    base_data_dir = get_data_dir()
    base_data_dir.mkdir(parents=True, exist_ok=True)
    return (base_data_dir / "monika.db").resolve()


def resolve_effective_database_url(settings: Optional[dict[str, Any]] = None) -> str:
    """Resolve the normalized async SQLAlchemy URL for runtime, trial SQLite, backup, and Alembic."""
    tier = get_tier()
    env_url = os.getenv("DATABASE_URL")
    cfg_url = ((settings or {}).get("database") or {}).get("url") if isinstance(settings, dict) else None

    if is_running_under_test_suite() and env_url:
        db_url = env_url
    elif cfg_url and isinstance(cfg_url, str) and cfg_url.strip():
        db_url = cfg_url.strip()
    elif tier == "trial":
        db_path = get_canonical_db_path()
        db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    else:
        db_url = env_url or get_database_url()

    if db_url.startswith("sqlite://") and not db_url.startswith("sqlite+"):
        db_url = db_url.replace("sqlite://", "sqlite+aiosqlite://", 1)
    elif db_url.startswith("postgresql://") and not db_url.startswith("postgresql+"):
        db_url = db_url.replace("postgresql://", "postgresql+asyncpg://", 1)

    if "sqlite" in db_url and ":memory:" not in db_url and not is_running_under_test_suite():
        for prefix in [
            "sqlite+aiosqlite:///data/monika.db",
            "sqlite+aiosqlite:///monika.db",
            "sqlite+aiosqlite:///./data/monika.db",
            "sqlite+aiosqlite:///./monika.db",
        ]:
            if db_url == prefix:
                db_url = f"sqlite+aiosqlite:///{get_canonical_db_path().as_posix()}"
                break

    verify_safe_database_url(db_url)
    return db_url


def get_engine():
    """Lazy engine factory with connection pooling (thread-safe)."""
    global engine, _engine_loop, _async_session_factory
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    with _engine_lock:
        if engine is not None:
            if _engine_loop is not None and current_loop is not None and _engine_loop is not current_loop:
                old_engine = engine
                engine = None
                _engine_loop = None
                _async_session_factory = None
                try:
                    old_engine.sync_engine.dispose(close=True)
                except Exception as exc:
                    logger.debug("Disposing replaced cached engine skipped: %s", exc)

        if engine is None:
            db_url = resolve_effective_database_url()
            cfg_db: dict[str, Any] = {}
            try:
                from monika.core.config.settings import load_settings

                cfg_db = load_settings().get("database") or {}
            except Exception as exc:
                logger.debug("Config database section load skipped: %s", exc)

            is_pg = "postgresql" in db_url
            low_ram_host = False
            if is_pg:
                try:
                    import psutil

                    low_ram_host = int(psutil.virtual_memory().total) <= 17 * 1024 * 1024 * 1024
                except Exception:
                    low_ram_host = False
            default_pool = (8 if low_ram_host else 15) if is_pg else 5
            default_overflow = (8 if low_ram_host else 15) if is_pg else 5
            default_timeout = 30.0 if is_pg else 15.0

            pool_size = int(cfg_db.get("pool_size", default_pool))
            max_overflow = int(cfg_db.get("max_overflow", default_overflow))
            pool_timeout = float(cfg_db.get("pool_timeout", default_timeout))
            echo = bool(cfg_db.get("echo", False))

            engine_kwargs: dict[str, Any] = {"echo": echo}
            if is_pg:
                engine_kwargs.update(
                    {
                        "pool_size": pool_size,
                        "max_overflow": max_overflow,
                        "pool_timeout": pool_timeout,
                        "pool_pre_ping": True,
                        "pool_recycle": 1800,
                        "connect_args": {
                            "timeout": 30.0,
                            "command_timeout": 60.0,
                            "server_settings": {"statement_timeout": "60000"},
                        },
                    }
                )
            elif "sqlite" in db_url:
                if ":memory:" in db_url:
                    from sqlalchemy.pool import StaticPool

                    engine_kwargs.update(
                        {
                            "poolclass": StaticPool,
                            "connect_args": {
                                "check_same_thread": False,
                            },
                        }
                    )
                else:
                    engine_kwargs.update(
                        {
                            "pool_size": pool_size,
                            "max_overflow": max_overflow,
                            "pool_timeout": pool_timeout,
                            "pool_pre_ping": True,
                            "pool_recycle": 1800,
                            "connect_args": {
                                "timeout": 60.0,
                            },
                        }
                    )
            new_engine = create_async_engine(db_url, **engine_kwargs)
            if "sqlite" in db_url:
                from sqlalchemy import event

                @event.listens_for(new_engine.sync_engine, "connect")
                def _set_sqlite_pragma(dbapi_connection, connection_record):
                    try:
                        dbapi_connection.isolation_level = None
                    except Exception as exc:
                        logger.debug("SQLite isolation_level reset skipped: %s", exc)
                    cursor = dbapi_connection.cursor()
                    cursor.execute("PRAGMA busy_timeout=60000")
                    cursor.execute("PRAGMA foreign_keys=ON")
                    cursor.execute("PRAGMA journal_mode")
                    row_mode = cursor.fetchone()
                    if not row_mode or str(row_mode[0]).lower() != "wal":
                        cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute("PRAGMA synchronous=NORMAL")
                    cursor.execute("PRAGMA cache_size=-4000")
                    cursor.execute("PRAGMA journal_size_limit=67108864")
                    cursor.close()

                @event.listens_for(new_engine.sync_engine, "begin")
                def _sqlite_begin_immediate(conn):
                    opts = conn.get_execution_options()
                    if opts.get("read_only", False):
                        conn.exec_driver_sql("BEGIN DEFERRED")
                        return
                    if opts.get("immediate_write", False):
                        conn.exec_driver_sql("BEGIN IMMEDIATE")
                        return
                    # Read-only / unmarked sessions stay DEFERRED; explicit write sessions opt into BEGIN IMMEDIATE
                    conn.exec_driver_sql("BEGIN DEFERRED")

            _engine_loop = current_loop
            engine = new_engine

    return engine


def get_sessionmaker():
    """Lazy sessionmaker factory bound to engine (thread-safe, loop-aware)."""
    global _async_session_factory, _engine_loop, engine
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    with _engine_lock:
        if _engine_loop is not None and current_loop is not None and _engine_loop is not current_loop:
            old_engine = engine
            _async_session_factory = None
            engine = None
            _engine_loop = None
            if old_engine is not None:
                try:
                    old_engine.sync_engine.dispose(close=True)
                except Exception as exc:
                    logger.debug("Disposing stale engine in create_async_sessionmaker skipped: %s", exc)

        if _async_session_factory is None:
            eng = get_engine()
            _async_session_factory = async_sessionmaker(
                bind=eng,
                class_=AsyncSession,
                expire_on_commit=False,
            )
    return _async_session_factory


def _is_verbose_logs_enabled() -> bool:
    return os.environ.get("MONIKA_VERBOSE_LOGS", "").strip().lower() in ("1", "true", "yes")


def _is_transient_db_boot_error(exc: Exception) -> bool:
    """Return True only for transient DB startup/WAL-recovery connection errors (permanent errors fail fast)."""
    if isinstance(exc, (ConnectionRefusedError, TimeoutError, ConnectionResetError)):
        return True
    msg = f"{type(exc).__name__}: {exc}".lower()
    permanent_markers = (
        "invalidpassword",
        "password authentication failed",
        "syntaxerror",
        "programmingerror",
        "undefinedtable",
        "can't locate revision",
        "duplicatecolumn",
    )
    if any(m in msg for m in permanent_markers):
        return False
    transient_markers = (
        "connection refused",
        "could not connect",
        "the database system is starting up",
        "the database system is in recovery mode",
        "connection reset",
        "timed out",
        "temporarily unavailable",
        "cannot assign requested address",
    )
    return any(m in msg for m in transient_markers)


async def init_db() -> None:
    """Initialize database schema via Alembic migrations, falling back to create_all if offline/testing."""
    if logging.getLogger("TradingAgent").getEffectiveLevel() >= logging.WARNING and not _is_verbose_logs_enabled():
        logging.getLogger("monika.infrastructure.database.db").setLevel(logging.WARNING)
        logging.getLogger("alembic").setLevel(logging.WARNING)
        logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logger.info("Initializing database schema...")
    if not is_running_under_test_suite():
        try:
            from alembic import command

            from monika.infrastructure.database.alembic_runner import build_programmatic_alembic_config

            eng = engine if engine is not None else get_engine()
            db_url = eng.url.render_as_string(hide_password=False) if isinstance(eng.url, URL) else str(eng.url)
            alembic_cfg = build_programmatic_alembic_config(sqlalchemy_url=db_url)
            retry_delays = (2.0, 4.0, 8.0, 16.0)
            for attempt in range(len(retry_delays) + 1):
                try:
                    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
                    break
                except Exception as mig_exc:
                    if attempt >= len(retry_delays) or not _is_transient_db_boot_error(mig_exc):
                        raise
                    delay = retry_delays[attempt]
                    logger.warning(
                        "Transient DB startup error during Alembic migration (attempt %d/%d): %s. Retrying in %.0fs...",
                        attempt + 1,
                        len(retry_delays) + 1,
                        mig_exc,
                        delay,
                    )
                    await asyncio.sleep(delay)
            logger.info("Database schema synchronized to Alembic head successfully.")
            try:
                from monika.infrastructure.database.legacy_runtime_importer import run_one_time_legacy_runtime_import

                await asyncio.to_thread(run_one_time_legacy_runtime_import)
            except Exception as imp_exc:
                logger.warning("One-time legacy runtime store import skipped: %s", imp_exc)
        except Exception as e:
            logger.critical(f"Alembic migration failed in operational environment: {e}")
            raise RuntimeError(f"Database schema migration failed in operational environment: {e}") from e
    else:
        try:
            eng = engine if engine is not None else get_engine()
            get_sessionmaker()
            async with eng.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            logger.info("Database tables verified via metadata.create_all.")
        except Exception as e:
            logger.error(f"Error initializing database: {e}")
            raise

    try:
        from monika.core.telemetry.sinks import get_telemetry_sink, set_telemetry_sink
        from monika.infrastructure.database.telemetry_sinks import DbTelemetrySink

        if get_telemetry_sink() is None:
            set_telemetry_sink(DbTelemetrySink())
    except Exception as exc:
        logger.debug(f"Default DbTelemetrySink registration skipped: {exc}")


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yield database session for FastAPI dependency injection."""
    sm = (
        AsyncSessionLocal
        if (AsyncSessionLocal is not None and not isinstance(AsyncSessionLocal, _AsyncSessionLocalProxy))
        else get_sessionmaker()
    )
    async with sm() as session:
        yield session


_SQLITE_WRITE_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
_FALLBACK_SQLITE_WRITE_LOCK: Optional[asyncio.Lock] = None


def _get_write_lock() -> asyncio.Lock:
    global _FALLBACK_SQLITE_WRITE_LOCK
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is None:
        if _FALLBACK_SQLITE_WRITE_LOCK is None:
            _FALLBACK_SQLITE_WRITE_LOCK = asyncio.Lock()
        return _FALLBACK_SQLITE_WRITE_LOCK

    lock = _SQLITE_WRITE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _SQLITE_WRITE_LOCKS[loop] = lock
    return lock


@asynccontextmanager
async def get_session(
    read_only: bool = True, immediate_write: Optional[bool] = None
) -> AsyncGenerator[AsyncSession, None]:
    """Yield an async session as an asynchronous context manager.

    Args:
        read_only: If True (default), executes under SQLite BEGIN DEFERRED so readers do not
            block concurrent writers or readers with a global write lock.
        immediate_write: If True, executes under SQLite BEGIN IMMEDIATE to eliminate deadlocks.
    """
    if immediate_write is not None:
        read_only = not immediate_write

    sm = (
        AsyncSessionLocal
        if (AsyncSessionLocal is not None and not isinstance(AsyncSessionLocal, _AsyncSessionLocalProxy))
        else get_sessionmaker()
    )
    async with sm() as session:
        if read_only:
            await session.connection(execution_options={"read_only": True})
        else:
            await session.connection(execution_options={"immediate_write": True})
        fast_ms = _FAST_BUSY_TIMEOUT_MS.get()
        applied_fast_pragma = False
        if fast_ms is not None:
            bind_fn = getattr(session, "get_bind", None)
            if callable(bind_fn):
                try:
                    dialect_name = getattr(getattr(bind_fn(), "dialect", None), "name", None)
                    if isinstance(dialect_name, str) and dialect_name == "sqlite":
                        await session.execute(text(f"PRAGMA busy_timeout = {int(fast_ms)}"))
                        applied_fast_pragma = True
                except AttributeError, RuntimeError, TypeError:
                    applied_fast_pragma = False
        try:
            yield session
        except (Exception, asyncio.CancelledError) as e:
            if isinstance(e, asyncio.CancelledError):
                logger.debug("Session cancelled, rolling back...")
            else:
                err_desc = str(e).strip() or repr(e)
                if applied_fast_pragma:
                    logger.warning(f"Session fast-fail [{type(e).__name__}]: {err_desc}")
                else:
                    logger.error(f"Session error [{type(e).__name__}]: {err_desc}", exc_info=True)
            try:
                await asyncio.shield(session.rollback())
            except Exception as rb_err:
                logger.warning(f"Session rollback failed (original error preserved): {rb_err}")
            raise
        finally:
            if applied_fast_pragma:
                try:
                    conn_restore = await asyncio.shield(session.connection())
                    await asyncio.shield(conn_restore.exec_driver_sql("PRAGMA busy_timeout = 60000"))
                except Exception as pragma_err:
                    logger.debug(f"Failed to restore SQLite busy_timeout: {pragma_err}")


@asynccontextmanager
async def get_read_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async session explicitly configured for non-locking read-only operations."""
    async with get_session(read_only=True) as session:
        yield session


@asynccontextmanager
async def get_write_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Yield an async session serialized for write operations.
    On SQLite, acquires an in-process async mutex to guarantee single-writer determinism.
    On PostgreSQL, proceeds with standard connection concurrency.
    Automatically commits on normal exit, or rolls back cleanly on exception.
    """
    eng = engine if engine is not None else get_engine()
    dialect_name = getattr(getattr(eng, "dialect", None), "name", "").lower()
    is_sqlite = "sqlite" in dialect_name

    if is_sqlite:
        async with _get_write_lock():
            async with get_session(immediate_write=True) as session:
                try:
                    yield session
                    await session.commit()
                except Exception, asyncio.CancelledError:
                    try:
                        await asyncio.shield(session.rollback())
                    except Exception as rb_exc:
                        logger.debug("Async generator session rollback cleanup failed: %s", rb_exc)
                    raise
    else:
        async with get_session(immediate_write=True) as session:
            try:
                yield session
                await session.commit()
            except Exception, asyncio.CancelledError:
                try:
                    await asyncio.shield(session.rollback())
                except Exception as rb_exc:
                    logger.debug("Contextmanager session rollback cleanup failed: %s", rb_exc)
                raise


class _ExecutionLocksDict(dict):
    """
    Dict mapping (loop, numeric_key) -> asyncio.Lock, with fallback lookup by numeric_key
    to maintain backward compatibility with callers and tests querying by integer key.
    """

    def __contains__(self, key: Any) -> bool:
        if super().__contains__(key):
            return True
        if isinstance(key, int):
            try:
                loop = asyncio.get_running_loop()
                if (loop, key) in self:
                    return True
            except RuntimeError as exc:
                logger.debug("Event loop lookup skipped in _PerLoopKeyedLocks.__contains__: %s", exc)
            return any(k[1] == key for k in self.keys() if isinstance(k, tuple) and len(k) == 2)
        return False

    def __getitem__(self, key: Any) -> asyncio.Lock:
        if super().__contains__(key):
            return super().__getitem__(key)
        if isinstance(key, int):
            try:
                loop = asyncio.get_running_loop()
                if (loop, key) in self:
                    return super().__getitem__((loop, key))
            except RuntimeError as exc:
                logger.debug("Event loop lookup skipped in _PerLoopKeyedLocks.__getitem__: %s", exc)
            for k, v in self.items():
                if isinstance(k, tuple) and len(k) == 2 and k[1] == key:
                    return v
        return super().__getitem__(key)

    def setdefault(self, key: Any, default: Any = None) -> asyncio.Lock:
        if key not in self and len(self) >= 512:
            unlocked = [k for k, lk in list(self.items()) if isinstance(lk, asyncio.Lock) and not lk.locked()]
            for uk in unlocked[:256]:
                self.pop(uk, None)
        return super().setdefault(key, default)


_IN_MEMORY_EXECUTION_LOCKS: dict[Any, asyncio.Lock] = _ExecutionLocksDict()


@asynccontextmanager
async def transactional_advisory_lock(
    session: AsyncSession, lock_key: Union[int, str] = 778899
) -> AsyncGenerator[bool, None]:
    """
    Acquires a PostgreSQL transaction-level advisory lock (pg_try_advisory_xact_lock).
    Automatically releases when transaction commits/rolls back.
    Supports dynamic per-symbol or integer lock keys.
    Falls back to cross-process file lock and in-memory asyncio.Lock for SQLite/mock test environments.
    """
    import hashlib

    from sqlalchemy import text

    bind = session.get_bind()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")

    # M-3: 64-bit positive signed integer key to prevent hash collision in pg_try_advisory_xact_lock
    numeric_key = (
        (int.from_bytes(hashlib.sha256(lock_key.encode("utf-8")).digest()[:8], "big") & 0x7FFFFFFFFFFFFFFF)
        if isinstance(lock_key, str)
        else int(lock_key)
    )

    if dialect_name == "postgresql":
        acquired = False
        try:
            res = await session.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": numeric_key})
            val = res.scalar() if hasattr(res, "scalar") else None
            acquired = val is True
            if not acquired:
                logger.warning(
                    f"[DB] Could not acquire PostgreSQL transaction-scoped advisory lock {numeric_key} (concurrent execution active)."
                )
        except Exception as e:
            logger.critical(f"[DB] PostgreSQL advisory lock failed with error: {e}. BLOCKING execution (Fail-Closed).")
            acquired = False

        if not acquired:
            yield False
            return

        yield True
        return
    else:
        loop = asyncio.get_running_loop()
        lock = _IN_MEMORY_EXECUTION_LOCKS.setdefault((loop, numeric_key), asyncio.Lock())
        async with lock:
            from monika.core.paths import get_data_dir
            from monika.core.primitives.file_lock import FileLockGuard

            lock_dir = get_data_dir() / "locks"
            lock_dir.mkdir(parents=True, exist_ok=True)
            lock_file = lock_dir / f"advisory_{numeric_key}.lock"
            guard = None
            try:

                def _acquire_guard():
                    return FileLockGuard(lock_file, timeout=1.0).__enter__()

                guard = await asyncio.to_thread(_acquire_guard)
            except Exception as lock_err:
                logger.warning(f"[DB] Could not acquire cross-process advisory file lock {numeric_key}: {lock_err}")
                yield False
                return

            try:
                yield True
            finally:

                def _release_guard():
                    guard.__exit__(None, None, None)

                await asyncio.to_thread(_release_guard)


async def close_db() -> None:
    """Tutup koneksi database dengan aman."""
    global engine, _engine_loop, _async_session_factory, _FALLBACK_SQLITE_WRITE_LOCK
    from monika.infrastructure.database.sync_engine import dispose_sync_engines

    _SQLITE_WRITE_LOCKS.clear()
    _FALLBACK_SQLITE_WRITE_LOCK = None
    _IN_MEMORY_EXECUTION_LOCKS.clear()
    dispose_sync_engines()
    with _engine_lock:
        eng = engine
        engine = None
        _engine_loop = None
        _async_session_factory = None
    if eng is not None:
        if logging.getLogger("TradingAgent").getEffectiveLevel() >= logging.WARNING and not _is_verbose_logs_enabled():
            logging.getLogger("monika.infrastructure.database.db").setLevel(logging.WARNING)
        logger.info("Disposing database engine...")
        try:
            await eng.dispose()
        except RuntimeError as e:
            if "Event loop is closed" in str(e):
                try:
                    eng.sync_engine.pool.recreate()
                except Exception as exc:
                    logger.debug("Sync pool recreate after closed loop skipped: %s", exc)
            else:
                raise
        logger.info("Database engine disposed.")


async def shrink_sqlite_memory(target_engine=None) -> None:
    """
    Execute PRAGMA shrink_memory on the active SQLite engine to return
    unmanaged SQLite cache pages to the OS C-heap.
    No-op on non-SQLite engines.
    """
    eng = target_engine or get_engine()
    if eng is None or "sqlite" not in str(eng.url):
        return
    try:
        async with eng.connect() as conn:
            await conn.exec_driver_sql("PRAGMA shrink_memory;")
        logger.debug("Successfully executed PRAGMA shrink_memory on SQLite engine.")
    except Exception as e:
        logger.debug(f"Failed to execute PRAGMA shrink_memory (non-fatal): {e}")
