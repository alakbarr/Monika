"""Full statement and branch coverage tests for monika.application.agent.monitors."""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import logging
import multiprocessing
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.monitors import (
    db_health,
    drawdown_monitor,
    margin_monitor,
    memory_supervisor,
    paper_trade_monitor,
    process_guardian,
    scraper_loop,
    startup_watchdog,
)


def _make_shutdown_agent(cycles: int = 1) -> SimpleNamespace:
    event = asyncio.Event()
    calls = {"n": 0}

    def is_set() -> bool:
        return event.is_set()

    async def wait() -> bool:
        calls["n"] += 1
        if calls["n"] >= cycles:
            event.set()
            return True
        raise asyncio.TimeoutError()

    shutdown = SimpleNamespace(is_set=is_set, wait=wait, set=event.set, _raw=event)
    return SimpleNamespace(shutdown_event=shutdown, settings={}, dry_run=False)


# ---------------------------------------------------------------------------
# db_health.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_db_health_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    done_event = asyncio.Event()
    done_event.set()
    await db_health.run_db_health_check(SimpleNamespace(shutdown_event=done_event))

    ping_calls = {"n": 0}
    notify_calls = {"n": 0}

    async def ping_db() -> None:
        ping_calls["n"] += 1
        if ping_calls["n"] >= 2:
            raise RuntimeError("db down")

    async def send_critical(_msg: str) -> None:
        notify_calls["n"] += 1
        if notify_calls["n"] >= 2:
            raise RuntimeError("tg down")

    store = SimpleNamespace(ping_database=ping_db)
    notif = SimpleNamespace(send_critical=send_critical)
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda name, _cls: store if name == "agent_runtime_store" else notif,
    )

    agent = _make_shutdown_agent(cycles=3)
    real_wait_for = asyncio.wait_for

    async def fast_wait_for(coro, timeout=None):
        return await real_wait_for(coro, timeout=0.05)

    try:
        db_health.asyncio.wait_for = fast_wait_for
        await db_health.run_db_health_check(agent)
    finally:
        db_health.asyncio.wait_for = real_wait_for
    assert ping_calls["n"] == 3
    assert notify_calls["n"] == 2


# ---------------------------------------------------------------------------
# paper_trade_monitor.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_paper_trade_monitor_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    done_event = asyncio.Event()
    done_event.set()
    await paper_trade_monitor.run_paper_trade_monitor(SimpleNamespace(shutdown_event=done_event, settings={}))

    class _TxCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_a):
            return False

    cycle = {"n": 0}
    sched = SimpleNamespace(_update_adaptive_thresholds_realtime=AsyncMock())

    class _FakeTracker:
        def __init__(self, _settings) -> None:
            pass

        async def check_and_close_trades(self, _session):
            cycle["n"] += 1
            if cycle["n"] == 1:
                return [{"symbol": "EURUSD", "exit_reason": "TP"}]
            if cycle["n"] == 2:
                return [{"symbol": "XAUUSD", "exit_reason": "SL"}]
            if cycle["n"] == 3:
                return []
            raise RuntimeError("boom")

    store = SimpleNamespace(open_tx=lambda: _TxCtx())
    monkeypatch.setattr("monika.core.container.resolve_port", lambda *_a: store)
    monkeypatch.setattr("monika.application.analytics.paper_tracker.PaperTracker", _FakeTracker)
    monkeypatch.setattr(
        "monika.application.analytics.news_classification_tracker.resolve_pending_news_outcomes",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "monika.application.calibration.prescreen_calibrator.resolve_pending_prescreen_logs",
        AsyncMock(),
    )

    agent = _make_shutdown_agent(cycles=4)
    agent.cycle_scheduler = sched
    real_wait_for = asyncio.wait_for

    async def fast_wait_for(coro, timeout=None):
        if cycle["n"] == 1:
            agent.cycle_scheduler = None
        return await real_wait_for(coro, timeout=0.05)

    try:
        paper_trade_monitor.asyncio.wait_for = fast_wait_for
        await paper_trade_monitor.run_paper_trade_monitor(agent)
    finally:
        paper_trade_monitor.asyncio.wait_for = real_wait_for
    sched._update_adaptive_thresholds_realtime.assert_awaited_once()


# ---------------------------------------------------------------------------
# scraper_loop.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scraper_loop_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    done_event = asyncio.Event()
    done_event.set()
    await scraper_loop.run_scraper_loop(SimpleNamespace(shutdown_event=done_event, settings={}))

    class _TxCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_a):
            return False

    now_utc = dt.datetime(2026, 11, 21, 12, 0, tzinfo=dt.timezone.utc)
    weekday_utc = dt.datetime(2026, 11, 23, 12, 0, tzinfo=dt.timezone.utc)
    dt_seq = iter([now_utc, now_utc, now_utc, weekday_utc, weekday_utc, weekday_utc, weekday_utc])

    class _FakeDatetime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return next(dt_seq, weekday_utc)

    monkeypatch.setattr(scraper_loop, "datetime", _FakeDatetime)

    last_vals = iter(
        [
            "2026-11-21T09:00:00+00:00",
            "2026-11-21T11:30:00",
            "not-an-iso",
            None,
            "2026-11-23T11:50:00+00:00",
        ]
    )
    raise_store = {"flag": False}

    upserts: list[tuple[str, str]] = []
    unscored_seq = iter([False, False, True, True])

    class _FakeStore:
        async def get_system_config_value(self, _key: str):
            if raise_store["flag"]:
                raise RuntimeError("store error")
            return next(last_vals, None)

        async def upsert_system_config(self, **kw):
            upserts.append((str(kw.get("key")), str(kw.get("value"))))
            return None

        async def has_unscored_news_items(self, **_kw):
            return next(unscored_seq, False)

        def open_tx(self, *, read_only: bool = False):
            return _TxCtx()

    prune_calls = {"n": 0}

    def prune_fn() -> None:
        prune_calls["n"] += 1
        if prune_calls["n"] == 1:
            raise RuntimeError("prune fail")

    ops = SimpleNamespace(prune_browser_profile_caches=prune_fn)
    store = _FakeStore()
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda name, _cls: store if name == "agent_runtime_store" else ops,
    )

    run_calls = {"n": 0}

    class _FakeRunner:
        def __init__(self, _settings) -> None:
            pass

        async def run_all(self) -> dict[str, object]:
            run_calls["n"] += 1
            if run_calls["n"] == 1:
                raise asyncio.TimeoutError()
            if run_calls["n"] == 2:
                return {"rss": {"saved": 2}, "saved": 0}
            return None

        def stop(self) -> None:
            pass

    digest_mock = AsyncMock()
    classify_mock = AsyncMock()

    class _FakeDigest:
        def __init__(self, _settings) -> None:
            pass

        async def classify_unscored_news(self, session, hours_back=2):
            await classify_mock(session, hours_back=hours_back)

        async def create_news_digest(self, session, hours_back=12):
            await digest_mock(session, hours_back=hours_back)

    monkeypatch.setattr("monika.application.scheduler.scraper_runner.ScraperRunner", _FakeRunner)
    monkeypatch.setattr("monika.application.analysis.prefetch.news_digest.NewsDigestProcessor", _FakeDigest)

    agent = _make_shutdown_agent(cycles=6)
    real_wait_for = asyncio.wait_for
    loop_step = {"n": 0}

    async def fast_wait_for(coro, timeout=None):
        if timeout == 3600:
            loop_step["n"] += 1
            if loop_step["n"] == 5:
                raise_store["flag"] = True
            return await real_wait_for(coro, timeout=0.05)
        return await coro

    try:
        scraper_loop.asyncio.wait_for = fast_wait_for
        await scraper_loop.run_scraper_loop(agent)
    finally:
        scraper_loop.asyncio.wait_for = real_wait_for
    assert run_calls["n"] >= 2
    assert digest_mock.await_count >= 1
    # Timed-out scrape does NOT stamp last_scraper_run_at; subsequent non-timeout cycles do
    assert run_calls["n"] == 3
    assert len([k for k, _ in upserts if k == "last_scraper_run_at"]) == 2
    # Cycle 1 (skipped, unscored=False) & Cycle 2 (timed out, unscored=False) skip classify; cycles 3..5 wake it
    assert classify_mock.await_count >= 2


