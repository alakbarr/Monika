"""Wave 14G tests closing exact residual gaps in core/primitives/async_locks.py."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from monika.core.primitives.async_locks import LoopBoundAsyncResource, LoopBoundKeyedLocks


@pytest.mark.asyncio
async def test_loop_bound_resource_race_and_locked_clear() -> None:
    # Covers 83->86 (double-checked locking sees entry already inserted) and 101->100 (open locked loop kept)
    created: list[object] = []

    def _factory() -> object:
        obj = SimpleNamespace(locked=True)
        created.append(obj)
        return obj

    res = LoopBoundAsyncResource(_factory)
    loop = asyncio.get_running_loop()

    # Pre-populate inside guard right before second .get(loop) runs
    class _PrePopGuard:
        def __init__(self, real: threading.Lock) -> None:
            self._real = real
            self.injected = False

        def __enter__(self) -> None:
            self._real.acquire()
            if not self.injected:
                self.injected = True
                res._by_loop[loop] = SimpleNamespace(locked=True)

        def __exit__(self, *_a: object) -> None:
            self._real.release()

    res._guard = _PrePopGuard(threading.Lock())
    val = res.get()
    assert val.locked is True
    assert created == []

    # clear_unlocked keeps open locked loop (101->100)
    removed = res.clear_unlocked(lambda o: bool(o.locked))
    assert removed == 0
    assert loop in res._by_loop


@pytest.mark.asyncio
async def test_loop_bound_keyed_locks_evicts_unlocked_when_at_max_keys() -> None:
    # Covers 217-219 (bucket at _max_keys=16 evicts half of unlocked keys)
    keyed = LoopBoundKeyedLocks(max_keys=16)
    l1 = keyed.get("k1")
    for i in range(2, 17):
        keyed.get(f"k{i}")
    async with l1:
        l17 = keyed.get("k17")
    assert l17 is not None
    loop = asyncio.get_running_loop()
    assert "k1" in keyed._by_loop[loop]
    assert len(keyed._by_loop[loop]) <= 16
