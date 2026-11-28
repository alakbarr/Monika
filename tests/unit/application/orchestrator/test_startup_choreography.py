"""Unit tests for staged boot choreography and shutdown browser cleanup."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import monika.application.bootstrap as bootstrap_mod
from monika.application.orchestrator import startup_choreography as sc_mod


@pytest.mark.asyncio
async def test_wait_cancellable_event_all_branches() -> None:
    ev = asyncio.Event()
    stop_hit = asyncio.Event()
    stop_hit.set()
    assert await sc_mod.wait_cancellable_event(ev, timeout=1.0, stop_events=(stop_hit,)) is False

    ev_set = asyncio.Event()
    ev_set.set()
    assert await sc_mod.wait_cancellable_event(ev_set, timeout=1.0) is True
    assert await sc_mod.wait_cancellable_event(ev, timeout=0.0) is True

    # No stop events: immediate fire + timeout
    ev2 = asyncio.Event()
    asyncio.get_running_loop().call_soon(ev2.set)
    assert await sc_mod.wait_cancellable_event(ev2, timeout=1.0) is True
    assert await sc_mod.wait_cancellable_event(asyncio.Event(), timeout=0.005) is True

    # Stop event present: event wins, stop wins, timeout expires
    ev3 = asyncio.Event()
    stop3 = asyncio.Event()
    asyncio.get_running_loop().call_soon(ev3.set)
    assert await sc_mod.wait_cancellable_event(ev3, timeout=1.0, stop_events=(stop3,)) is True

    ev4 = asyncio.Event()
    stop4 = asyncio.Event()
    asyncio.get_running_loop().call_soon(stop4.set)
    assert await sc_mod.wait_cancellable_event(ev4, timeout=1.0, stop_events=(stop4,)) is False

    assert await sc_mod.wait_cancellable_event(asyncio.Event(), timeout=0.005, stop_events=(asyncio.Event(),)) is True


@pytest.mark.asyncio
async def test_wait_cancellable_sleep_all_branches() -> None:
    stop_set = asyncio.Event()
    stop_set.set()
    assert await sc_mod.wait_cancellable_sleep(1.0, stop_events=(stop_set,)) is False
    assert await sc_mod.wait_cancellable_sleep(0.0, stop_events=(asyncio.Event(),)) is True
    assert await sc_mod.wait_cancellable_sleep(0.001) is True

    # Single stop event: fired vs timeout
    s1 = asyncio.Event()
    asyncio.get_running_loop().call_soon(s1.set)
    assert await sc_mod.wait_cancellable_sleep(1.0, stop_events=(s1,)) is False
    assert await sc_mod.wait_cancellable_sleep(0.005, stop_events=(asyncio.Event(),)) is True

    # Multiple stop events: one fires vs timeout
    sa = asyncio.Event()
    sb = asyncio.Event()
    asyncio.get_running_loop().call_soon(sb.set)
    assert await sc_mod.wait_cancellable_sleep(1.0, stop_events=(sa, sb)) is False
    assert await sc_mod.wait_cancellable_sleep(0.005, stop_events=(asyncio.Event(), asyncio.Event())) is True


@pytest.mark.asyncio
async def test_await_staged_boot_gate_and_runner() -> None:
    stop_early = asyncio.Event()
    stop_early.set()
    assert (
        await sc_mod.await_staged_boot_gate(
            name="scraper_loop",
            recovery_event=asyncio.Event(),
            stop_events=(stop_early,),
        )
        is False
    )

    # Aborted while waiting recovery
    rec = asyncio.Event()
    stop_rec = asyncio.Event()
    asyncio.get_running_loop().call_later(0.005, stop_rec.set)
    assert (
        await sc_mod.await_staged_boot_gate(
            name="market_data_scheduler",
            recovery_event=rec,
            recovery_timeout_seconds=1.0,
            startup_delay_seconds=0.0,
            stop_events=(stop_rec,),
        )
        is False
    )

    # Recovery times out after small cap, then delay aborts on stop
    stop_delay = asyncio.Event()
    asyncio.get_running_loop().call_later(0.02, stop_delay.set)
    assert (
        await sc_mod.await_staged_boot_gate(
            name="active_calendar_poller",
            recovery_event=asyncio.Event(),
            recovery_timeout_seconds=0.005,
            startup_delay_seconds=1.0,
            stop_events=(stop_delay,),
        )
        is False
    )

    # Recovery set + short stagger runs runner
    rec_done = asyncio.Event()
    rec_done.set()
    calls: list[str] = []

    async def _run_job() -> str:
        calls.append("ran")
        return "ok"

    blocked_runner = sc_mod.make_staged_boot_runner(
        "digest_slice_scheduler",
        _run_job,
        recovery_event=rec_done,
        startup_delay_seconds=0.0,
        stop_events=(stop_early,),
    )
    assert await blocked_runner() is None
    assert calls == []

    ok_runner = sc_mod.make_staged_boot_runner(
        "digest_slice_scheduler",
        _run_job,
        recovery_event=rec_done,
        startup_delay_seconds=0.001,
        stop_events=(asyncio.Event(),),
    )
    assert await ok_runner() == "ok"
    assert calls == ["ran"]


@pytest.mark.asyncio
async def test_close_browser_runtime_on_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_ops = SimpleNamespace(aclose_browser_runtime=AsyncMock())
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda _k, _cls: fake_ops)
    await sc_mod.close_browser_runtime_on_shutdown()
    fake_ops.aclose_browser_runtime.assert_awaited_once()

    monkeypatch.setattr(bootstrap_mod, "resolve_port", MagicMock(side_effect=RuntimeError("no port")))
    await sc_mod.close_browser_runtime_on_shutdown()


@pytest.mark.asyncio
async def test_make_staged_boot_runner_respects_component_stop_event() -> None:
    calls: list[str] = []
    comp = SimpleNamespace(_stop_event=asyncio.Event())
    rec = asyncio.Event()
    rec.set()

    async def _run() -> None:
        calls.append("ran")

    wrapped = sc_mod.make_staged_boot_runner(
        "market_data_scheduler",
        _run,
        recovery_event=rec,
        startup_delay_seconds=5.0,
        stop_events=(comp._stop_event,),
    )
    comp._stop_event.set()
    await wrapped()
    assert calls == []


@pytest.mark.asyncio
async def test_await_staged_boot_gate_recovery_completes_before_timeout_and_zero_delay() -> None:
    rec = asyncio.Event()

    async def _set_soon() -> None:
        await asyncio.sleep(0.01)
        rec.set()

    setter = asyncio.create_task(_set_soon())
    ok = await sc_mod.await_staged_boot_gate(
        name="market_data_scheduler",
        recovery_event=rec,
        recovery_timeout_seconds=1.0,
        startup_delay_seconds=0.0,
    )
    await setter
    assert ok is True