# ---------------------------------------------------------------------------
# margin_monitor.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_margin_monitor_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    done_event = asyncio.Event()
    done_event.set()
    rec_never = asyncio.Event()
    agent_done = SimpleNamespace(shutdown_event=done_event, _recovery_complete=rec_never)
    real_wait_for = asyncio.wait_for

    async def instant_wait_for(coro, timeout=None):
        if timeout == 180.0:
            return await real_wait_for(coro, timeout=0.001)
        return await real_wait_for(coro, timeout=0.01)

    try:
        margin_monitor.asyncio.wait_for = instant_wait_for
        await margin_monitor.run_margin_monitor(agent_done, alert_threshold_pct=200.0, poll_interval=0.01)
    finally:
        margin_monitor.asyncio.wait_for = real_wait_for

    cache_state = {"fresh": True, "open": False}

    class _FakeCache:
        def is_fresh(self) -> bool:
            return cache_state["fresh"]

        @property
        def has_any_open_positions(self) -> bool:
            return cache_state["open"]

    monkeypatch.setattr(
        "monika.application.scheduler.position_state_cache.get_position_state_cache", lambda: _FakeCache()
    )

    send_calls = {"n": 0}

    async def send_warn(_msg: str) -> None:
        send_calls["n"] += 1
        if send_calls["n"] == 2:
            raise RuntimeError("notify fail")

    notifier = SimpleNamespace(send_warning=send_warn)
    monkeypatch.setattr(margin_monitor, "AgentNotifier", lambda: notifier)
    monkeypatch.setattr(
        margin_monitor,
        "resolve_port",
        lambda *_a: SimpleNamespace(create_notifier=lambda: notifier),
    )
    assert margin_monitor.AgentNotifier() is notifier

    loop_times = iter([400.0, 410.0, 800.0])
    fake_loop = SimpleNamespace(time=lambda: next(loop_times, 800.0))
    orig_get_event_loop = asyncio.get_event_loop

    step = {"n": 0}
    broker_mock = SimpleNamespace(get_account_info=AsyncMock())
    mt5_mock = SimpleNamespace(is_connected=AsyncMock(), get_account_info=AsyncMock())
    agent = _make_shutdown_agent(cycles=10)

    async def wait_for_cycles(coro, timeout=None):
        step["n"] += 1
        if step["n"] == 1:
            cache_state["fresh"] = False
            agent.execution_service = None
        elif step["n"] == 2:
            broker_mock.get_account_info = AsyncMock(side_effect=RuntimeError("adapter err"))
            mt5_mock.is_connected = AsyncMock(return_value=False)
            agent.execution_service = SimpleNamespace(broker_adapter=broker_mock, mt5=mt5_mock)
        elif step["n"] == 3:
            mt5_mock.is_connected = AsyncMock(side_effect=RuntimeError("mt5 err"))
            agent.execution_service = SimpleNamespace(broker_adapter=None, mt5=mt5_mock)
        elif step["n"] == 4:
            mt5_mock.is_connected = AsyncMock(return_value=True)
            mt5_mock.get_account_info = AsyncMock(
                return_value={"margin_level": 120.0, "margin": 100.0, "equity": 120.0}
            )
        elif step["n"] == 5:
            broker_mock.get_account_info = AsyncMock(
                return_value={"margin_level": 110.0, "margin": 100.0, "equity": 110.0}
            )
            agent.execution_service = SimpleNamespace(broker_adapter=broker_mock, mt5=None)
        elif step["n"] == 6:
            broker_mock.get_account_info = AsyncMock(
                return_value={"margin_level": 90.0, "margin": 100.0, "equity": 90.0}
            )
        elif step["n"] == 7:
            broker_mock.get_account_info = AsyncMock(
                return_value={"margin_level": 250.0, "margin": 100.0, "equity": 250.0}
            )
        elif step["n"] == 8:
            broker_mock.get_account_info = AsyncMock(
                return_value={"margin_level": None, "margin": 0.0, "equity": 100.0}
            )
        elif step["n"] == 9:
            monkeypatch.setattr(
                "monika.application.scheduler.position_state_cache.get_position_state_cache",
                lambda: (_ for _ in ()).throw(RuntimeError("cache boom")),
            )
        return await real_wait_for(coro, timeout=0.02)

    try:
        margin_monitor.asyncio.get_event_loop = lambda: fake_loop
        margin_monitor.asyncio.wait_for = wait_for_cycles
        await margin_monitor.run_margin_monitor(agent, alert_threshold_pct=200.0, poll_interval=0.01)
    finally:
        margin_monitor.asyncio.get_event_loop = orig_get_event_loop
        margin_monitor.asyncio.wait_for = real_wait_for
    assert send_calls["n"] == 2


