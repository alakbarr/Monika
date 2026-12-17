# ==============================================================================
# File: infrastructure/database/sync_engine.py
# ==============================================================================

"""Canonical synchronous SQLAlchemy Engine resolver for dual SQLite / PostgreSQL stores."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import threading
from typing import Any, Optional, Union

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

logger = logging.getLogger("TradingAgent.Database.SyncEngine")

_SYNC_ENGINE_LOCK = threading.RLock()
_SYNC_ENGINES: dict[str, Engine] = {}


def to_sync_database_url(raw_url: str) -> str:
    """Convert async or bare SQLAlchemy DB URL into canonical synchronous driver URL."""
    url = str(raw_url or "").strip()
    if not url:
        raise ValueError("Database URL cannot be empty.")
    if url.startswith("sqlite+aiosqlite://"):
        return "sqlite://" + url[len("sqlite+aiosqlite://") :]
    if url.startswith(("postgresql+asyncpg://", "postgresql://", "postgres://")):
        suffix = url.split("://", 1)[1]
        return "postgresql+psycopg://" + suffix
    return url


def resolve_sync_database_url(db_path: Optional[Union[str, Path]] = None) -> str:
    """Resolve sync SQLAlchemy URL from explicit SQLite `db_path` or canonical DB config."""
    if db_path is not None:
        raw = str(db_path).strip()
        if raw == ":memory:":
            return "sqlite:///:memory:"
        if raw.startswith(("sqlite://", "sqlite+aiosqlite://", "postgresql://", "postgresql+")):
            return to_sync_database_url(raw)
        p = Path(raw).resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{p.as_posix()}"

    from monika.infrastructure.database.db import (
        get_canonical_db_path,
        is_running_under_test_suite,
        resolve_effective_database_url,
    )

    if is_running_under_test_suite():
        test_url = os.getenv("TEST_DATABASE_URL", "").strip()
        if test_url:
            return to_sync_database_url(test_url)
        env_url = os.getenv("DATABASE_URL", "").strip()
        if env_url.startswith(("sqlite://", "sqlite+aiosqlite://")):
            return to_sync_database_url(env_url)
        if not os.getenv("MONIKA_ALLOW_LIVE_DB_IN_TEST"):
            return f"sqlite:///{get_canonical_db_path().as_posix()}"

    return to_sync_database_url(resolve_effective_database_url())


def _install_sqlite_pragmas(eng: Engine, is_memory: bool) -> None:
    def _on_connect(dbapi_conn: Any, _record: Any) -> None:
        cur = dbapi_conn.cursor()
        try:
            cur.execute("PRAGMA foreign_keys=ON;")
            if not is_memory:
                cur.execute("PRAGMA journal_mode=WAL;")
                cur.execute("PRAGMA synchronous=NORMAL;")
                cur.execute("PRAGMA busy_timeout=30000;")
                cur.execute("PRAGMA temp_store=MEMORY;")
        finally:
            cur.close()

    event.listen(eng, "connect", _on_connect)


def _build_sync_engine(url: str) -> Engine:
    is_memory = ":memory:" in url
    is_sqlite = url.startswith("sqlite")
    if is_sqlite and is_memory:
        eng = sa.create_engine(
            url,
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        _install_sqlite_pragmas(eng, is_memory=True)
        return eng
    if is_sqlite:
        eng = sa.create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 30.0},
            poolclass=NullPool,
        )
        _install_sqlite_pragmas(eng, is_memory=False)
        return eng
    return sa.create_engine(url, pool_pre_ping=True, pool_recycle=1800)


def get_sync_engine(
    db_path: Optional[Union[str, Path]] = None,
    *,
    isolated: bool = False,
) -> Engine:
    """Return a cached or isolated synchronous SQLAlchemy Engine for `db_path` or canonical DB."""
    url = resolve_sync_database_url(db_path)
    is_memory = ":memory:" in url

    if isolated or is_memory:
        return _build_sync_engine(url)

    with _SYNC_ENGINE_LOCK:
        cached = _SYNC_ENGINES.get(url)
        if cached is not None:
            return cached
        eng = _build_sync_engine(url)
        _SYNC_ENGINES[url] = eng
        return eng


def create_sync_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Return a clean SQLAlchemy Session factory bound to `engine`."""
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


def ensure_tables_sync(engine: Engine, table_names: Optional[tuple[str, ...]] = None) -> None:
    """Idempotently ensure specified metadata tables exist on `engine`."""
    from monika.infrastructure.database.models import Base

    tables = (
        [Base.metadata.tables[name] for name in table_names if name in Base.metadata.tables]
        if table_names
        else list(Base.metadata.tables.values())
    )
    if tables:
        Base.metadata.create_all(bind=engine, tables=tables, checkfirst=True)


def dispose_sync_engines() -> None:
    """Dispose all cached synchronous engines."""
    with _SYNC_ENGINE_LOCK:
        engines = list(_SYNC_ENGINES.values())
        _SYNC_ENGINES.clear()
    for eng in engines:
        try:
            eng.dispose()
        except Exception as exc:
            logger.debug("Sync engine dispose skipped: %s", exc)


__all__ = [
    "create_sync_session_factory",
    "dispose_sync_engines",
    "ensure_tables_sync",
    "get_sync_engine",
    "resolve_sync_database_url",
    "to_sync_database_url",
]
