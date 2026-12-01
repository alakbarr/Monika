import asyncio
import pytest
from monika.application.agent.monitors.memory_supervisor import MemorySupervisor, run_memory_supervisor


def test_memory_supervisor_compact():
    supervisor = MemorySupervisor(interval_seconds=1.0)
    res = supervisor.compact_memory(reason="unit_test")
    assert "rss_before_mb" in res
    assert "rss_after_mb" in res
    assert "freed_mb" in res
    assert "gc_collected" in res


@pytest.mark.asyncio
async def test_memory_supervisor_run_loop_stop_event(monkeypatch):
    stop_event = asyncio.Event()
    supervisor = MemorySupervisor(interval_seconds=0.001)
    iterated = asyncio.Event()
    orig_get_rss = supervisor.get_rss_mb

    def _track_rss() -> float:
        iterated.set()
        return orig_get_rss()

    monkeypatch.setattr(supervisor, "get_rss_mb", _track_rss)
    task = asyncio.create_task(supervisor.run_loop(stop_event=stop_event))
    await asyncio.wait_for(iterated.wait(), timeout=1.0)
    stop_event.set()
    await asyncio.wait_for(task, timeout=1.0)
    assert not supervisor._running or stop_event.is_set()


@pytest.mark.asyncio
async def test_memory_supervisor_low_host_ram_triggers_browser_recycle_and_compaction(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import monika.application.agent.monitors.memory_supervisor as ms_mod

    sup = MemorySupervisor(interval_seconds=0.001, warn_mb=2000.0, compact_mb=2500.0, system_low_ram_mb=512.0)
    # Normal + error paths for get_system_available_ram_mb
    assert sup.get_system_available_ram_mb() > 0.0
    monkeypatch.setattr(ms_mod.psutil, "virtual_memory", lambda: (_ for _ in ()).throw(OSError("no mem")))
    assert sup.get_system_available_ram_mb() == float("inf")

    # _recycle_idle_browser success and error fallback
    fake_ops = SimpleNamespace(arecycle_idle_browser_runtime=AsyncMock(return_value=True))
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda *_a, **_kw: fake_ops)
    assert await sup._recycle_idle_browser() is True
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("no port"))
    )
    assert await sup._recycle_idle_browser() is False

    # run_loop low host available RAM path (2 ticks: first logs warning, second respects cooldown)
    ticks = 0
    stop_ev = asyncio.Event()
    recycled = AsyncMock(return_value=True)
    compacted: list[tuple[str, int]] = []

    monkeypatch.setattr(sup, "get_rss_mb", lambda: 400.0)
    monkeypatch.setattr(sup, "get_system_available_ram_mb", lambda: 128.0)
    monkeypatch.setattr(sup, "_recycle_idle_browser", recycled)

    def _fake_compact(reason: str = "manual", tier: int = 1):
        nonlocal ticks
        compacted.append((reason, tier))
        ticks += 1
        if ticks >= 2:
            stop_ev.set()
        return {}

    monkeypatch.setattr(sup, "compact_memory", _fake_compact)
    await asyncio.wait_for(sup.run_loop(stop_event=stop_ev), timeout=2.0)
    assert recycled.await_count >= 2
    assert len(compacted) >= 2 and compacted[0][1] == 2
