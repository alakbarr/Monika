"""
Tests for PR-16: Dual Heartbeat EA Watchdog.
Verifies EA heartbeat monitoring, staleness detection, circuit breaker trip,
auto-recovery, and HeartbeatManager integration.
"""

import asyncio
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import HeartbeatManager
from monika.infrastructure.brokers.ea_bridge.watchdog import EAWatchdog


def test_watchdog_fresh_heartbeat(tmp_path: Path):
    # Setup test common files directory
    hb_manager = HeartbeatManager(mt5_common_path=str(tmp_path))

    # Write fresh EA heartbeat (5s ago)
    now_ts = int(time.time()) - 5
    hb_manager.ea_heartbeat_file.write_text(str(now_ts), encoding="utf-8")

    tripped = []
    watchdog = EAWatchdog(
        heartbeat_manager=hb_manager,
        stale_threshold_seconds=120.0,
        on_trip_callback=lambda reason: tripped.append(reason),
    )

    is_healthy, stale = watchdog.check_now()
    assert is_healthy is True
    assert stale <= 10
    assert watchdog.is_alive is True
    assert len(tripped) == 0


def test_watchdog_stale_heartbeat_trips(tmp_path: Path):
    hb_manager = HeartbeatManager(mt5_common_path=str(tmp_path))

    # Write stale EA heartbeat (200s ago)
    now_ts = int(time.time()) - 200
    hb_manager.ea_heartbeat_file.write_text(str(now_ts), encoding="utf-8")

    tripped = []
    watchdog = EAWatchdog(
        heartbeat_manager=hb_manager,
        stale_threshold_seconds=120.0,
        on_trip_callback=lambda reason: tripped.append(reason),
    )

    is_healthy, stale = watchdog.check_now()
    assert is_healthy is False
    assert stale >= 190
    assert watchdog.is_alive is False
    assert len(tripped) == 1
    assert "stale" in tripped[0]


def test_watchdog_missing_file_trips(tmp_path: Path):
    hb_manager = HeartbeatManager(mt5_common_path=str(tmp_path))
    if hb_manager.ea_heartbeat_file.exists():
        hb_manager.ea_heartbeat_file.unlink()

    tripped = []
    watchdog = EAWatchdog(
        heartbeat_manager=hb_manager,
        stale_threshold_seconds=120.0,
        on_trip_callback=lambda reason: tripped.append(reason),
    )

    is_healthy, stale = watchdog.check_now()
    assert is_healthy is False
    assert stale == -1
    assert watchdog.is_alive is False
    assert len(tripped) == 1
    assert "missing" in tripped[0]


def test_watchdog_auto_recovery(tmp_path: Path):
    hb_manager = HeartbeatManager(mt5_common_path=str(tmp_path))

    # 1. Start with stale heartbeat
    now_ts = int(time.time()) - 300
    hb_manager.ea_heartbeat_file.write_text(str(now_ts), encoding="utf-8")

    recovered = []
    watchdog = EAWatchdog(
        heartbeat_manager=hb_manager,
        stale_threshold_seconds=120.0,
        on_recover_callback=lambda: recovered.append(True),
    )

    is_healthy1, _ = watchdog.check_now()
    assert is_healthy1 is False
    assert watchdog.is_alive is False

    # 2. EA writes fresh heartbeat
    fresh_ts = int(time.time())
    hb_manager.ea_heartbeat_file.write_text(str(fresh_ts), encoding="utf-8")

    is_healthy2, _ = watchdog.check_now()
    assert is_healthy2 is True
    assert watchdog.is_alive is True
    assert len(recovered) == 1


@pytest.mark.asyncio
async def test_watchdog_async_loop(tmp_path: Path):
    hb_manager = HeartbeatManager(mt5_common_path=str(tmp_path))
    hb_manager.ea_heartbeat_file.write_text(str(int(time.time())), encoding="utf-8")

    watchdog = EAWatchdog(
        heartbeat_manager=hb_manager,
        check_interval_seconds=0.1,
    )

    task = asyncio.create_task(watchdog.run_forever())
    await asyncio.sleep(0.25)
    assert watchdog.is_alive is True

    watchdog.stop()
    await task


def test_heartbeat_manager_get_watchdog_factory(tmp_path: Path):
    hb_manager = HeartbeatManager(mt5_common_path=str(tmp_path))
    wd = hb_manager.get_watchdog(check_interval_seconds=10.0)
    assert isinstance(wd, EAWatchdog)
    assert wd.check_interval == 10.0