# ---------------------------------------------------------------------------
# drawdown_monitor.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_drawdown_monitor_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    done_event = asyncio.Event()
    done_event.set()
    rec_event = asyncio.Event()
    real_wait_for = asyncio.wait_for

    async def fast_rec_wait(coro, timeout=None):
        return await real_wait_for(coro, timeout=0.001)

    try:
        drawdown_monitor.asyncio.wait_for = fast_rec_wait
        await drawdown_monitor.run_floating_drawdown_monitor(
            SimpleNamespace(shutdown_event=done_event, _recovery_complete=rec_event)
        )
    finally:
        drawdown_monitor.asyncio.wait_for = real_wait_for

    kill_mock = AsyncMock()
    broker_mock = SimpleNamespace(get_account_info=AsyncMock())
    mt5_mock = SimpleNamespace(is_connected=AsyncMock(), get_account_info=AsyncMock())

    store_raises = {"flag": False}
    start_val = {"v": "1000.0"}

    class _Store:
        async def get_or_init_system_config(self, **_kw):
            return start_val["v"]

        async def upsert_system_config(self, **_kw):
            if store_raises["flag"]:
                raise RuntimeError("upsert err")

    monkeypatch.setattr("monika.core.container.resolve_port", lambda *_a: _Store())

    mono_vals = iter(
        [
            100.0,
            105.0,
            450.0,
            500.0,
            501.0,
            502.0,
            503.0,
            2000.0,
            2001.0,
            2002.0,
            2003.0,
            2004.0,
            2005.0,
            2006.0,
            2007.0,
        ]
    )
    monkeypatch.setattr(drawdown_monitor.time, "monotonic", lambda: next(mono_vals, 3000.0))

    day1 = dt.datetime(2026, 11, 23, 10, 0, tzinfo=dt.timezone.utc)
    day2 = dt.datetime(2026, 11, 24, 10, 0, tzinfo=dt.timezone.utc)
    curr_day = {"dt": day1}

    class _FakeDT(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return curr_day["dt"]

    monkeypatch.setattr(drawdown_monitor, "datetime", _FakeDT)

    agent2 = _make_shutdown_agent(cycles=20)
    agent2.settings = {
        "trading": {
            "paper_trading": {"enabled": False},
            "risk": {"max_daily_drawdown_percent": 4.0},
        }
    }
    agent2.execution_service = None
    step = {"n": 0}

    async def step_wait_for(coro, timeout=None):
        step["n"] += 1
        s = step["n"]
        if s == 1:
            broker_mock.get_account_info = AsyncMock(side_effect=RuntimeError("adapter fail"))
            mt5_mock.is_connected = AsyncMock(return_value=False)
            agent2.execution_service = SimpleNamespace(broker_adapter=broker_mock, mt5=mt5_mock, kill_switch=kill_mock)
        elif s == 2:
            mt5_mock.is_connected = AsyncMock(return_value=True)
            mt5_mock.get_account_info = AsyncMock(return_value={"balance": None, "equity": 100.0})
            agent2.execution_service = SimpleNamespace(broker_adapter=None, mt5=mt5_mock, kill_switch=kill_mock)
        elif s == 3:
            mt5_mock.get_account_info = AsyncMock(return_value={"balance": "1000", "equity": "bad"})
        elif s == 4:
            mt5_mock.get_account_info = AsyncMock(return_value={"balance": "0", "equity": "0"})
        elif s == 5:
            # Second non-positive balance within 300s hits throttled False branch of `96->101`
            mt5_mock.get_account_info = AsyncMock(return_value={"balance": "0", "equity": "0"})
        elif s == 6:
            # Degraded terminal_connected=False + event_bus publish
            agent2.event_bus = SimpleNamespace(publish=AsyncMock())
            mt5_mock.get_account_info = AsyncMock(
                return_value={"balance": "0", "equity": "0", "terminal_connected": False}
            )
        elif s == 7:
            agent2.event_bus = SimpleNamespace(publish=AsyncMock(side_effect=RuntimeError("eb err")))
            mt5_mock.get_account_info = AsyncMock(
                return_value={"balance": "1000.0", "equity": "1000.0", "account_mismatch": True}
            )
        elif s == 8:
            agent2.event_bus = None
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1000.0", "equity": "1000.0"})
            agent2.execution_service = SimpleNamespace(broker_adapter=broker_mock, mt5=mt5_mock, kill_switch=kill_mock)
        elif s == 9:
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1000.0", "equity": "1000.1"})
        elif s == 10:
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1001.0", "equity": "1000.1"})
        elif s == 11:
            store_raises["flag"] = True
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1001.0", "equity": "1010.0"})
        elif s == 12:
            store_raises["flag"] = False
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1001.0", "equity": "0.0"})
        elif s == 13:
            curr_day["dt"] = day2
            start_val["v"] = "0.0"
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1001.0", "equity": "-1.0"})
        elif s == 14:
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1000.0", "equity": "940.0"})
        elif s == 15:
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1000.0", "equity": "940.0"})
        elif s == 16:
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1000.0", "equity": "940.0"})
        elif s == 17:
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1000.0", "equity": "990.0"})
        elif s == 18:
            broker_mock.get_account_info = AsyncMock(return_value={"balance": "1000.0", "equity": "990.0"})
        elif s == 19:
            agent2.execution_service = SimpleNamespace(
                broker_adapter=None,
                mt5=SimpleNamespace(is_connected=AsyncMock(side_effect=RuntimeError("outer err"))),
                kill_switch=kill_mock,
            )
        return await real_wait_for(coro, timeout=0.02)

    try:
        drawdown_monitor.asyncio.wait_for = step_wait_for
        await drawdown_monitor.run_floating_drawdown_monitor(agent2)
    finally:
        drawdown_monitor.asyncio.wait_for = real_wait_for
    assert kill_mock.await_count == 2


# ---------------------------------------------------------------------------
# memory_supervisor.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_memory_supervisor_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = memory_supervisor.MemorySupervisor(interval_seconds=0.01, warn_mb=100, compact_mb=200, hard_limit_mb=300)

    monkeypatch.setattr(sup, "_process", SimpleNamespace(memory_info=lambda: (_ for _ in ()).throw(RuntimeError("ps"))))
    assert sup.get_rss_mb() == 0.0

    monkeypatch.setattr(
        "monika.core.primitives.compaction.get_compaction_registry",
        lambda: (_ for _ in ()).throw(RuntimeError("reg err")),
    )
    monkeypatch.setattr(
        "monika.application.services.technical_indicator_service.TechnicalIndicatorService.trim_hot_cache",
        staticmethod(lambda **_kw: (_ for _ in ()).throw(RuntimeError("trim err"))),
    )
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda *_a: (_ for _ in ()).throw(RuntimeError("sqlite err")),
    )
    monkeypatch.setattr(
        memory_supervisor,
        "get_event_bus",
        lambda: (_ for _ in ()).throw(RuntimeError("bus err")),
    )

    fake_torch_ok = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True, empty_cache=lambda: None))
    monkeypatch.setitem(sys.modules, "torch", fake_torch_ok)
    assert sup.compact_memory(reason="test_t3", tier=3)["tier"] == 3

    fake_torch_cpu = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    monkeypatch.setitem(sys.modules, "torch", fake_torch_cpu)
    sup.compact_memory(reason="test_t3_no_cuda", tier=3)

    # get_process_commit_breakdown: missing info, per-process error, empty entries, outer error
    bad_proc = SimpleNamespace(info={"pid": 1, "name": "noinfo", "memory_info": None})

    class _ErrProc:
        @property
        def info(self):
            raise OSError("access denied")

    monkeypatch.setattr(memory_supervisor.psutil, "process_iter", lambda *_a: [bad_proc, _ErrProc()])
    assert sup.get_process_commit_breakdown() == "none"
    monkeypatch.setattr(
        memory_supervisor.psutil, "process_iter", lambda *_a: (_ for _ in ()).throw(RuntimeError("ps iter err"))
    )
    assert sup.get_process_commit_breakdown() == "unavailable"

    fake_torch_err = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: (_ for _ in ()).throw(RuntimeError("c")))
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch_err)
    sup.compact_memory(reason="test_t2", tier=2)

    monkeypatch.delitem(sys.modules, "torch", raising=False)
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda *_a: SimpleNamespace(maintenance=SimpleNamespace(compact_memory_sync=lambda: None)),
    )
    monkeypatch.setattr(memory_supervisor.sys, "platform", "linux")
    sup.compact_memory(reason="test_linux", tier=3)

    sup._running = True
    real_sleep = asyncio.sleep

    async def fake_sleep(_sec: float) -> None:
        return None

    def stop_on_rss() -> float:
        sup._running = False
        return 50.0

    monkeypatch.setattr(sup, "get_rss_mb", stop_on_rss)
    try:
        memory_supervisor.asyncio.sleep = fake_sleep
        await sup.run_loop(stop_event=None)
    finally:
        memory_supervisor.asyncio.sleep = real_sleep

    sup._running = True
    sleep_calls = {"n": 0}

    async def stop_during_sleep(_sec: float) -> None:
        sleep_calls["n"] += 1
        if sleep_calls["n"] == 2:
            sup._running = False

    monkeypatch.setattr(sup, "get_rss_mb", lambda: 50.0)
    try:
        memory_supervisor.asyncio.sleep = stop_during_sleep
        await sup.run_loop(stop_event=None)
    finally:
        memory_supervisor.asyncio.sleep = real_sleep

    rss_seq = iter([350.0, 355.0, 460.0, 250.0, 250.0, 150.0, 150.0, 50.0, 50.0, 50.0])
    monkeypatch.setattr(sup, "get_rss_mb", lambda: next(rss_seq, 50.0))
    monkeypatch.setattr(sup, "compact_memory", lambda **_kw: {})
    mono_seq = iter([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0])
    monkeypatch.setattr(memory_supervisor.time, "monotonic", lambda: next(mono_seq, 100.0))

    stop_ev = asyncio.Event()
    wait_calls = {"n": 0}
    real_wait_for = asyncio.wait_for

    async def loop_wait_for(coro, timeout=None):
        wait_calls["n"] += 1
        coro.close()
        if wait_calls["n"] <= 10:
            if wait_calls["n"] == 10:
                sup._cycle_count = 9
            raise asyncio.TimeoutError()
        if wait_calls["n"] == 11:
            raise RuntimeError("loop err")
        raise asyncio.CancelledError()

    try:
        memory_supervisor.asyncio.wait_for = loop_wait_for
        await sup.run_loop(stop_event=stop_ev)
    finally:
        memory_supervisor.asyncio.wait_for = real_wait_for

    stop_ev2 = asyncio.Event()
    stop_ev2.set()
    await sup.run_loop(stop_event=stop_ev2)

    task1 = sup.start()
    task2 = sup.start()
    assert task1 is task2
    sup.stop()
    await asyncio.gather(task1, return_exceptions=True)
    sup.stop()

    stop_ev3 = asyncio.Event()
    stop_ev3.set()
    await memory_supervisor.run_memory_supervisor(stop_event=stop_ev3, interval_seconds=0.01)


