import asyncio
import logging
import platform
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from monika.core.primitives.event_bus import CircuitBreakerEvent, get_event_bus
from monika.infrastructure.brokers.ea_bridge import heartbeat_writer
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import (
    EA_STALE_THRESHOLD_SECONDS,
    HEARTBEAT_INTERVAL_SECONDS,
    HeartbeatManager,
    _extract_expected_magic,
    _get_default_mt5_common,
    parse_ea_heartbeat_payload,
)


class TestHeartbeatManager:
    @pytest.fixture
    def mock_path(self, tmp_path):
        return str(tmp_path)

    def test_init(self, mock_path):
        assert HEARTBEAT_INTERVAL_SECONDS == 15
        assert EA_STALE_THRESHOLD_SECONDS == 240
        manager = HeartbeatManager(mock_path)
        assert manager.common_path == Path(mock_path)
        assert manager.heartbeat_file == Path(mock_path) / "ai_agent_heartbeat.txt"
        assert manager.ea_heartbeat_file == Path(mock_path) / "ea_heartbeat.txt"
        assert not hasattr(manager, "legacy_heartbeat_file")
        assert not manager._running

    def test_write_heartbeat(self, mock_path):
        manager = HeartbeatManager(mock_path)
        with patch("time.time", return_value=1234567890.0):
            manager._write_heartbeat()

        assert manager.heartbeat_file.exists()
        assert not (Path(mock_path) / "claude_agent_heartbeat.txt").exists()
        assert manager.heartbeat_file.read_text(encoding="utf-8") == "1234567890"

    def test_write_heartbeat_error(self, mock_path):
        manager = HeartbeatManager(mock_path)
        with patch.object(Path, "mkdir", side_effect=Exception("Failed to make dir")):
            manager._write_heartbeat()
        assert not manager.heartbeat_file.exists()

    def test_check_ea_alive_no_file(self, mock_path):
        manager = HeartbeatManager(mock_path)
        is_alive, stale = manager.check_ea_alive()
        assert not is_alive
        assert stale == -1

    def test_check_ea_alive_valid(self, mock_path):
        manager = HeartbeatManager(mock_path)
        current_time = int(time.time())
        manager.ea_heartbeat_file.write_text(str(current_time - 10), encoding="utf-16-le")

        is_alive, stale = manager.check_ea_alive()
        assert is_alive
        assert 0 <= stale <= 11

    def test_check_ea_alive_stale(self, mock_path, caplog):
        manager = HeartbeatManager(mock_path)
        current_time = int(time.time())
        manager.ea_heartbeat_file.write_text(str(current_time - EA_STALE_THRESHOLD_SECONDS - 10), encoding="utf-16-le")

        with caplog.at_level(logging.DEBUG, logger="TradingAgent.Heartbeat"):
            is_alive_quiet, stale_quiet = manager.check_ea_alive(log_stale_warning=False)
        assert not is_alive_quiet
        assert stale_quiet >= EA_STALE_THRESHOLD_SECONDS + 10
        assert manager.last_failure_reason is not None and "stale" in manager.last_failure_reason
        assert manager._last_stale_warn_mono == 0.0
        assert not any(rec.levelno == logging.WARNING for rec in caplog.records)
        assert any(rec.levelno == logging.DEBUG and "EA heartbeat stale" in rec.message for rec in caplog.records)

        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger="TradingAgent.Heartbeat"):
            is_alive, stale = manager.check_ea_alive()
        assert not is_alive
        assert stale >= EA_STALE_THRESHOLD_SECONDS + 10
        assert any(rec.levelno == logging.WARNING and "EA heartbeat stale" in rec.message for rec in caplog.records)

    def test_check_ea_alive_error(self, mock_path):
        manager = HeartbeatManager(mock_path)
        manager.ea_heartbeat_file.write_text("invalid_int")

        is_alive, stale = manager.check_ea_alive()
        assert not is_alive
        assert stale == -1

    @pytest.mark.asyncio
    async def test_run_forever_and_stop(self, mock_path):
        manager = HeartbeatManager(mock_path)

        # Override write heartbeat to track calls
        manager._write_heartbeat = MagicMock()

        # Run in background
        task = asyncio.create_task(manager.run_forever())

        # Yield to let it start
        await asyncio.sleep(0.01)

        assert manager._running
        manager._write_heartbeat.assert_called_once()

        # Stop the manager
        manager.stop()

        # Wait for task to finish (sleep time will be patched out)
        # But wait, run_forever sleeps for HEARTBEAT_INTERVAL_SECONDS.
        # We need to cancel the sleep or wait for it.
        task.cancel()

        try:
            await task
        except asyncio.CancelledError:
            pass

        assert not manager._running

    def test_default_common_path_non_windows_and_getter(self, tmp_path, monkeypatch):
        monkeypatch.setattr(platform, "system", lambda: "Linux")
        monkeypatch.setenv("MT5_COMMON_FILES_PATH", str(tmp_path / "wine_common"))
        assert _get_default_mt5_common() == str(tmp_path / "wine_common")
        manager = HeartbeatManager(str(tmp_path))
        assert manager.get_common_path() == str(tmp_path)

    def test_parse_payload_and_extract_magic_variants(self, mock_path):
        assert parse_ea_heartbeat_payload("1700000000") == (1700000000, None)
        assert parse_ea_heartbeat_payload("1700000000|ver=1|magic=20250101\x00") == (1700000000, 20250101)
        with pytest.raises(ValueError):
            parse_ea_heartbeat_payload("  \x00 ")
        with pytest.raises(ValueError):
            parse_ea_heartbeat_payload("1700000000|magic=notanint")

        assert _extract_expected_magic(None) is None
        assert _extract_expected_magic({"trading": "bad"}) is None
        assert _extract_expected_magic({"trading": {"mt5": {"magic": True}}}) is None
        assert _extract_expected_magic({"trading": {"mt5": {"magic": 20250101}}}) == 20250101

        mgr_cfg = HeartbeatManager(mock_path, settings={"trading": {"mt5": {"magic": 20250101}}})
        assert mgr_cfg.expected_magic == 20250101

    def test_check_ea_alive_retries_encodings_and_magic_checks(self, mock_path, monkeypatch):
        manager = HeartbeatManager(mock_path, expected_magic=20250101)
        monkeypatch.setattr(heartbeat_writer.time, "sleep", lambda _s: None)

        # Empty file retries 3 times then fails closed
        manager.ea_heartbeat_file.write_text("", encoding="utf-8")
        assert manager.check_ea_alive() == (False, -1)
        assert manager.last_failure_reason == "EA heartbeat file empty"

        # Both UTF-8 and UTF-16LE fail -> retry exhausts cleanly
        manager.ea_heartbeat_file.write_bytes(b"\xff")
        with patch.object(Path, "read_text", side_effect=UnicodeError("bad bytes")):
            assert manager.check_ea_alive() == (False, -1)

        # Legacy plain timestamp remains backward-compatible when magic omitted
        ts_now = int(time.time())
        manager.ea_heartbeat_file.write_text(str(ts_now), encoding="utf-8")
        alive, stale = manager.check_ea_alive()
        assert alive is True
        assert manager.last_ea_magic is None

        # UTF-16LE with matching magic passes
        manager.ea_heartbeat_file.write_text(f"{int(time.time())}|magic=20250101", encoding="utf-16-le")
        alive_u16, _ = manager.check_ea_alive()
        assert alive_u16 is True
        assert manager.last_ea_magic == 20250101

        # Mismatched magic fails closed via configured expected_magic and call override
        manager.ea_heartbeat_file.write_text(f"{int(time.time())}|magic=777", encoding="utf-8")
        alive_mm, stale_mm = manager.check_ea_alive()
        assert alive_mm is False
        assert stale_mm >= -1
        assert manager.last_failure_reason is not None and "mismatch" in manager.last_failure_reason

        manager.ea_heartbeat_file.write_text(f"{int(time.time())}|magic=20250101", encoding="utf-8")
        alive_ov, _ = manager.check_ea_alive(expected_magic=888)
        assert alive_ov is False

    def test_write_failures_arm_estop_publish_event_and_suppress_errors(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MONIKA_HOME", str(tmp_path))
        mgr = HeartbeatManager(str(tmp_path))
        events: list[CircuitBreakerEvent] = []
        bus = get_event_bus()

        with (
            patch(
                "monika.infrastructure.brokers.ea_bridge.heartbeat_writer.atomic_write_text",
                side_effect=OSError("disk full"),
            ),
            patch.object(bus, "publish_nowait", side_effect=lambda evt: events.append(evt)),
        ):
            mgr._write_heartbeat()
            assert mgr._consecutive_write_failures == 1
            mgr._write_heartbeat()
            assert mgr._consecutive_write_failures == 2
            mgr._write_heartbeat()
            assert mgr._consecutive_write_failures == 3
            assert not mgr._running

        assert (tmp_path / "ESTOP").exists()
        assert len(events) == 1
        assert events[0].component == "Python_Heartbeat_Writer"

        # Cover non-fatal exception handlers in arm_estop and _publish_write_failure_event
        with (
            patch(
                "monika.infrastructure.brokers.ea_bridge.heartbeat_writer.atomic_write_text",
                side_effect=OSError("disk full"),
            ),
            patch("monika.core.security.estop.arm_estop", side_effect=RuntimeError("estop fail")),
            patch("monika.core.primitives.event_bus.get_event_bus", side_effect=RuntimeError("bus fail")),
        ):
            mgr._consecutive_write_failures = 2
            mgr._write_heartbeat()
            assert mgr._consecutive_write_failures == 3

    @pytest.mark.asyncio
    async def test_run_forever_timeout_and_cross_thread_stop_dispatch(self, mock_path, monkeypatch):
        monkeypatch.setattr(heartbeat_writer, "HEARTBEAT_INTERVAL_SECONDS", 0.01)
        mgr = HeartbeatManager(mock_path)
        calls = 0

        def count_write():
            nonlocal calls
            calls += 1

        mgr._write_heartbeat = count_write
        task = asyncio.create_task(mgr.run_forever())
        await asyncio.sleep(0.05)
        assert calls >= 2

        # Trigger stop from a non-loop background thread while loop is active
        t = threading.Thread(target=mgr.stop)
        t.start()
        t.join(timeout=2.0)
        await task
        assert not mgr._running

        # Dispatch when current thread runs a different loop running in a background thread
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
            mgr._loop = other_loop
            mgr._dispatch_to_loop(dispatched.set)
            assert dispatched.wait(timeout=2.0)
        finally:
            other_loop.call_soon_threadsafe(other_loop.stop)
            loop_thread.join(timeout=2.0)
            other_loop.close()

    def test_get_watchdog_lazy_load_and_missing_factory_error(self, mock_path, monkeypatch):
        saved_factory = HeartbeatManager._watchdog_factory
        saved_mod = sys.modules.get("monika.infrastructure.brokers.ea_bridge.watchdog")
        try:
            HeartbeatManager._watchdog_factory = None
            sys.modules.pop("monika.infrastructure.brokers.ea_bridge.watchdog", None)
            mgr = HeartbeatManager(mock_path)
            wd = mgr.get_watchdog(check_interval_seconds=5.0)
            assert wd.check_interval == 5.0

            HeartbeatManager._watchdog_factory = None
            monkeypatch.setitem(sys.modules, "monika.infrastructure.brokers.ea_bridge.watchdog", None)
            with pytest.raises(RuntimeError, match="Watchdog factory not registered"):
                mgr.get_watchdog()
        finally:
            if saved_mod is not None:
                sys.modules["monika.infrastructure.brokers.ea_bridge.watchdog"] = saved_mod
            HeartbeatManager._watchdog_factory = saved_factory