def test_watchdog_consecutive_threshold_magic_mismatch_and_fallback_reasons(tmp_path: Path):
    hb_manager = HeartbeatManager(mt5_common_path=str(tmp_path), expected_magic=20250101)
    tripped: list[str] = []
    wd = EAWatchdog(
        heartbeat_manager=hb_manager,
        stale_threshold_seconds=120.0,
        consecutive_failures_threshold=2,
        on_trip_callback=lambda reason: tripped.append(reason),
        on_recover_callback=None,
    )
    # 1st mismatch does not trip yet
    hb_manager.ea_heartbeat_file.write_text(f"{int(time.time())}|magic=42", encoding="utf-8")
    ok1, _ = wd.check_now()
    assert ok1 is False
    assert tripped == []

    # 2nd failure trips; 3rd failure remains tripped without re-emitting
    ok2, stale2 = wd.check_now()
    assert ok2 is False
    assert wd.last_stale_seconds == stale2
    assert len(tripped) == 1 and "mismatch" in tripped[0]
    ok3, _ = wd.check_now()
    assert ok3 is False
    assert len(tripped) == 1

    # Recover with on_recover_callback=None and matching magic
    hb_manager.ea_heartbeat_file.write_text(f"{int(time.time())}|magic=20250101", encoding="utf-8")
    ok4, _ = wd.check_now()
    assert ok4 is True
    assert wd.is_alive is True

    # Verify watchdog fallback reason formatting when injected manager omits last_failure_reason
    for stale_val, substr in [(-45, "clock skewed"), (300, "stale"), (-1, "missing")]:
        stub_mgr = MagicMock()
        stub_mgr.expected_magic = None
        stub_mgr.last_failure_reason = None
        stub_mgr.check_ea_alive.return_value = (False, stale_val)
        stub_trips: list[str] = []
        stub_wd = EAWatchdog(
            heartbeat_manager=stub_mgr,
            stale_threshold_seconds=120.0,
            on_trip_callback=lambda reason, acc=stub_trips: acc.append(reason),
        )
        healthy, _ = stub_wd.check_now()
        assert healthy is False
        assert substr in stub_trips[0]


def test_watchdog_eventbus_and_callback_error_isolation(tmp_path: Path):
    hb_manager = HeartbeatManager(mt5_common_path=str(tmp_path))

    def bad_trip(_reason: str):
        raise RuntimeError("trip hook failed")

    def bad_recover():
        raise RuntimeError("recover hook failed")

    wd = EAWatchdog(
        heartbeat_manager=hb_manager,
        stale_threshold_seconds=120.0,
        on_trip_callback=bad_trip,
        on_recover_callback=bad_recover,
    )
    with patch("monika.core.primitives.event_bus.get_event_bus", side_effect=RuntimeError("bus down")):
        assert wd.check_now()[0] is False
        assert wd._tripped is True
        hb_manager.ea_heartbeat_file.write_text(str(int(time.time())), encoding="utf-8")
        assert wd.check_now()[0] is True
        assert wd._tripped is False


@pytest.mark.asyncio
async def test_watchdog_async_exception_and_cross_thread_dispatch(tmp_path: Path, monkeypatch):
    hb_manager = HeartbeatManager(mt5_common_path=str(tmp_path))
    wd = EAWatchdog(heartbeat_manager=hb_manager, check_interval_seconds=0.02)

    def broken_check():
        raise RuntimeError("boom")

    monkeypatch.setattr(wd, "check_now", broken_check)
    task = asyncio.create_task(wd.run_forever())
    await asyncio.sleep(0.05)

    t = threading.Thread(target=wd.stop)
    t.start()
    t.join(timeout=2.0)
    await task
    assert not wd._running

    # Different running loop branch via background event loop thread
    other_loop = asyncio.new_event_loop()
    loop_ready = threading.Event()
    dispatched = threading.Event()

    def run_other_loop() -> None:
        asyncio.set_event_loop(other_loop)
        other_loop.call_soon(loop_ready.set)
        other_loop.run_forever()

    loop_thread = threading.Thread(target=run_other_loop)
    loop_thread.start()
    try:
        assert loop_ready.wait(timeout=2.0)
        wd._loop = other_loop
        wd._dispatch_to_loop(dispatched.set)
        assert dispatched.wait(timeout=2.0)
    finally:
        other_loop.call_soon_threadsafe(other_loop.stop)
        loop_thread.join(timeout=2.0)
        other_loop.close()


def test_watchdog_paper_trading_and_stale_log_throttle(tmp_path: Path):
    hb_manager = HeartbeatManager(mt5_common_path=str(tmp_path))
    hb_manager.ea_heartbeat_file.write_text(str(int(time.time()) - 300), encoding="utf-8")

    # Throttle branch on HeartbeatManager: 2nd stale call within 60s logs debug instead of repeating warning
    alive1, stale1 = hb_manager.check_ea_alive(stale_threshold_seconds=120.0)
    alive2, stale2 = hb_manager.check_ea_alive(stale_threshold_seconds=120.0)
    assert alive1 is False and alive2 is False and stale1 >= 290 and stale2 >= 290

    wd_paper = EAWatchdog(heartbeat_manager=hb_manager, stale_threshold_seconds=120.0)
    wd_paper.paper_trading = True
    assert wd_paper.check_now()[0] is False
    assert wd_paper._tripped is True
