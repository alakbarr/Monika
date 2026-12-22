"""Wave 11B tests closing edge coverage gaps in core/primitives/async_locks.py."""

from __future__ import annotations

import asyncio

import pytest

from monika.core.primitives.async_locks import LoopBoundAsyncLock, LoopBoundKeyedLocks


@pytest.mark.asyncio
async def test_loop_bound_locks_and_keyed_locks_cleanup() -> None:
    lock = LoopBoundAsyncLock()
    # Trigger _fallback creation & clear_unlocked (105-106)
    fb = asyncio.Lock()
    lock._registry._fallback = fb
    assert lock.clear_unlocked() >= 1
    assert lock._registry._fallback is None

    # Acquire and release within running loop (83->86, 101->100)
    async with lock:
        assert lock.locked() is True
    assert lock.clear_unlocked() >= 1

    # LoopBoundKeyedLocks eviction (217-219), clear_unlocked (235->234, 238->233), is_locked (247, 250)
    keyed = LoopBoundKeyedLocks(max_keys=2)
    k1 = keyed.get("a")
    k2 = keyed.get("b")
    async with k1:
        assert keyed.is_locked("a") is True
        # Trigger eviction with one locked and one unlocked key
        _k3 = keyed.get("c")
        # Clear unlocked skips locked k1
        removed = keyed.clear_unlocked()
        assert removed >= 1
    assert keyed.is_locked("a") is False
    assert k2 is not None
    assert keyed.clear_unlocked() >= 1

    # Closed loop skipped in is_locked (247)
    class _ClosedLoop:
        def is_closed(self) -> bool:
            return True

    keyed_map: dict[object, dict[object, asyncio.Lock]] = keyed._by_loop
    keyed_map[_ClosedLoop()] = {"z": asyncio.Lock()}
    assert keyed.is_locked("z") is False
