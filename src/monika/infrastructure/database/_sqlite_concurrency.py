"""Extracted SQLite WAL concurrency and loop-bound write-lock helpers (keeps db.py <=800 LOC)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import contextvars
import logging
import threading
from typing import Any, Iterator, Optional

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives.async_locks import LoopBoundAsyncLock

logger = logging.getLogger(__name__)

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


class _LoopBoundWriteLocks:
    """Dict-compatible loop-bound lock map avoiding Python 3.14 WeakKeyDictionary GC leaks."""

    def __init__(self) -> None:
        self._proxy = LoopBoundAsyncLock()
        self._guard = threading.Lock()
        self._map: dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}

    def get(self, loop: asyncio.AbstractEventLoop) -> Optional[asyncio.Lock]:
        with self._guard:
            return self._map.get(loop)

    def __setitem__(self, loop: asyncio.AbstractEventLoop, lock: asyncio.Lock) -> None:
        with self._guard:
            for lp in [k for k in self._map if k.is_closed()]:
                self._map.pop(lp, None)
            self._map[loop] = lock

    def clear(self) -> None:
        self._proxy.clear_unlocked()
        with self._guard:
            for lp in [k for k, lk in list(self._map.items()) if k.is_closed() or not lk.locked()]:
                self._map.pop(lp, None)

    def clear_unlocked(self) -> None:
        self.clear()


def attach_sqlite_dml_tracker(sync_engine: Any) -> None:
    """Track per-transaction DML writes on SQLite connections for safe WAL snapshot upgrades."""
    if getattr(sync_engine, "_monika_dml_tracker_attached", False):
        return
    setattr(sync_engine, "_monika_dml_tracker_attached", True)

    _dml_prefixes = ("INSERT", "UPDATE", "DELETE", "REPLACE")

    @event.listens_for(sync_engine, "begin")
    def _track_begin(conn: Any) -> None:
        conn.info["has_dml_writes"] = False

    @event.listens_for(sync_engine, "before_cursor_execute")
    def _track_exec(
        conn: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: bool,
    ) -> None:
        if conn.info.get("has_dml_writes"):
            return
        head = statement.lstrip()[:16].upper()
        if head.startswith(_dml_prefixes):
            conn.info["has_dml_writes"] = True

    @event.listens_for(sync_engine, "commit")
    def _track_commit(conn: Any) -> None:
        conn.info["has_dml_writes"] = False

    @event.listens_for(sync_engine, "rollback")
    def _track_rollback(conn: Any) -> None:
        conn.info["has_dml_writes"] = False


def is_sqlite_memory_url(url_obj: object) -> bool:
    """Return True when a SQLAlchemy URL or string denotes an in-memory SQLite DB (incl. SA 2.1 %3Amemory%3A)."""
    url_str = str(url_obj or "")
    return (
        not url_str
        or getattr(url_obj, "database", None) == ":memory:"
        or ":memory:" in url_str
        or "%3amemory%3a" in url_str.lower()
    )


async def refresh_sqlite_session_for_write(
    session: Any,
    *,
    immediate_write: bool = True,
) -> bool:
    """Release a stale SQLite WAL read snapshot cleanly without triggering MissingGreenlet.

    Returns True when a clean file-backed SQLite transaction was committed (0 bytes written)
    and reopened with the requested mode. Returns False when skipped (PostgreSQL, ``:memory:``,
    nested savepoint, dirty ORM state, or tracked/unknown DML writes).
    """
    if not isinstance(session, AsyncSession):
        return False
    bind_fn = getattr(session, "get_bind", None)
    if not callable(bind_fn):
        return False
    bind = bind_fn()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect_name != "sqlite":
        return False
    if is_sqlite_memory_url(getattr(bind, "url", None)):
        return False
    if getattr(session, "new", None) or getattr(session, "dirty", None) or getattr(session, "deleted", None):
        return False
    if session.in_nested_transaction():
        return False
    sync_sess = getattr(session, "sync_session", None)
    if sync_sess is None or getattr(sync_sess, "expire_on_commit", True) is not False:
        return False
    if not session.in_transaction():
        if immediate_write:
            await session.connection(execution_options={"immediate_write": True, "read_only": False})
        else:
            await session.connection(execution_options={"read_only": True, "immediate_write": False})
        return True
    conn = await session.connection()
    sync_conn = getattr(conn, "sync_connection", None)
    info = getattr(sync_conn, "info", None)
    if not isinstance(info, dict) or info.get("has_dml_writes", True):
        return False
    await session.commit()
    if immediate_write:
        await session.connection(execution_options={"immediate_write": True, "read_only": False})
    else:
        await session.connection(execution_options={"read_only": True, "immediate_write": False})
    return True


def _sqlite_begin_dispatch(conn: Any) -> None:
    opts = conn.get_execution_options()
    if opts.get("immediate_write", False):
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        return
    if opts.get("read_only", False):
        conn.exec_driver_sql("BEGIN DEFERRED")
        return
    # Read-only / unmarked sessions stay DEFERRED; explicit write sessions opt into BEGIN IMMEDIATE
    conn.exec_driver_sql("BEGIN DEFERRED")


def _configure_async_sqlite_listeners(sync_engine: Any) -> None:
    attach_sqlite_dml_tracker(sync_engine)

    @event.listens_for(sync_engine, "begin")
    def _sqlite_begin_immediate(conn: Any) -> None:
        _sqlite_begin_dispatch(conn)


class _ExecutionLocksDict(dict):
    """Dict mapping (loop, numeric_key) -> asyncio.Lock with backward-compatible int lookup."""

    def __contains__(self, key: Any) -> bool:
        if super().__contains__(key):
            return True
        if isinstance(key, int):
            try:
                loop = asyncio.get_running_loop()
                if (loop, key) in self:
                    return True
            except RuntimeError:
                return any(k[1] == key for k in self.keys() if isinstance(k, tuple) and len(k) == 2)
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
                logger.debug("Event loop lookup skipped in _ExecutionLocksDict.__getitem__: %s", exc)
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