# ---------------------------------------------------------------------------
# startup_watchdog.py
# ---------------------------------------------------------------------------


def test_startup_watchdog_sync_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(multiprocessing, "current_process", lambda: SimpleNamespace(name="Worker-1"))
    wd = startup_watchdog.StartupWatchdog(timeout_seconds=1.0)
    wd.start()
    assert not wd._started
    monkeypatch.setenv("MONIKA_ARM_STARTUP_WATCHDOG", "1")
    startup_watchdog.arm_startup_watchdog()
    monkeypatch.delenv("MONIKA_ARM_STARTUP_WATCHDOG", raising=False)
    startup_watchdog.arm_startup_watchdog()

    monkeypatch.setattr(multiprocessing, "current_process", lambda: SimpleNamespace(name="MainProcess"))
    monkeypatch.setattr(sys, "argv", ["app.py", "--multiprocessing-fork"])
    wd.start()
    assert not wd._started

    monkeypatch.setenv("MONIKA_ARM_STARTUP_WATCHDOG", "1")
    startup_watchdog.arm_startup_watchdog()

    monkeypatch.setattr(sys, "argv", ["app.py"])
    monkeypatch.delenv("MONIKA_ARM_STARTUP_WATCHDOG", raising=False)
    startup_watchdog.arm_startup_watchdog()

    orig_get_running = asyncio.get_running_loop
    orig_get_loop = asyncio.get_event_loop
    try:
        asyncio.get_running_loop = lambda: (_ for _ in ()).throw(RuntimeError("no loop"))
        asyncio.get_event_loop = lambda: (_ for _ in ()).throw(RuntimeError("no ev"))
        startup_watchdog.StartupWatchdog._dump_asyncio_tasks_diagnostic()
        asyncio.get_running_loop = lambda: (_ for _ in ()).throw(ValueError("diag err"))
        startup_watchdog.StartupWatchdog._dump_asyncio_tasks_diagnostic()
    finally:
        asyncio.get_running_loop = orig_get_running
        asyncio.get_event_loop = orig_get_loop

    exit_codes: list[int] = []
    monkeypatch.setattr(startup_watchdog.os, "_exit", lambda code: exit_codes.append(code))
    monkeypatch.setattr(startup_watchdog.faulthandler, "enable", lambda: (_ for _ in ()).throw(RuntimeError("fh")))
    monkeypatch.setattr(
        startup_watchdog.faulthandler, "dump_traceback", lambda **_kw: (_ for _ in ()).throw(RuntimeError("dump"))
    )

    cpu_vals = iter([0.0, 2.0, 2.0, 2.0, 2.0])
    now_box = {"t": 100.0}

    def adv_time() -> float:
        now_box["t"] += 20.0
        return now_box["t"]

    orig_process_time = time.process_time
    orig_time = time.time
    orig_sleep = time.sleep
    orig_thread = threading.Thread

    spawned_targets: list[object] = []

    class _FakeThread:
        def __init__(self, target=None, **_kw) -> None:
            self._target = target
            spawned_targets.append(target)

        def start(self) -> None:
            if len(spawned_targets) > 1 and self._target is not None:
                self._target()

    try:
        time.process_time = lambda: next(cpu_vals, 2.0)
        time.time = adv_time
        time.sleep = lambda _s: None
        threading.Thread = _FakeThread
        wd2 = startup_watchdog.StartupWatchdog(
            timeout_seconds=1.0,
            on_deadlock=lambda: (_ for _ in ()).throw(RuntimeError("cb boom")),
            enforce_exit=True,
        )
        wd2.start(timeout_seconds=1.0)
        wd2.start(timeout_seconds=2.0)
        wd2._deadline = 50.0
        wd2._watch()
        wd3 = startup_watchdog.StartupWatchdog(timeout_seconds=1.0, on_deadlock=None, enforce_exit=False)
        wd3._deadline = -10.0
        wd3._watch()
    finally:
        time.process_time = orig_process_time
        time.time = orig_time
        time.sleep = orig_sleep
        threading.Thread = orig_thread
    assert 75 in exit_codes

    monkeypatch.setenv("MONIKA_ARM_STARTUP_WATCHDOG", "1")
    monkeypatch.setattr(startup_watchdog.global_startup_watchdog, "start", lambda timeout_seconds=180.0: None)
    startup_watchdog.arm_startup_watchdog(timeout_s=10.0)
    monkeypatch.delenv("MONIKA_ARM_STARTUP_WATCHDOG", raising=False)


