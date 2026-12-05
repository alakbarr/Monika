# ==============================================================================
# File: core/primitives/async_session_lock.py
# ==============================================================================

"""Task-reentrant async lock, rollback, and TransactionalContext guards for shared DB sessions.

Zero-dependency stdlib module safe for import from both ``application`` and
``infrastructure`` layers without introducing SQLAlchemy or mock dependencies.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import inspect
import logging
from typing import Any, AsyncIterator, Optional
import weakref

_FALLBACK_SESSION_LOCKS: weakref.WeakKeyDictionary[object, asyncio.Lock] = weakref.WeakKeyDictionary()
_PROXY_ATTRS: tuple[str, ...] = ("sync_session", "_inner", "_proxied", "_real")
_CONCURRENCY_RETRY_TERMS: tuple[str, ...] = (
    "another operation is in progress",
    "cannot perform operation",
    "concurrent operations are not permitted",
    "provisioning a new connection",
    "operation already in progress",
    "recursive use of cursors not allowed",
    "database is locked",
)


def _extract_real_sync_session(session: object) -> Optional[object]:
    """Walk wrapper attributes safely via ``vars()`` to locate the underlying SQLAlchemy sync Session."""
    candidates: list[object] = [session]
    seen_ids: set[int] = {id(session)}
    while candidates:
        obj = candidates.pop(0)
        try:
            obj_dict = vars(obj)
        except TypeError:
            for attr in _PROXY_ATTRS:
                nxt = getattr(obj, attr, None)
                if nxt is not None and id(nxt) not in seen_ids:
                    seen_ids.add(id(nxt))
                    candidates.append(nxt)
            continue
        if "identity_map" in obj_dict and "_transaction" in obj_dict:
            return obj
        for attr in _PROXY_ATTRS:
            nxt = obj_dict.get(attr)
            if nxt is not None and id(nxt) not in seen_ids:
                seen_ids.add(id(nxt))
                candidates.append(nxt)
    return None


def _get_existing_lock(obj: object) -> Optional[asyncio.Lock]:
    try:
        obj_dict = vars(obj)
    except TypeError:
        lk = getattr(obj, "_session_lock", None)
    else:
        lk = obj_dict.get("_session_lock")
    if isinstance(lk, asyncio.Lock):
        return lk
    try:
        wk = _FALLBACK_SESSION_LOCKS.get(obj)
    except TypeError:
        return None
    return wk if isinstance(wk, asyncio.Lock) else None


def _bind_lock(obj: object, lock: asyncio.Lock) -> None:
    try:
        setattr(obj, "_session_lock", lock)
    except AttributeError, TypeError:
        try:
            _FALLBACK_SESSION_LOCKS[obj] = lock
        except TypeError as err:
            logging.getLogger("monika.suppressed").debug("Cannot bind lock to %s: %s", type(obj).__name__, err)


def _bind_canonical_lock(session: object, sync_sess: Optional[object], lock: asyncio.Lock) -> None:
    _bind_lock(session, lock)
    if sync_sess is not None and sync_sess is not session:
        _bind_lock(sync_sess, lock)


def get_session_lock(
    session: Optional[object],
    *,
    fallback_lock: Optional[asyncio.Lock] = None,
) -> asyncio.Lock:
    """Resolve or bind a canonical ``asyncio.Lock`` shared across a session, its proxies, and ``sync_session``."""
    if session is None:
        return fallback_lock if isinstance(fallback_lock, asyncio.Lock) else asyncio.Lock()

    sync_sess = _extract_real_sync_session(session)
    targets: tuple[object, ...] = (
        (sync_sess, session) if (sync_sess is not None and sync_sess is not session) else (session,)
    )
    for target in targets:
        existing = _get_existing_lock(target)
        if existing is not None:
            _bind_canonical_lock(session, sync_sess, existing)
            return existing

    lock = fallback_lock if isinstance(fallback_lock, asyncio.Lock) else asyncio.Lock()
    _bind_canonical_lock(session, sync_sess, lock)
    return lock


@asynccontextmanager
async def session_lock_scope(
    session: Optional[object],
    *,
    fallback_lock: Optional[asyncio.Lock] = None,
) -> AsyncIterator[None]:
    """Acquire the session's canonical async lock re-entrantly for the current ``asyncio.Task``."""
    if session is None:
        yield
        return
    lock = get_session_lock(session, fallback_lock=fallback_lock)
    cur_task = asyncio.current_task()
    if cur_task is not None and getattr(lock, "_owner_task", None) is cur_task:
        yield
        return
    async with lock:
        setattr(lock, "_owner_task", cur_task)
        try:
            yield
        finally:
            setattr(lock, "_owner_task", None)


def get_active_tx_context_manager(session: Optional[object]) -> Optional[object]:
    """Return active SQLAlchemy ``TransactionalContext`` if ``session`` is inside ``begin()``/``begin_nested()``."""
    if session is None:
        return None
    sync_sess = _extract_real_sync_session(session)
    if sync_sess is None:
        return None
    tx_ctx = vars(sync_sess).get("_trans_context_manager")
    if tx_ctx is not None and getattr(tx_ctx, "_trans_subject", None) is sync_sess:
        return tx_ctx
    return None


def has_active_tx_context_manager(session: Optional[object]) -> bool:
    """Return True when ``session`` currently sits inside an active transaction context manager."""
    return get_active_tx_context_manager(session) is not None


async def safe_locked_rollback(
    session: Optional[object],
    *,
    fallback_lock: Optional[asyncio.Lock] = None,
    log: Optional[logging.Logger] = None,
) -> None:
    """Roll back ``session`` under its canonical lock unless an active tx context owns it."""
    if session is None:
        return
    async with session_lock_scope(session, fallback_lock=fallback_lock):
        if has_active_tx_context_manager(session):
            return
        rollback_fn = getattr(session, "rollback", None)
        if not callable(rollback_fn):
            return
        try:
            res = rollback_fn()
            if inspect.isawaitable(res):
                await res
        except Exception as rb_err:
            if log is not None:
                log.debug(f"Session rollback non-fatal: {rb_err}")


async def safe_locked_execute(
    session: Optional[object],
    stmt: object,
    *,
    max_retries: int = 2,
    log: Optional[logging.Logger] = None,
) -> Any:
    """Execute ``stmt`` on ``session`` under its canonical lock with atomic concurrency retry."""
    if not session:
        return None
    for attempt in range(max_retries):
        async with session_lock_scope(session):
            try:
                execute_fn = getattr(session, "execute", None)
                if not callable(execute_fn):
                    return None
                res = execute_fn(stmt)
                return await res if inspect.isawaitable(res) else res
            except Exception as exc:
                err_str = str(exc).lower()
                if any(term in err_str for term in _CONCURRENCY_RETRY_TERMS) and attempt < max_retries - 1:
                    await safe_locked_rollback(session, log=log)
                elif "has no attribute 'execute'" in err_str or "not bound" in err_str or "nonetype" in err_str:
                    if log is not None:
                        log.debug(f"safe_locked_execute session error (non-fatal, returning None): {exc}")
                    return None
                else:
                    raise
        await asyncio.sleep(0.05)
    return None


__all__ = [
    "get_active_tx_context_manager",
    "get_session_lock",
    "has_active_tx_context_manager",
    "safe_locked_execute",
    "safe_locked_rollback",
    "session_lock_scope",
]
