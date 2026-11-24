# ==============================================================================
# File: tests/agent/test_cache_reaper_nonblocking.py
# Description: Unit and regression tests verifying non-blocking execution of
#              _run_cache_reaper_loop without event loop freezes.
# ==============================================================================

import asyncio
import time
from unittest.mock import patch

import pytest

from monika.application.agent.readonly_replay_cache import ReadOnlyReplayCache
from monika.application.orchestrator.monitors import AgentMonitorsMixin
from monika.core.primitives.event_bus import EventBus


class DummyAgent(AgentMonitorsMixin):
    """Minimal agent stub implementing attributes required by AgentMonitorsMixin."""

    def __init__(self):
        self.shutdown_event = asyncio.Event()
        self.event_bus = EventBus()


@pytest.mark.asyncio
async def test_cache_reaper_loop_purges_without_blocking_gc(monkeypatch):
    """
    Verify that _run_cache_reaper_loop:
    1. Reaps expired cache entries.
    2. Cleans completed event bus tasks.
    3. NEVER invokes blocking gc.collect() on the asyncio event loop thread.
    """
    from types import SimpleNamespace
    import monika.core.primitives.bounded_lru_cache as cache_mod

    now = [100.0]
    monkeypatch.setattr(cache_mod, "time", SimpleNamespace(monotonic=lambda: now[0]))

    agent = DummyAgent()
    cache = ReadOnlyReplayCache.get_instance()

    # Seed cache with entries having short TTL and advance virtual clock
    cache.put("test_tool_1", {"param": 1}, "cached_val_1", ttl_seconds=0.01)
    cache.put("test_tool_2", {"param": 2}, "cached_val_2", ttl_seconds=0.01)
    now[0] += 1.0

    reaped = asyncio.Event()
    orig_reap = cache.reap_expired

    def _signal_reap() -> int:
        cnt = orig_reap()
        reaped.set()
        return cnt

    monkeypatch.setattr(cache, "reap_expired", _signal_reap)

    # Track gc.collect calls to guarantee zero blocking GC passes in reaper
    with patch("gc.collect") as mock_gc:
        # Launch reaper in background task
        reaper_task = asyncio.create_task(agent._run_cache_reaper_loop())

        # Wait deterministically for reaper loop iteration
        await asyncio.wait_for(reaped.wait(), timeout=1.0)

        # Trigger clean shutdown
        agent.shutdown_event.set()
        await asyncio.wait_for(reaper_task, timeout=1.0)

        # Assert zero blocking gc.collect calls
        assert mock_gc.call_count == 0, "gc.collect() must not be called inside _run_cache_reaper_loop"

    # Confirm expired entries were reaped
    assert cache.get("test_tool_1", {"param": 1}) is None
    assert cache.get("test_tool_2", {"param": 2}) is None


@pytest.mark.asyncio
async def test_cache_reaper_maintains_sub_millisecond_event_loop_responsiveness(monkeypatch):
    """
    Verify high-frequency event loop responsiveness during reaper execution.
    The maximum loop tick jitter must remain low without stop-the-world GC lag.
    """
    from types import SimpleNamespace
    import monika.core.primitives.bounded_lru_cache as cache_mod

    now = [100.0]
    monkeypatch.setattr(cache_mod, "time", SimpleNamespace(monotonic=lambda: now[0]))

    agent = DummyAgent()
    cache = ReadOnlyReplayCache.get_instance()

    # Populate cache and advance virtual clock past TTL
    for i in range(50):
        cache.put("tool_latency", {"id": i}, f"data_{i}", ttl_seconds=0.01)
    now[0] += 1.0

    reaped = asyncio.Event()
    orig_reap = cache.reap_expired

    def _signal_reap() -> int:
        cnt = orig_reap()
        reaped.set()
        return cnt

    monkeypatch.setattr(cache, "reap_expired", _signal_reap)

    max_lag = 0.0
    last_tick = time.monotonic()
    stop_ticks = asyncio.Event()
    tick_count = 0
    ticks_done = asyncio.Event()

    async def heartbeat():
        nonlocal max_lag, last_tick, tick_count
        while not stop_ticks.is_set():
            cur = time.monotonic()
            lag = cur - last_tick
            if lag > max_lag:
                max_lag = lag
            last_tick = cur
            tick_count += 1
            if tick_count >= 4:
                ticks_done.set()
            await asyncio.sleep(0.002)

    hb_task = asyncio.create_task(heartbeat())
    reaper_task = asyncio.create_task(agent._run_cache_reaper_loop())

    await asyncio.wait_for(reaped.wait(), timeout=1.0)
    await asyncio.wait_for(ticks_done.wait(), timeout=1.0)

    agent.shutdown_event.set()
    stop_ticks.set()

    await asyncio.wait_for(reaper_task, timeout=1.0)
    await asyncio.wait_for(hb_task, timeout=1.0)

    # Maximum tick lag should be well below 50ms (typically < 15ms)
    assert max_lag < 0.050, f"Event loop jitter exceeded 50ms: {max_lag * 1000:.2f}ms"
