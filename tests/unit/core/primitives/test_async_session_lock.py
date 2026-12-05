"""100% statement and branch coverage tests for monika.core.primitives.async_session_lock."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.core.primitives.async_session_lock import (
    get_active_tx_context_manager,
    get_session_lock,
    has_active_tx_context_manager,
    safe_locked_execute,
    safe_locked_rollback,
    session_lock_scope,
)


class _SlottedBare:
    __slots__ = ("_inner",)

    def __init__(self, inner: object = None) -> None:
        self._inner = inner


class _SlottedWeakref:
    __slots__ = ("_inner", "__weakref__")

    def __init__(self, inner: object = None) -> None:
        self._inner = inner


class _SlottedWithLockSlot:
    __slots__ = ("_session_lock",)

    def __init__(self, lock: asyncio.Lock) -> None:
        self._session_lock = lock


@pytest.mark.asyncio
async def test_lock_resolution_canonicalization_and_slotted_fallbacks() -> None:
    # None session with and without fallback_lock
    fb = asyncio.Lock()
    assert get_session_lock(None, fallback_lock=fb) is fb
    assert isinstance(get_session_lock(None), asyncio.Lock)

    # Slotted object without __weakref__ (setattr fails AttributeError, weakref fails TypeError)
    bare_a = _SlottedBare()
    bare_b = _SlottedBare(inner=bare_a)
    # Circular reference coverage for seen_ids
    bare_a._inner = bare_b
    lk_bare = get_session_lock(bare_b)
    assert isinstance(lk_bare, asyncio.Lock)

    # Slotted object WITH __weakref__ stores lock in WeakKeyDictionary
    wref_obj = _SlottedWeakref()
    lk_wref_1 = get_session_lock(wref_obj)
    lk_wref_2 = get_session_lock(wref_obj)
    assert lk_wref_1 is lk_wref_2

    # Slotted object WITH explicit _session_lock slot
    explicit_lk = asyncio.Lock()
    slotted_locked = _SlottedWithLockSlot(explicit_lk)
    assert get_session_lock(slotted_locked) is explicit_lk

    # Dict-based circular wrapper objects (with and without inner)
    ns_a = SimpleNamespace(_inner=None)
    ns_b = SimpleNamespace(_inner=ns_a)
    ns_a._inner = ns_b
    lk_ns = get_session_lock(ns_b)
    assert get_session_lock(ns_b) is lk_ns

    # Mock objects never false-positive as sync_session or asyncio.Lock
    m_sync = MagicMock()
    m_async = AsyncMock()
    assert has_active_tx_context_manager(m_sync) is False
    assert has_active_tx_context_manager(m_async) is False
    assert isinstance(get_session_lock(m_sync), asyncio.Lock)

    # Real AsyncSession canonicalizes lock across wrapper, AsyncSession, and sync_session
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with sm() as raw_sess:
        slotted_proxy = _SlottedBare(inner=raw_sess)
        lk_sync = get_session_lock(raw_sess.sync_session)
        lk_raw = get_session_lock(raw_sess)
        lk_proxy = get_session_lock(slotted_proxy)
        assert lk_sync is lk_raw is lk_proxy

        assert has_active_tx_context_manager(None) is False
        assert has_active_tx_context_manager(object()) is False
        assert has_active_tx_context_manager(raw_sess) is False
        async with raw_sess.begin():
            assert has_active_tx_context_manager(raw_sess) is True
            assert get_active_tx_context_manager(slotted_proxy) is not None
        assert has_active_tx_context_manager(raw_sess) is False
    await engine.dispose()


@pytest.mark.asyncio
async def test_session_lock_scope_reentrancy_and_mutual_exclusion() -> None:
    async with session_lock_scope(None):
        pass

    sess = SimpleNamespace()
    order: list[str] = []
    in_critical = False

    async def worker(name: str) -> None:
        nonlocal in_critical
        async with session_lock_scope(sess):
            assert not in_critical
            in_critical = True
            order.append(f"{name}_enter")
            async with session_lock_scope(sess):  # Re-entrant inside same Task
                await asyncio.sleep(0.01)
            order.append(f"{name}_exit")
            in_critical = False

    await asyncio.gather(worker("a"), worker("b"))
    assert order in (["a_enter", "a_exit", "b_enter", "b_exit"], ["b_enter", "b_exit", "a_enter", "a_exit"])


@pytest.mark.asyncio
async def test_safe_locked_rollback_and_execute_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    test_log = logging.getLogger("test.async_session_lock")

    # safe_locked_rollback edge cases
    await safe_locked_rollback(None)
    await safe_locked_rollback(object())
    sync_rb_calls = 0

    def _sync_rb() -> None:
        nonlocal sync_rb_calls
        sync_rb_calls += 1

    await safe_locked_rollback(SimpleNamespace(rollback=_sync_rb))
    assert sync_rb_calls == 1

    async def _bad_rb() -> None:
        raise RuntimeError("rb fail")

    bad_rb_sess = SimpleNamespace(rollback=_bad_rb)
    await safe_locked_rollback(bad_rb_sess, log=None)
    await safe_locked_rollback(bad_rb_sess, log=test_log)

    # Real AsyncSession rollback skipped when inside active tx context manager
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with sm() as real_sess:
        async with real_sess.begin():
            await safe_locked_rollback(real_sess, log=test_log)
            assert (await real_sess.execute(text("SELECT 7"))).scalar_one() == 7

    # safe_locked_execute edge cases
    assert await safe_locked_execute(None, "SELECT 1") is None
    assert await safe_locked_execute(object(), "SELECT 1") is None
    assert await safe_locked_execute(SimpleNamespace(execute=lambda _s: "sync_ok"), "SELECT 1") == "sync_ok"
    assert await safe_locked_execute(SimpleNamespace(execute=lambda _s: "x"), "SELECT 1", max_retries=0) is None

    async def _fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)

    attempts = 0

    async def _flaky_exec(_stmt: object) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("database is locked")
        return "retried_ok"

    assert await safe_locked_execute(SimpleNamespace(execute=_flaky_exec), "SELECT 1", max_retries=2) == "retried_ok"

    async def _not_bound_exec(_stmt: object) -> None:
        raise RuntimeError("Session is not bound")

    nb_sess = SimpleNamespace(execute=_not_bound_exec)
    assert await safe_locked_execute(nb_sess, "SELECT 1", log=None) is None
    assert await safe_locked_execute(nb_sess, "SELECT 1", log=test_log) is None

    async def _fatal_exec(_stmt: object) -> None:
        raise ValueError("sql syntax boom")

    with pytest.raises(ValueError, match="sql syntax boom"):
        await safe_locked_execute(SimpleNamespace(execute=_fatal_exec), "SELECT 1", max_retries=2)

    await engine.dispose()