@pytest.mark.asyncio
async def test_startup_watchdog_async_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    async def sleeper() -> None:
        await asyncio.sleep(5.0)

    t = asyncio.create_task(sleeper(), name="wd-test-task")
    await asyncio.sleep(0)
    startup_watchdog.StartupWatchdog._dump_asyncio_tasks_diagnostic()

    fake_task = SimpleNamespace(done=lambda: False, get_name=lambda: "fake", get_stack=lambda: [])
    orig_all_tasks = asyncio.all_tasks
    try:
        asyncio.all_tasks = lambda _loop=None: [fake_task]
        startup_watchdog.StartupWatchdog._dump_asyncio_tasks_diagnostic()
        asyncio.all_tasks = lambda _loop=None: []
        startup_watchdog.StartupWatchdog._dump_asyncio_tasks_diagnostic()
    finally:
        asyncio.all_tasks = orig_all_tasks
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)

    assert await startup_watchdog.verify_broker_ping(None) is False
    assert (
        await startup_watchdog.verify_broker_ping(SimpleNamespace(is_connected=AsyncMock(return_value=False))) is False
    )
    assert (
        await startup_watchdog.verify_broker_ping(
            SimpleNamespace(is_connected=AsyncMock(return_value=True), get_account_info=lambda: {"equity": 100})
        )
        is True
    )
    assert await startup_watchdog.verify_broker_ping(SimpleNamespace()) is True
    assert (
        await startup_watchdog.verify_broker_ping(
            SimpleNamespace(is_connected=AsyncMock(side_effect=RuntimeError("ping")))
        )
        is False
    )

    assert await startup_watchdog.verify_data_feed_freshness(None, ["EURUSD"]) == {}
    assert await startup_watchdog.verify_data_feed_freshness(SimpleNamespace(), ["EURUSD"]) == {"EURUSD": True}
    bad_client = SimpleNamespace(get_current_price=lambda _sym: "bad")
    assert await startup_watchdog.verify_data_feed_freshness(bad_client, ["EURUSD"]) == {"EURUSD": False}
    err_client = SimpleNamespace(get_current_price=AsyncMock(side_effect=RuntimeError("quote")))
    assert await startup_watchdog.verify_data_feed_freshness(err_client, ["EURUSD"]) == {"EURUSD": False}

    pam = SimpleNamespace(
        reconcile_at_boot=AsyncMock(return_value=[{"status": "RECONCILED_AMBIGUOUS"}]),
        has_ambiguous_actions=lambda: True,
    )
    eg = SimpleNamespace(require_reconciliation=MagicMock())
    mt5_obj = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        get_account_info=AsyncMock(return_value={"ok": True}),
        get_current_price=AsyncMock(return_value={"ask": 1.1, "bid": 1.09}),
        pending_action_manager=pam,
    )
    exec_svc = SimpleNamespace(
        mt5=mt5_obj,
        broker_adapter=mt5_obj,
        sync_positions=AsyncMock(),
        reconcile_inflight_orders=AsyncMock(),
        effect_gate=eg,
    )
    preflight_agent = SimpleNamespace(mt5_client=None, execution_service=exec_svc, dry_run=False, settings={})
    res = await startup_watchdog.run_cold_start_preflight(preflight_agent)
    assert res["ready"] is True
    eg.require_reconciliation.assert_called_once()

    exec_svc_min = SimpleNamespace(
        mt5=mt5_obj,
        broker_adapter=mt5_obj,
        sync_positions=AsyncMock(),
        effect_gate=None,
    )
    preflight_agent_min = SimpleNamespace(mt5_client=None, execution_service=exec_svc_min, dry_run=False, settings={})
    res_min = await startup_watchdog.run_cold_start_preflight(preflight_agent_min)
    assert res_min["ready"] is True

    exec_svc.sync_positions = AsyncMock(side_effect=RuntimeError("sync fail"))
    preflight_agent.dry_run = True
    res2 = await startup_watchdog.run_cold_start_preflight(preflight_agent)
    assert res2["positions_reconciled"] is True


# ---------------------------------------------------------------------------
# process_guardian.py
# ---------------------------------------------------------------------------


def _invoke_handler(
    method: str,
    path: str,
    *,
    primary_pid: int | None = None,
    shutdown_flag: threading.Event | None = None,
    stale_threshold: float = 240.0,
) -> tuple[int, bytes]:
    handler = process_guardian.GuardianRequestHandler.__new__(process_guardian.GuardianRequestHandler)
    handler.path = path
    handler.primary_pid = primary_pid
    handler.shutdown_flag = shutdown_flag
    handler.stale_threshold = stale_threshold
    handler.wfile = io.BytesIO()
    status_holder = {"code": 0}
    handler.send_response = lambda code: status_holder.__setitem__("code", code)
    handler.send_header = lambda *_a: None
    handler.end_headers = lambda: None
    if method == "GET":
        handler.do_GET()
    else:
        handler.do_POST()
    handler.log_message("ignored %s", "arg")
    return status_holder["code"], handler.wfile.getvalue()


def test_process_guardian_sync_paths(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.delenv("GUARDIAN_PORT", raising=False)
    monkeypatch.delenv("GUARDIAN_HEARTBEAT_TIMEOUT_SECONDS", raising=False)

    assert process_guardian._get_data_dir() == tmp_path
    monkeypatch.setattr(process_guardian, "_get_kill_flag_path", lambda: tmp_path / "missing_dir" / "kill.flag")
    assert process_guardian.trigger_emergency_kill("test") is False
    monkeypatch.setattr(process_guardian, "_get_kill_flag_path", lambda: tmp_path / "kill_switch.flag")
    assert process_guardian.trigger_emergency_kill("test") is True

    assert process_guardian.clear_stale_heartbeat_kill_flag(tmp_path / "nope.flag") is False
    bad_flag = tmp_path / "bad.flag"
    bad_flag.write_text("{not json", encoding="utf-8")
    assert process_guardian.clear_stale_heartbeat_kill_flag(bad_flag) is False
    fin_flag = tmp_path / "fin.flag"
    fin_flag.write_text(json.dumps({"source": "DrawdownMonitor"}), encoding="utf-8")
    assert process_guardian.clear_stale_heartbeat_kill_flag(fin_flag) is False
    hb_flag = tmp_path / "hb.flag"
    hb_flag.write_text(json.dumps({"source": "HeartbeatStale_300s"}), encoding="utf-8")
    assert process_guardian.clear_stale_heartbeat_kill_flag(hb_flag) is True
    assert not hb_flag.exists()

    hb_path = tmp_path / "monika_main.hb"
    hb_path.unlink(missing_ok=True)
    code, _ = _invoke_handler("GET", "/status")
    assert code == 200
    hb_path.write_text("bad-float", encoding="utf-8")
    code, _ = _invoke_handler("GET", "/health")
    assert code == 200
    hb_path.write_text(str(time.time()), encoding="utf-8")
    code, body = _invoke_handler("GET", "/status")
    assert code == 200 and json.loads(body)["primary_alive"] is True
    code, _ = _invoke_handler("GET", "/unknown")
    assert code == 404
    code, _ = _invoke_handler("POST", "/unknown")
    assert code == 404

    fake_proc = SimpleNamespace(terminate=MagicMock())
    monkeypatch.setattr("psutil.pid_exists", lambda pid: pid == 99999)
    monkeypatch.setattr("psutil.Process", lambda _pid: fake_proc)
    code, _ = _invoke_handler("POST", "/kill", primary_pid=99999)
    assert code == 200
    fake_proc.terminate.assert_called_once()

    monkeypatch.setattr("psutil.pid_exists", lambda _pid: (_ for _ in ()).throw(RuntimeError("ps err")))
    assert _invoke_handler("POST", "/kill", primary_pid=99999)[0] == 200

    monkeypatch.setattr("psutil.pid_exists", lambda _pid: False)
    assert _invoke_handler("POST", "/kill", primary_pid=99998)[0] == 200

    flag = threading.Event()
    assert _invoke_handler("POST", "/shutdown", shutdown_flag=flag)[0] == 200 and flag.is_set()
    assert _invoke_handler("POST", "/shutdown", shutdown_flag=None)[0] == 200

    stop_ev = threading.Event()
    monkeypatch.setattr(
        "monika.application.agent.monitors.startup_watchdog.global_startup_watchdog",
        SimpleNamespace(mark_complete=lambda: (_ for _ in ()).throw(RuntimeError("wd err"))),
    )
    monkeypatch.setattr(
        process_guardian.http.server,
        "ThreadingHTTPServer",
        lambda *_a: (_ for _ in ()).throw(OSError("bind fail")),
    )
    time_vals = iter([100.0, 115.0, 115.0, 200.0, 202.0, 202.0, 202.0, 204.0, 206.0, 500.0])
    orig_time = time.time
    orig_sleep = time.sleep
    try:
        time.time = lambda: next(time_vals, 500.0)
        time.sleep = lambda _s: None
        monkeypatch.setattr("psutil.pid_exists", lambda _pid: False)
        process_guardian._run_guardian_loop(0, 12345, stop_ev, stale_threshold=10.0)
    finally:
        time.time = orig_time
        time.sleep = orig_sleep

    class _FakeServer:
        def __init__(self, *_a) -> None:
            self.timeout = 1.0

        def serve_forever(self) -> None:
            return None

        def shutdown(self) -> None:
            raise RuntimeError("shutdown err")

        def server_close(self) -> None:
            pass

    monkeypatch.setattr(process_guardian.http.server, "ThreadingHTTPServer", _FakeServer)
    hb_path.write_text("10.0", encoding="utf-8")
    loop_iter = {"n": 0}

    def step_sleep(_s: float) -> None:
        loop_iter["n"] += 1
        if loop_iter["n"] == 3:
            raise KeyboardInterrupt()

    try:
        time.time = lambda: 500.0
        time.sleep = step_sleep
        monkeypatch.setattr("psutil.pid_exists", lambda pid: pid == 99999)
        monkeypatch.setattr(
            "psutil.Process",
            lambda _pid: SimpleNamespace(terminate=lambda: (_ for _ in ()).throw(RuntimeError("term"))),
        )
        process_guardian._run_guardian_loop(0, 99999, stop_ev, stale_threshold=10.0)
    finally:
        time.time = orig_time
        time.sleep = orig_sleep

    hb_path.write_text("bad", encoding="utf-8")
    t_state = {"t": 100.0, "calls": 0}

    def guardian_time() -> float:
        t_state["calls"] += 1
        if t_state["calls"] == 2:
            t_state["t"] += 20.0
        else:
            t_state["t"] += 1.0
        return t_state["t"]

    orig_write = process_guardian.Path.write_text
    pid_calls = {"n": 0}

    def pid_check(_pid: int) -> bool:
        pid_calls["n"] += 1
        if pid_calls["n"] == 1:
            raise RuntimeError("psutil err")
        if pid_calls["n"] >= 3:
            stop_ev.set()
        return True

    try:
        time.time = guardian_time
        time.sleep = lambda _s: None
        process_guardian.Path.write_text = lambda *_a, **_kw: (_ for _ in ()).throw(OSError("ro"))
        monkeypatch.setattr("psutil.pid_exists", pid_check)
        process_guardian._run_guardian_loop(0, 99999, stop_ev, stale_threshold=5.0)
    finally:
        time.time = orig_time
        time.sleep = orig_sleep
        process_guardian.Path.write_text = orig_write

    # Stale hb with primary_pid=0 (skips psutil checks at 307 & 325) + missing hb_path (292->325)
    stop_ev_z = threading.Event()
    hb_path.write_text("10.0", encoding="utf-8")
    z_calls = {"n": 0}

    def zero_pid_sleep(_s: float) -> None:
        z_calls["n"] += 1
        if z_calls["n"] == 2:
            hb_path.unlink(missing_ok=True)
        elif z_calls["n"] >= 3:
            stop_ev_z.set()

    try:
        time.time = lambda: 500.0
        time.sleep = zero_pid_sleep
        process_guardian._run_guardian_loop(0, 0, stop_ev_z, stale_threshold=5.0)
    finally:
        time.time = orig_time
        time.sleep = orig_sleep

    # Stale hb with primary_pid=99999 where pid_exists(99999) is False (311->325)
    stop_ev_dead = threading.Event()
    hb_path.write_text("10.0", encoding="utf-8")
    try:
        time.time = lambda: 500.0
        time.sleep = lambda _s: None
        monkeypatch.setattr("psutil.pid_exists", lambda _pid: False)
        process_guardian._run_guardian_loop(0, 99999, stop_ev_dead, stale_threshold=5.0)
    finally:
        time.time = orig_time
        time.sleep = orig_sleep

    monkeypatch.setenv("GUARDIAN_HEARTBEAT_TIMEOUT_SECONDS", "bad")
    assert (
        process_guardian.GuardianSupervisor().heartbeat_stale_threshold_seconds
        == process_guardian.HEARTBEAT_STALE_THRESHOLD_SECONDS
    )
    monkeypatch.setenv("GUARDIAN_HEARTBEAT_TIMEOUT_SECONDS", "123")
    assert process_guardian.GuardianSupervisor().heartbeat_stale_threshold_seconds == 123.0
    monkeypatch.delenv("GUARDIAN_HEARTBEAT_TIMEOUT_SECONDS", raising=False)
    s3 = process_guardian.GuardianSupervisor(
        settings={"system": {"guardian": SimpleNamespace(heartbeat_stale_threshold_seconds=77.0)}}
    )
    assert s3.heartbeat_stale_threshold_seconds == 77.0

    # Sync start (no running event loop -> thread fallback)
    class _FakeProc:
        pid = 4242

        def __init__(self, **_kw) -> None:
            self._alive = True

        def start(self) -> None:
            pass

        def is_alive(self) -> bool:
            return self._alive

        def join(self, timeout: float = 0.0) -> None:
            pass

        def terminate(self) -> None:
            self._alive = False

    class _FakeThread:
        def __init__(self, target=None, **_kw) -> None:
            pass

        def start(self) -> None:
            pass

    monkeypatch.setattr(multiprocessing, "Process", _FakeProc)
    orig_thread = threading.Thread
    try:
        threading.Thread = _FakeThread
        s4 = process_guardian.GuardianSupervisor()
        s4.force_spawn_process = True
        s4.start()
        assert s4.is_process_alive is True
        s4.stop()
    finally:
        threading.Thread = orig_thread

    orig_replace = process_guardian.Path.replace
    try:
        process_guardian.Path.replace = lambda *_a: (_ for _ in ()).throw(OSError("repl"))
        s4._write_heartbeat()
        process_guardian.Path.write_text = lambda *_a, **_kw: (_ for _ in ()).throw(OSError("w"))
        s4._write_heartbeat()
    finally:
        process_guardian.Path.replace = orig_replace
        process_guardian.Path.write_text = orig_write

    s4._running = True
    try:
        time.sleep = lambda _s: setattr(s4, "_running", False)
        s4._heartbeat_writer_loop()
    finally:
        time.sleep = orig_sleep

    s4._running = False
    s4._lag_watchdog_stop.clear()
    s4._lag_watchdog_loop()

    s4._running = True
    s4._lag_watchdog_stop.clear()
    s4._last_loop_tick_monotonic = 0.0
    lag_mono = iter([100.0, 100.0, 10.0, 10.0, 200.0, 200.0, 300.0, 300.0])
    orig_mono = time.monotonic
    orig_frames = sys._current_frames
    wait_n = {"n": 0}

    def fake_ev_wait(_sec: float) -> bool:
        wait_n["n"] += 1
        if wait_n["n"] == 3:
            sys._current_frames = lambda: {}
        if wait_n["n"] >= 4:
            s4._lag_watchdog_stop.set()
        return False

    try:
        time.monotonic = lambda: next(lag_mono, 200.0)
        monkeypatch.setattr(s4._lag_watchdog_stop, "wait", fake_ev_wait)
        s4._lag_watchdog_loop()
    finally:
        time.monotonic = orig_mono
        sys._current_frames = orig_frames

    orig_unlink = process_guardian.Path.unlink
    try:
        hb_path.write_text("1.0", encoding="utf-8")
        process_guardian.Path.unlink = lambda *_a, **_kw: (_ for _ in ()).throw(OSError("unlink"))
        s4.stop()
    finally:
        process_guardian.Path.unlink = orig_unlink

    # stop() when _process becomes not alive after join() (506->510) and hb_path missing (512->516)
    hb_path.unlink(missing_ok=True)
    proc_join_dies = SimpleNamespace(
        is_alive=MagicMock(side_effect=[True, False]), join=MagicMock(), terminate=MagicMock()
    )
    s4._process = proc_join_dies
    s4.stop()
    proc_join_dies.terminate.assert_not_called()


@pytest.mark.asyncio
async def test_process_guardian_async_paths(tmp_path, monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)

    # Trigger LogCaptureHandler passive path reliably even under pytest-xdist
    class LogCaptureHandler(logging.Handler):
        def emit(self, record) -> None:
            pass

    fake_handler = LogCaptureHandler()
    root_logger = logging.getLogger()
    root_logger.addHandler(fake_handler)
    try:
        s3 = process_guardian.GuardianSupervisor()
        s3.start()
        s3.start()
        assert s3.is_process_alive is False
    finally:
        root_logger.removeHandler(fake_handler)
    s3._running = False
    s3.force_spawn_process = True

    class _FakeProc:
        pid = 4242

        def __init__(self, **_kw) -> None:
            self._alive = True

        def start(self) -> None:
            pass

        def is_alive(self) -> bool:
            return self._alive

        def join(self, timeout: float = 0.0) -> None:
            pass

        def terminate(self) -> None:
            self._alive = False

    class _FakeThread:
        def __init__(self, target=None, **_kw) -> None:
            pass

        def start(self) -> None:
            pass

    monkeypatch.setattr(multiprocessing, "Process", _FakeProc)
    orig_thread = threading.Thread
    try:
        threading.Thread = _FakeThread
        s3.start()
    finally:
        threading.Thread = orig_thread
    assert s3.is_process_alive is True
    s3.stop()
    await asyncio.gather(s3._heartbeat_task, return_exceptions=True)

    async_ev = asyncio.Event()
    s3._running = True
    real_wait_for = asyncio.wait_for

    async def hb_wait(coro, timeout=None):
        async_ev.set()
        return await real_wait_for(coro, timeout=0.01)

    try:
        process_guardian.asyncio.wait_for = hb_wait
        await s3.start_async_heartbeat(stop_event=async_ev)
    finally:
        process_guardian.asyncio.wait_for = real_wait_for

    async_ev2 = asyncio.Event()
    s3._running = True
    t_cnt = {"n": 0}

    async def hb_wait2(coro, timeout=None):
        t_cnt["n"] += 1
        if t_cnt["n"] == 1:
            return await real_wait_for(coro, timeout=0.005)
        s3._running = False
        async_ev2.set()
        return await real_wait_for(coro, timeout=0.05)

    try:
        process_guardian.asyncio.wait_for = hb_wait2
        await s3.start_async_heartbeat(stop_event=async_ev2)
    finally:
        process_guardian.asyncio.wait_for = real_wait_for

    s3._running = True
    real_sleep = asyncio.sleep

    async def stop_async_sleep(_s: float) -> None:
        s3._running = False

    try:
        process_guardian.asyncio.sleep = stop_async_sleep
        await s3.start_async_heartbeat(stop_event=None)
    finally:
        process_guardian.asyncio.sleep = real_sleep


@pytest.mark.asyncio
async def test_db_health_blank_timeout_error_and_scraper_loop_configurable_timeout(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """db_health formats blank TimeoutError with class name; scraper_loop honors scraping.run_all_timeout_seconds."""
    import logging
    from monika.application.agent.monitors import db_health as dbh_mod
    from monika.application.agent.monitors import scraper_loop as sl_mod

    ev = asyncio.Event()
    sent_alerts: list[str] = []

    async def _fail_ping():
        ev.set()
        raise TimeoutError()

    async def _send_crit(msg: str):
        sent_alerts.append(msg)

    fake_store = SimpleNamespace(
        ping_database=_fail_ping,
        get_system_config_value=AsyncMock(return_value=None),
        upsert_system_config=AsyncMock(),
    )
    fake_notif = SimpleNamespace(send_critical=_send_crit)
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda name, _cls=None: fake_notif if name == "notification_port" else fake_store,
    )
    with caplog.at_level(logging.ERROR, logger="TradingAgent.DBHealth"):
        await dbh_mod.run_db_health_check(SimpleNamespace(shutdown_event=ev))
    assert any("Database health check failed: TimeoutError" in r.message for r in caplog.records)
    assert any("<code>TimeoutError</code>" in m for m in sent_alerts)

    # ScraperLoop honors run_all_timeout_seconds and logs configured seconds
    ev2 = asyncio.Event()
    seen_timeouts: list[float] = []
    real_wait_for = asyncio.wait_for

    async def _cap_wait_for(coro, timeout=None):
        seen_timeouts.append(float(timeout))
        ev2.set()
        coro.close()
        raise TimeoutError()

    class _FakeRunner:
        def __init__(self, _s):
            pass

        async def run_all(self):
            return {}

        def stop(self):
            pass

    monkeypatch.setattr("monika.application.scheduler.scraper_runner.ScraperRunner", _FakeRunner)
    monkeypatch.setattr("monika.application.agent.monitors.scraper_loop.asyncio.wait_for", _cap_wait_for)
    fake_ops = SimpleNamespace(prune_browser_profile_caches=lambda: None)
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda name, _cls=None: fake_ops if name == "agent_runtime_ops_port" else fake_store,
    )
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="TradingAgent.ScraperLoop"):
        await sl_mod.run_scraper_loop(
            SimpleNamespace(shutdown_event=ev2, settings={"scraping": {"run_all_timeout_seconds": 600}})
        )
    assert 600.0 in seen_timeouts
    assert any("timed out after 600s" in r.message for r in caplog.records)
    assert real_wait_for is not None


@pytest.mark.asyncio
async def test_scraper_loop_reuses_runner_via_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    """run_scraper_loop instantiates ScraperRunner once and calls reset(settings) on subsequent cycles."""

    class _TxCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_a):
            return False

    class _FakeStore:
        async def get_system_config_value(self, _key: str):
            return None

        async def upsert_system_config(self, **_kw):
            return None

        async def has_unscored_news_items(self, **_kw):
            return False

        def open_tx(self, *, read_only: bool = False):
            return _TxCtx()

    fake_store = _FakeStore()
    fake_ops = SimpleNamespace(prune_browser_profile_caches=lambda: None)
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda name, _cls=None: fake_ops if name == "agent_runtime_ops_port" else fake_store,
    )

    events: list[str] = []

    class _PersistentRunner:
        instances = 0

        def __init__(self, _settings) -> None:
            _PersistentRunner.instances += 1
            events.append("init")

        def reset(self, _settings=None) -> None:
            events.append("reset")

        async def run_all(self) -> dict[str, object]:
            events.append("run_all")
            return {}

        def stop(self) -> None:
            events.append("stop")

    monkeypatch.setattr("monika.application.scheduler.scraper_runner.ScraperRunner", _PersistentRunner)
    agent = _make_shutdown_agent(cycles=2)
    real_wait_for = asyncio.wait_for

    async def _fast_wait_for(coro, timeout=None):
        if timeout == 3600:
            return await real_wait_for(coro, timeout=0.05)
        return await coro

    try:
        scraper_loop.asyncio.wait_for = _fast_wait_for
        await scraper_loop.run_scraper_loop(agent)
    finally:
        scraper_loop.asyncio.wait_for = real_wait_for

    assert _PersistentRunner.instances == 1
    assert events == ["init", "run_all", "stop", "reset", "run_all", "stop"]
