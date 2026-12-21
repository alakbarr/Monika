"""Unit and real-subprocess chaos tests for isolated MT5ProcessWorker, MT5Client routing, and primitives."""

from __future__ import annotations

import asyncio
import ctypes
import functools
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import psutil
import pytest

from monika.core.exceptions import BrokerConnectionError
from monika.infrastructure.brokers.mt5 import _process_worker as pw_mod
from monika.infrastructure.brokers.mt5 import _worker_entry as we_mod
from monika.infrastructure.brokers.mt5 import primitives as prim_mod
from monika.infrastructure.brokers.mt5.client import (
    MT5Client,
    MT5PreemptedError,
    MT5ProfileMismatchError,
    MT5QueueExpiredError,
    PRIORITY_BACKGROUND,
    PRIORITY_CRITICAL,
    PRIORITY_STANDARD,
)


def _write_chaos_worker_script(tmp_path: Path) -> Path:
    script = tmp_path / "chaos_mt5_worker.py"
    src_root = str(Path(we_mod.__file__).resolve().parents[4])
    script.write_text(
        f"""from __future__ import annotations
import ctypes, logging, os, sys, time
from pathlib import Path

SRC_ROOT = {src_root!r}
if SRC_ROOT not in sys.path:
    sys.path.insert(0, SRC_ROOT)

from monika.infrastructure.brokers.mt5._ipc_protocol import read_frame, write_frame
from monika.infrastructure.brokers.mt5._worker_entry import _CaptureLogHandler, run_worker_loop

STATE = {{"connected": False, "account": 0, "trade_mode": None, "order_count": 0}}

def op_ping() -> str:
    return "pong"

def op_connect(path: str, account: int, password: str, server: str, expected_mode: str | None = None) -> bool:
    if expected_mode == "MISMATCH":
        raise RuntimeError("MT5 Login Pinning Violation")
    if not password:
        return False
    STATE["connected"] = True
    STATE["account"] = account
    STATE["trade_mode"] = 0
    logging.getLogger("TradingAgent.MT5").info(f"MT5 connected: {{server}} | Account {{account}}")
    return True

def op_disconnect() -> None:
    STATE["connected"] = False
    STATE["trade_mode"] = None

def op_is_connected(expected_account: int = 0, expected_trade_mode: str = "") -> bool:
    if not STATE["connected"]:
        return False
    if expected_account > 0 and STATE["account"] != expected_account:
        return False
    return True

def op_gil_stall(ms: int) -> Any:
    if sys.platform == "win32":
        ctypes.PyDLL("kernel32").Sleep(int(ms))
    else:
        time.sleep(ms / 1000.0)
    return []

def op_echo_account(symbol: str = "XAUUSD") -> list[dict]:
    if not STATE["connected"]:
        raise ConnectionError("Not connected in child")
    return [{{"ticket": 101, "symbol": symbol, "account": STATE["account"], "pid": os.getpid()}}]

def op_place_order(symbol: str, *args: object, **kwargs: object) -> dict:
    if not STATE["connected"]:
        raise ConnectionError("Not connected")
    STATE["order_count"] += 1
    if symbol == "STALL_ORDER":
        op_gil_stall(4000)
    return {{"success": True, "ticket": 900 + STATE["order_count"], "order_count": STATE["order_count"]}}

def op_get_terminal_info() -> object:
    return type("Term", (), {{"_asdict": lambda self: {{"connected": True, "trade_allowed": True, "data_path": "C:/MT5"}}}})()

def op_probe_ticks() -> list[tuple[str, float]]:
    return [("EURUSD", time.time() + 7200.0)]

def op_crash() -> None:
    os._exit(137)

def main() -> None:
    in_fd = os.dup(0)
    out_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    in_s = os.fdopen(in_fd, "rb", buffering=0)
    out_s = os.fdopen(out_fd, "wb", buffering=0)
    cap = _CaptureLogHandler()
    cap.setFormatter(logging.Formatter("%(message)s"))
    rl = logging.getLogger()
    rl.handlers.clear()
    rl.addHandler(cap)
    rl.setLevel(logging.INFO)
    ops = {{
        "__ping__": op_ping,
        "_connect": op_connect,
        "_disconnect": op_disconnect,
        "_is_connected": op_is_connected,
        "_copy_rates_from_pos": lambda sym, tf, start, count: op_gil_stall(count) if sym == "STALL" else op_echo_account(sym),
        "_get_open_positions": lambda symbol=None, offset=0: op_echo_account(symbol or "ALL"),
        "_place_order": op_place_order,
        "_get_terminal_info": op_get_terminal_info,
        "_probe_broker_ticks": op_probe_ticks,
        "_get_account_info": op_crash,
    }}
    run_worker_loop(in_s, out_s, ops, log_capture=cap, trade_mode_reader=lambda: STATE["trade_mode"])

if __name__ == "__main__":
    main()
""",
        encoding="utf-8",
    )
    return script


def test_job_object_helpers_and_exceptions(monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(pw_mod._build_remote_exception("MT5ProfileMismatchError", "x"), MT5ProfileMismatchError)
    assert isinstance(pw_mod._build_remote_exception("BrokerConnectionError", "x"), BrokerConnectionError)
    assert isinstance(pw_mod._build_remote_exception("ValueError", "x"), ValueError)
    assert isinstance(pw_mod._build_remote_exception("ConnectionError", "x"), ConnectionError)
    assert isinstance(pw_mod._build_remote_exception("TimeoutError", "x"), TimeoutError)
    assert isinstance(pw_mod._build_remote_exception("KeyError", "x"), RuntimeError)

    pw_mod._replay_worker_logs([("TradingAgent.MT5.Replay", logging.DEBUG, "msg"), "bad-entry"])

    # Non-win32 paths
    monkeypatch.setattr(pw_mod.sys, "platform", "linux")
    assert pw_mod._create_kill_on_close_job() is None
    assert pw_mod._assign_pid_to_job(123, 456) is False
    pw_mod._close_job_handle(None)

    # Win32 failure branches using mocked WinDLL
    monkeypatch.setattr(pw_mod.sys, "platform", "win32")
    closed_handles: list[Any] = []
    fake_k32_fail_create = SimpleNamespace(
        CreateJobObjectW=lambda *_a: 0,
        SetInformationJobObject=lambda *_a: 1,
        CloseHandle=lambda h: closed_handles.append(h),
    )
    monkeypatch.setattr(pw_mod.ctypes, "WinDLL", lambda *_a, **_kw: fake_k32_fail_create, raising=False)
    assert pw_mod._create_kill_on_close_job() is None

    fake_k32_fail_set = SimpleNamespace(
        CreateJobObjectW=lambda *_a: 77,
        SetInformationJobObject=lambda *_a: 0,
        CloseHandle=lambda h: closed_handles.append(h),
    )
    monkeypatch.setattr(pw_mod.ctypes, "WinDLL", lambda *_a, **_kw: fake_k32_fail_set, raising=False)
    assert pw_mod._create_kill_on_close_job() is None and 77 in closed_handles

    fake_k32_ok = SimpleNamespace(
        CreateJobObjectW=lambda *_a: 88,
        SetInformationJobObject=lambda *_a: 1,
        OpenProcess=lambda *_a: 0,
        AssignProcessToJobObject=lambda *_a: 1,
        CloseHandle=lambda h: closed_handles.append(h),
    )
    monkeypatch.setattr(pw_mod.ctypes, "WinDLL", lambda *_a, **_kw: fake_k32_ok, raising=False)
    job = pw_mod._create_kill_on_close_job()
    assert job == 88
    assert pw_mod._assign_pid_to_job(job, 999) is False
    fake_k32_ok.OpenProcess = lambda *_a: 55
    assert pw_mod._assign_pid_to_job(job, 999) is True and 55 in closed_handles
    pw_mod._close_job_handle(job)
    assert 88 in closed_handles


@pytest.mark.asyncio
async def test_process_worker_real_subprocess_preemption_and_orders(tmp_path: Path) -> None:
    """Verify real GIL stall isolation, critical preemption, non-retry order mutations, and queue expiry."""
    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: unhandled.append(ctx))

    worker_script = _write_chaos_worker_script(tmp_path)
    worker = pw_mod.MT5ProcessWorker(
        critical_preempt_grace=0.2, max_consecutive_timeouts=3, worker_script=worker_script
    )
    try:
        assert (
            await worker.call(
                "_connect", "C:/MT5/terminal64.exe", 12345, "secret_pw_xyz", "FBS-Demo", None, timeout=5.0
            )
            is True
        )
        assert worker.last_trade_mode == 0

        # 1. GIL stall (3000ms) with 0.25s timeout does NOT block asyncio loop + next call auto-relogs in
        max_lag_ms = 0.0
        stop_probe = False

        async def _probe() -> None:
            nonlocal max_lag_ms
            prev = asyncio.get_running_loop().time()
            while not stop_probe:
                await asyncio.sleep(0.02)
                now = asyncio.get_running_loop().time()
                max_lag_ms = max(max_lag_ms, (now - prev) * 1000.0)
                prev = now

        pt = asyncio.create_task(_probe())
        await asyncio.sleep(0.05)
        with pytest.raises(TimeoutError, match="timed out"):
            await worker.call("_copy_rates_from_pos", "STALL", 15, 0, 3000, priority=PRIORITY_BACKGROUND, timeout=0.25)

        rec = await worker.call("_get_open_positions", "EURUSD", priority=PRIORITY_STANDARD, timeout=5.0)
        stop_probe = True
        await pt
        assert rec[0]["account"] == 12345 and worker.auto_relogin_count == 1
        assert max_lag_ms < 120.0

        # 2. PRIORITY_CRITICAL preempts hung background OHLCV and completes swiftly
        bg_task = asyncio.create_task(
            worker.call("_copy_rates_from_pos", "STALL", 15, 0, 5000, priority=PRIORITY_BACKGROUND, timeout=15.0)
        )
        await asyncio.sleep(0.08)
        crit_res = await worker.call("_place_order", "EURUSD", priority=PRIORITY_CRITICAL, timeout=5.0)
        assert crit_res["success"] is True and crit_res["order_count"] == 1
        with pytest.raises(TimeoutError, match="preempted by PRIORITY_CRITICAL"):
            await bg_task

        # 3. Order mutation timeout does NOT auto-retry + immediate reconciliation succeeds
        with pytest.raises(TimeoutError):
            await worker.call("_place_order", "STALL_ORDER", priority=PRIORITY_CRITICAL, timeout=0.25)
        pos_after = await worker.call("_get_open_positions", "EURUSD", priority=PRIORITY_STANDARD, timeout=5.0)
        assert pos_after[0]["account"] == 12345

        # 4. Expired queued order is rejected BEFORE touching worker
        blocker = asyncio.create_task(
            worker.call("_copy_rates_from_pos", "STALL", 15, 0, 450, priority=PRIORITY_STANDARD, timeout=5.0)
        )
        await asyncio.sleep(0.05)
        expired_order = asyncio.create_task(
            worker.call("_place_order", "GBPUSD", priority=PRIORITY_STANDARD, timeout=0.10)
        )
        await blocker
        with pytest.raises(TimeoutError, match="expired in queue"):
            await expired_order
        next_ord = await worker.call("_place_order", "GBPUSD", priority=PRIORITY_CRITICAL, timeout=5.0)
        assert next_ord["order_count"] == 1  # fresh process order_count == 1 -> expired order never dispatched
        assert unhandled == []
    finally:
        await worker.close()
        loop.set_exception_handler(prev_handler)


@pytest.mark.asyncio
async def test_process_worker_real_subprocess_crash_cancel_and_cmdline(tmp_path: Path) -> None:
    """Verify child crash recovery, outer cancellation, zero-secret cmdline, and reset_pipeline."""
    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: unhandled.append(ctx))

    worker_script = _write_chaos_worker_script(tmp_path)
    worker = pw_mod.MT5ProcessWorker(
        critical_preempt_grace=0.2, max_consecutive_timeouts=3, worker_script=worker_script
    )
    try:
        assert (
            await worker.call(
                "_connect", "C:/MT5/terminal64.exe", 12345, "secret_pw_xyz", "FBS-Demo", None, timeout=5.0
            )
            is True
        )

        # Password must NEVER appear on child CommandLine (Win32)
        if worker._proc is not None:
            cmd_out = " ".join(psutil.Process(worker._proc.pid).cmdline())
            assert "secret_pw_xyz" not in cmd_out

        # Child crash (os._exit(137)) raises ConnectionError immediately and next call auto-relogs in
        with pytest.raises(ConnectionError, match="IPC died"):
            await worker.call("_get_account_info", timeout=5.0)
        assert await worker.call("_is_connected", timeout=5.0) is True

        # Outer cancellation cancels hung idempotent read cleanly
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.2):
                await worker.call(
                    "_copy_rates_from_pos", "STALL", 15, 0, 4000, priority=PRIORITY_BACKGROUND, timeout=10.0
                )

        # reset_pipeline() + close()
        await worker.reset_pipeline()
        assert await worker.call("__ping__", timeout=5.0) == "pong"
        await worker.close()
        await asyncio.sleep(0.05)
        assert unhandled == []
    finally:
        await worker.close()
        loop.set_exception_handler(prev_handler)


@pytest.mark.asyncio
async def test_process_worker_real_subprocess_circuit_breaker_bypass(tmp_path: Path) -> None:
    """Verify 3 consecutive timeouts trip circuit breaker for background calls while PRIORITY_CRITICAL bypasses."""
    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: unhandled.append(ctx))

    worker_script = _write_chaos_worker_script(tmp_path)
    worker = pw_mod.MT5ProcessWorker(
        critical_preempt_grace=0.2, max_consecutive_timeouts=3, worker_script=worker_script
    )
    try:
        assert (
            await worker.call(
                "_connect", "C:/MT5/terminal64.exe", 12345, "secret_pw_xyz", "FBS-Demo", None, timeout=5.0
            )
            is True
        )
        for _ in range(3):
            with pytest.raises(TimeoutError):
                await worker.call(
                    "_copy_rates_from_pos", "STALL", 15, 0, 3000, priority=PRIORITY_BACKGROUND, timeout=0.15
                )
        assert worker.circuit_open is True and worker.consecutive_timeouts == 3
        with pytest.raises(BrokerConnectionError, match="circuit open"):
            await worker.call("_copy_rates_from_pos", "EURUSD", 15, 0, 10, priority=PRIORITY_BACKGROUND, timeout=5.0)
        ok_crit = await worker.call("_place_order", "XAUUSD", priority=PRIORITY_CRITICAL, timeout=5.0)
        assert ok_crit["success"] is True and worker.circuit_open is False
        assert unhandled == []
    finally:
        await worker.close()
        loop.set_exception_handler(prev_handler)


@pytest.mark.asyncio
async def test_process_worker_unit_edge_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Cover remaining edge branches in _process_worker.py cleanly."""
    worker_script = _write_chaos_worker_script(tmp_path)
    w = pw_mod.MT5ProcessWorker(critical_preempt_grace=0.05, max_consecutive_timeouts=2, worker_script=worker_script)
    try:
        # _ensure_io_executor recreates after shutdown + _build_child_env adds PYTHONPATH when missing/present
        w._io_executor.shutdown(wait=True)
        ex2 = w._ensure_io_executor()
        assert not getattr(ex2, "_shutdown", False)
        monkeypatch.delenv("PYTHONPATH", raising=False)
        env1 = w._build_child_env()
        assert env1["PYTHONPATH"]
        monkeypatch.setenv("PYTHONPATH", env1["PYTHONPATH"])
        env2 = w._build_child_env()
        assert env2["PYTHONPATH"] == env1["PYTHONPATH"]

        # Un-allowlisted op rejected
        with pytest.raises(ValueError, match="not allowlisted"):
            await w.call("evil_op")

        # QueueFull raises BrokerConnectionError (both PRIORITY_CRITICAL and PRIORITY_STANDARD)
        full_q: asyncio.PriorityQueue[Any] = asyncio.PriorityQueue(maxsize=1)
        full_q.put_nowait((0, 0, "__ping__", (), {}, 1e18, True, asyncio.get_running_loop().create_future()))
        monkeypatch.setattr(w, "_ensure_loop_worker", lambda: full_q)
        with pytest.raises(BrokerConnectionError, match="queue full"):
            await w.call("__ping__", priority=PRIORITY_CRITICAL)
        assert w._pending_critical_count == 0
        with pytest.raises(BrokerConnectionError, match="queue full"):
            await w.call("__ping__", priority=PRIORITY_STANDARD)
        monkeypatch.undo()

        # _roundtrip_sync req_id mismatch
        fake_proc: Any = SimpleNamespace(stdin=MagicMock(), stdout=MagicMock())
        monkeypatch.setattr(pw_mod, "write_frame", lambda *_a, **_kw: None)
        monkeypatch.setattr(pw_mod, "read_frame", lambda *_a, **_kw: ({"id": 999, "ok": True}, []))
        with pytest.raises(ConnectionError, match="req_id mismatch"):
            w._roundtrip_sync(fake_proc, 1, "__ping__", (), {})
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_process_worker_unit_edge_branches_clean(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Cover remaining synthetic worker loop, relogin fail/timeout, stderr drain, and close branches without suppressions."""
    w = pw_mod.MT5ProcessWorker(critical_preempt_grace=0.1, max_consecutive_timeouts=2, auto_relogin_timeout=0.1)
    try:
        # _consume_future_exception with cancelled & error futures
        loop = asyncio.get_running_loop()
        f_c = loop.create_future()
        f_c.cancel()
        pw_mod._consume_future_exception(f_c)
        f_e = loop.create_future()
        f_e.set_exception(RuntimeError("x"))
        pw_mod._consume_future_exception(f_e)

        # _close_pipes_and_wait_sync timeout + close errors
        bad_pipe = SimpleNamespace(close=MagicMock(side_effect=OSError("pipe close")))
        slow_proc: Any = SimpleNamespace(
            wait=MagicMock(side_effect=subprocess.TimeoutExpired("cmd", 1.0)),
            stdin=bad_pipe,
            stdout=bad_pipe,
            stderr=None,
        )
        w._close_pipes_and_wait_sync(slow_proc)

        # _terminate_and_reap with None, kill raising OSError, active done fut
        await w._terminate_and_reap(None)
        kill_fail_proc: Any = SimpleNamespace(
            poll=lambda: None,
            kill=MagicMock(side_effect=OSError("no perm")),
            wait=MagicMock(return_value=0),
            stdin=None,
            stdout=None,
            stderr=None,
        )
        done_io = loop.create_future()
        done_io.set_result(({}, []))
        await w._terminate_and_reap(kill_fail_proc, done_io)

        # _spawn_sync stderr drain: OSError branch + real non-empty and blank lines
        err_stream = SimpleNamespace(readline=MagicMock(side_effect=OSError("bad read")), close=lambda: None)
        fake_popen_proc: Any = SimpleNamespace(
            pid=4242, stderr=err_stream, poll=lambda: 0, wait=lambda timeout=None: 0, stdin=None, stdout=None
        )
        monkeypatch.setattr(pw_mod.subprocess, "Popen", lambda *_a, **_kw: fake_popen_proc)
        spawned = w._spawn_sync()
        assert spawned.pid == 4242

        import io as _io

        fake_popen_lines: Any = SimpleNamespace(
            pid=4245,
            stderr=_io.BytesIO(b"worker stderr msg\n\n"),
            poll=lambda: 0,
            wait=lambda timeout=None: 0,
            stdin=None,
            stdout=None,
        )
        monkeypatch.setattr(pw_mod.subprocess, "Popen", lambda *_a, **_kw: fake_popen_lines)
        w._spawn_sync()
        await asyncio.sleep(0.05)

        # _ensure_live_and_connected: stale dead proc cleanup + auto_relogin failure + auto_relogin timeout
        w._proc = fake_popen_proc
        fake_popen_proc.poll = lambda: 1
        w._connect_params = ("p", 1, "pw", "srv", None)
        w._proc_connected = False
        monkeypatch.setattr(
            w,
            "_spawn_sync",
            lambda: SimpleNamespace(
                pid=4343,
                poll=lambda: None,
                kill=lambda: None,
                wait=lambda timeout=None: 0,
                stdin=None,
                stdout=None,
                stderr=None,
            ),
        )
        monkeypatch.setattr(
            w, "_roundtrip_sync", lambda *_a, **_kw: ({"ok": False, "err_msg": "bad login", "logs": []}, [])
        )
        with pytest.raises(ConnectionError, match="auto-relogin failed"):
            await w._ensure_live_and_connected("_is_connected", time.monotonic() + 5.0)

        def _slow_rt(*_a: Any, **_kw: Any) -> Any:
            threading.Event().wait(0.35)
            return ({"ok": True}, [])

        monkeypatch.setattr(w, "_roundtrip_sync", _slow_rt)
        w._proc_connected = False
        with pytest.raises(TimeoutError, match="auto-relogin timed out"):
            await w._ensure_live_and_connected("_is_connected", time.monotonic() + 0.1)

        # Also hit TimeoutError through _worker_loop via w.call() and via pre-done fut
        with pytest.raises(TimeoutError, match="auto-relogin timed out"):
            await w.call("_is_connected", timeout=0.1)

        # _await_io_or_interrupt: already-cancelled fut, already-done io_fut, rem <= 0, critical grace completion
        f_canc = loop.create_future()
        f_canc.cancel()
        io_pend = loop.create_future()
        assert (
            await w._await_io_or_interrupt(io_pend, f_canc, PRIORITY_BACKGROUND, time.monotonic() + 5.0, True)
            == "cancelled"
        )
        assert (
            await w._await_io_or_interrupt(
                done_io, loop.create_future(), PRIORITY_BACKGROUND, time.monotonic() + 5.0, True
            )
            == "done"
        )
        assert (
            await w._await_io_or_interrupt(
                io_pend, loop.create_future(), PRIORITY_BACKGROUND, time.monotonic() - 1.0, True
            )
            == "timeout"
        )

        # Critical grace completion when io_fut finishes within grace
        w._critical_waiting_event = asyncio.Event()
        w._critical_waiting_event.set()
        io_grace = loop.create_future()
        loop.call_later(0.02, lambda: io_grace.set_result(({"ok": True}, [])))
        assert (
            await w._await_io_or_interrupt(
                io_grace, loop.create_future(), PRIORITY_BACKGROUND, time.monotonic() + 5.0, True
            )
            == "done"
        )
        w._critical_waiting_event.clear()

        # Worker loop branches: _connect ok=False, _disconnect, remote error, generic Exception, CancelledError mid-queue
        w._proc_connected = True
        w._connect_params = None
        w._proc = SimpleNamespace(
            pid=4444,
            poll=lambda: None,
            kill=lambda: None,
            wait=lambda timeout=None: 0,
            stdin=None,
            stdout=None,
            stderr=None,
        )
        monkeypatch.setattr(w, "_ensure_live_and_connected", AsyncMock(return_value=w._proc))
        monkeypatch.setattr(
            w,
            "_roundtrip_sync",
            lambda _p, _id, op, *_a, **_kw: (
                ({"ok": True, "result": False, "logs": []}, [])
                if op == "_connect"
                else ({"ok": True, "result": None, "logs": []}, [])
                if op == "_disconnect"
                else ({"ok": False, "err_type": "ValueError", "err_msg": "bad arg", "logs": []}, [])
            ),
        )
        assert await w.call("_connect", "p", 1, "", "s") is False
        assert await w.call("_disconnect") is None
        with pytest.raises(ValueError, match="bad arg"):
            await w.call("_get_open_positions")

        # Generic unexpected exception in worker loop
        monkeypatch.setattr(w, "_ensure_live_and_connected", AsyncMock(side_effect=RuntimeError("unexpected loop err")))
        with pytest.raises(RuntimeError, match="unexpected loop err"):
            await w.call("__ping__")

        # close() while queued item is waiting + __shutdown__ failure + active_io_fut pending
        q = w._ensure_loop_worker()
        f_wait = loop.create_future()
        q.put_nowait((PRIORITY_STANDARD, 999, "__ping__", (), {}, time.monotonic() + 10.0, True, f_wait))
        # Cancel worker task while item is blocked -> hits CancelledError inside _worker_loop
        if w._worker_task:
            w._worker_task.cancel()
            await asyncio.sleep(0)
        w._proc = SimpleNamespace(
            pid=5555,
            poll=lambda: None,
            kill=lambda: None,
            wait=lambda timeout=None: 0,
            stdin=None,
            stdout=None,
            stderr=None,
        )
        w._active_io_fut = None
        monkeypatch.setattr(w, "_roundtrip_sync", MagicMock(side_effect=RuntimeError("shut fail")))
        await w.close()
        with pytest.raises(ConnectionError, match="MT5 disconnected"):
            f_wait.result()

        # _worker_loop exits immediately when _queue is None
        w._queue = None
        await w._worker_loop()

        # Worker loop queued branches: 2 queued PRIORITY_CRITICAL, pre-cancelled fut, expired+done fut, pre-done futs on all exception/ok paths
        q2 = w._ensure_loop_worker()
        w._proc = SimpleNamespace(
            pid=5656,
            poll=lambda: None,
            kill=lambda: None,
            wait=lambda timeout=None: 0,
            stdin=None,
            stdout=None,
            stderr=None,
        )
        w._proc_connected = True
        w._connect_params = None
        monkeypatch.setattr(w, "_ensure_live_and_connected", AsyncMock(return_value=w._proc))
        monkeypatch.setattr(w, "_roundtrip_sync", lambda *_a, **_kw: ({"ok": True, "result": "ok", "logs": []}, []))

        f_crit1 = loop.create_future()
        f_crit2 = loop.create_future()
        w._pending_critical_count = 2
        q2.put_nowait((PRIORITY_CRITICAL, 1, "__ping__", (), {}, time.monotonic() + 5.0, True, f_crit1))
        q2.put_nowait((PRIORITY_CRITICAL, 2, "__ping__", (), {}, time.monotonic() + 5.0, True, f_crit2))

        f_canc_q = loop.create_future()
        f_canc_q.cancel()
        q2.put_nowait((PRIORITY_STANDARD, 3, "__ping__", (), {}, time.monotonic() + 5.0, True, f_canc_q))

        f_exp_done = loop.create_future()
        f_exp_done.set_result("already")
        q2.put_nowait((PRIORITY_STANDARD, 4, "__ping__", (), {}, time.monotonic() - 1.0, True, f_exp_done))

        f_ok_done = loop.create_future()
        f_ok_done.set_result("done")
        q2.put_nowait((PRIORITY_STANDARD, 5, "__ping__", (), {}, time.monotonic() + 5.0, True, f_ok_done))
        await q2.join()
        assert await f_crit1 == "ok" and await f_crit2 == "ok"

        f_err_done = loop.create_future()
        f_err_done.set_result("done")
        monkeypatch.setattr(
            w,
            "_roundtrip_sync",
            lambda *_a, **_kw: ({"ok": False, "err_type": "ValueError", "err_msg": "x", "logs": []}, []),
        )
        q2.put_nowait((PRIORITY_STANDARD, 6, "__ping__", (), {}, time.monotonic() + 5.0, True, f_err_done))
        await q2.join()

        f_to_done = loop.create_future()
        f_to_done.set_result("done")
        monkeypatch.setattr(w, "_ensure_live_and_connected", AsyncMock(side_effect=TimeoutError("relogin to")))
        q2.put_nowait((PRIORITY_STANDARD, 7, "__ping__", (), {}, time.monotonic() + 5.0, True, f_to_done))
        await q2.join()

        f_io_done = loop.create_future()
        f_io_done.set_result("done")
        monkeypatch.setattr(w, "_ensure_live_and_connected", AsyncMock(side_effect=BrokenPipeError("broken")))
        q2.put_nowait((PRIORITY_STANDARD, 8, "__ping__", (), {}, time.monotonic() + 5.0, True, f_io_done))
        await q2.join()

        f_gen_done = loop.create_future()
        f_gen_done.set_result("done")
        monkeypatch.setattr(w, "_ensure_live_and_connected", AsyncMock(side_effect=RuntimeError("boom")))
        q2.put_nowait((PRIORITY_STANDARD, 9, "__ping__", (), {}, time.monotonic() + 5.0, True, f_gen_done))
        await q2.join()

        # CancelledError inside _worker_loop try-block (both unawaited and pre-done fut)
        f_canc_body = loop.create_future()
        f_canc_body_done = loop.create_future()
        f_canc_body_done.set_result("done")
        monkeypatch.setattr(w, "_ensure_live_and_connected", AsyncMock(side_effect=asyncio.CancelledError()))
        q2.put_nowait((PRIORITY_STANDARD, 10, "__ping__", (), {}, time.monotonic() + 5.0, True, f_canc_body))
        await asyncio.sleep(0.02)
        with pytest.raises(ConnectionError, match="MT5 disconnected"):
            f_canc_body.result()
        w._ensure_loop_worker()
        assert w._queue is not None
        w._queue.put_nowait((PRIORITY_STANDARD, 11, "__ping__", (), {}, time.monotonic() + 5.0, True, f_canc_body_done))
        await asyncio.sleep(0.02)

        # close() catching CancelledError from an unstarted worker_task, draining an already-done queued future, and Exception from __shutdown__ wait
        f_q_done = loop.create_future()
        f_q_done.set_result("done")
        w._queue.put_nowait((PRIORITY_STANDARD, 12, "__ping__", (), {}, time.monotonic() + 5.0, True, f_q_done))
        w._worker_task = loop.create_task(asyncio.sleep(10))
        w._proc = SimpleNamespace(
            pid=6767,
            poll=lambda: None,
            kill=lambda: None,
            wait=lambda timeout=None: 0,
            stdin=None,
            stdout=None,
            stderr=None,
        )
        w._active_io_fut = None
        monkeypatch.setattr(w, "_roundtrip_sync", lambda *_a, **_kw: ({"ok": True}, []))
        with monkeypatch.context() as mp_wait:
            mp_wait.setattr(pw_mod.asyncio, "wait", AsyncMock(side_effect=RuntimeError("shutdown wait boom")))
            await w.close()

        w._active_io_fut = loop.create_future()
        w._active_io_fut.set_result(None)
        await w.close()
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_mt5_client_process_isolation_wiring_and_primitives(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify MT5Client delegates allowlisted ops to MT5ProcessWorker, preserves trade_mode, and checks slow-retry guard."""
    MT5Client.reset()
    worker_script = _write_chaos_worker_script(tmp_path)
    orig_pw_cls = pw_mod.MT5ProcessWorker

    class _TestWorker(orig_pw_cls):
        def __init__(self, **kwargs: Any) -> None:
            kwargs["worker_script"] = worker_script
            super().__init__(**kwargs)

    from monika.infrastructure.brokers.mt5 import connection as conn_mod

    monkeypatch.setattr(conn_mod, "MT5ProcessWorker", _TestWorker)
    try:
        # Env var overrides
        monkeypatch.setenv("MONIKA_MT5_PROCESS_ISOLATION", "0")
        c_off = MT5Client(settings={})
        assert c_off._uses_process_isolation() is False
        monkeypatch.setenv("MONIKA_MT5_PROCESS_ISOLATION", "1")
        c_on = MT5Client(settings={"trading": {"mt5": {"_force_process_isolation": True}}})
        assert c_on._uses_process_isolation() is True
        monkeypatch.delenv("MONIKA_MT5_PROCESS_ISOLATION", raising=False)

        c = MT5Client(
            settings={
                "execution": {"mt5_account": 555, "mt5_password": "pw", "mt5_server": "Demo"},
                "trading": {"mt5": {"broker_utc_offset_hours": 2, "_force_process_isolation": True}},
            }
        )
        assert await c.connect() is True
        assert c.trade_mode == 0 and c.is_demo_account is True
        term = await c.get_terminal_info()
        assert term is not None and term.connected is True and c._cached_terminal_info is term
        off = await c.get_broker_utc_offset_seconds()
        assert off == 7200

        # Trigger 3 timeouts on isolated worker -> trips circuit_open and sets _connected = False
        for _ in range(3):
            with pytest.raises(TimeoutError):
                await c._run(functools.partial(prim_mod._copy_rates_from_pos, "STALL", 15, 0, 2000), timeout=0.12)
        assert c._connected is False and c._process_worker is not None and c._process_worker.circuit_open is True
        await c.disconnect()

        # disconnect() swallows error when pw.close() raises
        c._connected = True
        c._process_worker = SimpleNamespace(close=AsyncMock(side_effect=RuntimeError("close error")))
        await c.disconnect()
        assert c._process_worker is None
    finally:
        MT5Client.reset()

    # Primitives new helpers + slow-response retry guard (> 5.0s skips 2nd copy_rates_from_pos)
    copy_calls = {"n": 0}
    mono_vals = iter([10.0, 18.0, 20.0, 20.1])  # 1st call takes 8s (>5s -> no retry), 2nd takes 0.1s (<5s -> retries)

    def _fake_copy(_sym: str, _tf: int, _s: int, _c: int) -> Any:
        copy_calls["n"] += 1
        return [] if copy_calls["n"] <= 2 else [{"time": 1700000000, "close": 1.1}]

    fake_mt5 = SimpleNamespace(
        TIMEFRAME_M15=15,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        TIMEFRAME_D1=16408,
        terminal_info=lambda: SimpleNamespace(connected=True),
        symbol_info=lambda s: SimpleNamespace(visible=True, ask=1.2, bid=1.1, last=1.15),
        symbol_select=lambda *_a: True,
        symbol_info_tick=MagicMock(
            side_effect=[
                SimpleNamespace(time=1700000000),
                None,
                RuntimeError("tick err"),
                SimpleNamespace(ask=0.0, bid=0.0, last=0.0),
                SimpleNamespace(bid=1.1, ask=1.2, last=1.15),
            ]
        ),
        copy_rates_from_pos=_fake_copy,
        order_calc_margin=lambda *_a: 42.0,
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5)
    import time as _std_time

    orig_mono = _std_time.monotonic
    with monkeypatch.context() as mp:
        mp.setattr(_std_time, "monotonic", lambda: next(mono_vals, orig_mono()))
        mp.setattr(_std_time, "sleep", lambda _s: None)

        assert prim_mod._copy_rates_from_pos("EURUSD", 15, 0, 10) == []
        assert copy_calls["n"] == 1  # skipped slow retry!
        assert len(prim_mod._copy_rates_from_pos("EURUSD", 15, 0, 10)) == 1
        assert copy_calls["n"] == 3  # fast empty response retried once!

    assert prim_mod._get_terminal_info().connected is True
    fake_mt5.symbol_info_tick = MagicMock(side_effect=[SimpleNamespace(time=1700000100), None, None, None, None, None])
    assert prim_mod._probe_broker_ticks() == [("BTCUSD", 1700000100.0)]

    fake_mt5.symbol_info_tick = MagicMock(side_effect=[SimpleNamespace(bid=1.1), None, RuntimeError("t boom")])
    ticks = prim_mod._fetch_ticks_sync_worker(["A", "B", "C"])
    assert len(ticks) == 1

    fake_mt5.symbol_info_tick = MagicMock(return_value=SimpleNamespace(ask=1.2, bid=1.1, last=1.15))
    assert prim_mod._calc_margin_sync("EURUSD", "buy", 0.1, None, broker_sym="EURUSD") == (42.0, 1.2)
    fake_mt5.symbol_info_tick = MagicMock(return_value=None)
    fake_mt5.symbol_info = MagicMock(return_value=None)
    fake_mt5.copy_rates_from_pos = MagicMock(return_value=[{"close": 1.3}])
    assert prim_mod._calc_margin_sync("EURUSD", "sell", 0.1, None, broker_sym="EURUSD") == (42.0, 1.3)
    fake_mt5.copy_rates_from_pos = MagicMock(return_value=[])
    assert prim_mod._calc_margin_sync("EURUSD", "sell", 0.1, None, broker_sym="EURUSD") == (None, None)

    with monkeypatch.context() as mp2:
        mp2.setattr(_std_time, "sleep", lambda _s: None)
        fake_mt5.symbol_info_tick = lambda _s: None
        assert prim_mod._copy_rates_from_pos("EURUSD", 15, 0, 10) == []
    assert prim_mod._rates_lag_behind_tick([{"no_time": 1}], SimpleNamespace(time=1700000000), 900) is False
    assert prim_mod._rates_lag_behind_tick([{"time": 1000}], SimpleNamespace(time=5000), 900) is True


def test_windows_job_object_reaps_real_worker_on_parent_kill(tmp_path: Path) -> None:
    """Hard-kill a real parent process and prove Windows Job Object terminates child automatically."""
    if sys.platform != "win32":
        assert pw_mod._create_kill_on_close_job() is None
        return
    worker_script = _write_chaos_worker_script(tmp_path)
    src_root = str(Path(we_mod.__file__).resolve().parents[4])
    parent_code = (
        f"import asyncio, sys; from pathlib import Path; sys.path.insert(0, {src_root!r}); "
        "from monika.infrastructure.brokers.mt5._process_worker import MT5ProcessWorker\n"
        "async def m():\n"
        f"  w = MT5ProcessWorker(worker_script=Path({str(worker_script)!r}))\n"
        "  await w.call('__ping__')\n"
        "  print(f'CHILD_PID={w._proc.pid}', flush=True)\n"
        "  await asyncio.sleep(60)\n"
        "asyncio.run(m())\n"
    )
    env = os.environ.copy()
    env.pop("COVERAGE_PROCESS_START", None)
    parent = subprocess.Popen(
        [sys.executable, "-c", parent_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert parent.stdout is not None
    line = parent.stdout.readline().strip()
    assert line.startswith("CHILD_PID="), f"Unexpected parent output: {line!r}"
    child_pid = int(line.split("=", 1)[1])

    def _pid_alive(pid: int) -> bool:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = ctypes.wintypes.DWORD()
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return code.value == 259

    assert _pid_alive(child_pid) is True
    parent.kill()
    parent.wait(timeout=5.0)
    waiter = threading.Event()
    deadline = time.monotonic() + 2.0
    while _pid_alive(child_pid) and time.monotonic() < deadline:
        waiter.wait(0.05)
    assert _pid_alive(child_pid) is False


@pytest.mark.asyncio
async def test_process_worker_anti_deadlock_starvation_preempt_and_staged_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Anti-deadlock two-phase await + MT5QueueExpiredError (never hangs, never increments timeouts)
    worker_script = _write_chaos_worker_script(tmp_path)
    pw = pw_mod.MT5ProcessWorker(
        worker_script=worker_script,
        critical_preempt_grace=0.08,
        bg_aging_seconds=0.15,
        max_std_before_bg=2,
        max_consecutive_timeouts=2,
    )
    try:
        assert await pw.call("_connect", "", 1, "p", "S", priority=PRIORITY_CRITICAL, timeout=8.0) is True
        # Occupy single worker slot with 350ms sleep
        blocker = asyncio.create_task(
            pw.call("_copy_rates_from_pos", "STALL", 1, 0, 350, priority=PRIORITY_STANDARD, timeout=5.0)
        )
        await asyncio.sleep(0.05)

        with pytest.raises(MT5QueueExpiredError):
            await pw.call("_is_connected", priority=PRIORITY_STANDARD, timeout=0.05)
        assert pw.consecutive_timeouts == 0
        assert pw.circuit_open is False

        # Cancelled critical waiter before timeout releases critical count cleanly
        c_task = asyncio.create_task(pw.call("_place_order", "EURUSD", priority=PRIORITY_CRITICAL, timeout=5.0))
        await asyncio.sleep(0.02)
        c_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await c_task
        assert pw._pending_critical_count == 0
        await blocker
    finally:
        await pw.close()

    # 2. Anti-starvation staging: PRIORITY_BACKGROUND runs after max_std_before_bg under standard flood,
    #    while PRIORITY_CRITICAL still jumps immediately ahead of both
    pw2 = pw_mod.MT5ProcessWorker(
        worker_script=worker_script,
        bg_aging_seconds=10.0,
        max_std_before_bg=2,
        max_consecutive_timeouts=3,
    )
    exec_order: list[str] = []

    def _rec_rt(_proc: Any, rid: int, op: str, args: Any, kwargs: Any) -> tuple[dict[str, Any], list[bytes]]:
        tag = kwargs.get("tag") or op
        exec_order.append(str(tag))
        threading.Event().wait(0.03)
        return {"id": rid, "ok": True, "result": tag, "logs": []}, []

    try:
        monkeypatch.setattr(pw2, "_spawn_sync", lambda: MagicMock(poll=lambda: None, pid=1, stdin=None, stdout=None))
        monkeypatch.setattr(pw2, "_terminate_and_reap", AsyncMock())
        monkeypatch.setattr(pw2, "_roundtrip_sync", _rec_rt)
        pw2._proc_connected = True

        # Queue: hold item, then 4 std + 1 bg simultaneously
        hold = asyncio.create_task(pw2.call("__ping__", priority=PRIORITY_STANDARD, timeout=5.0, tag="H"))
        await asyncio.sleep(0.01)
        std1 = asyncio.create_task(pw2.call("__ping__", priority=PRIORITY_STANDARD, timeout=5.0, tag="S1"))
        std2 = asyncio.create_task(pw2.call("__ping__", priority=PRIORITY_STANDARD, timeout=5.0, tag="S2"))
        std3 = asyncio.create_task(pw2.call("__ping__", priority=PRIORITY_STANDARD, timeout=5.0, tag="S3"))
        bg1 = asyncio.create_task(pw2.call("__ping__", priority=PRIORITY_BACKGROUND, timeout=5.0, tag="BG"))
        crit1 = asyncio.create_task(
            pw2.call("_place_order", "EURUSD", priority=PRIORITY_CRITICAL, timeout=5.0, tag="CRIT")
        )

        await asyncio.gather(hold, std1, std2, std3, bg1, crit1)
        assert exec_order.index("CRIT") < exec_order.index("S1")
        assert exec_order.index("BG") < exec_order.index("S3")
    finally:
        await pw2.close()

    # 3. Phantom preemption, respawn-consumed-deadline keeping proc alive, honest MT5PreemptedError, & close() draining _staged
    pw3 = pw_mod.MT5ProcessWorker(critical_preempt_grace=0.05, max_consecutive_timeouts=3)
    healthy_proc = MagicMock(poll=lambda: None, pid=2, stdin=None, stdout=None)
    monkeypatch.setattr(pw3, "_terminate_and_reap", AsyncMock())
    monkeypatch.setattr(pw3, "_spawn_sync", lambda: healthy_proc)

    def _phantom_rt(_proc: Any, rid: int, op: str, _args: Any, _kwargs: Any) -> tuple[dict[str, Any], list[bytes]]:
        threading.Event().wait(0.14)
        return {"id": rid, "ok": True, "result": "ok", "logs": []}, []

    monkeypatch.setattr(pw3, "_roundtrip_sync", _phantom_rt)
    pw3._proc = healthy_proc
    pw3._proc_connected = True
    try:
        # Trigger crit event, then clear _pending_critical_count during 50ms grace -> must NOT phantom-preempt!
        task_std = asyncio.create_task(pw3.call("__ping__", priority=PRIORITY_STANDARD, timeout=2.0))
        await asyncio.sleep(0.02)
        pw3._pending_critical_count = 1
        assert pw3._critical_waiting_event is not None
        pw3._critical_waiting_event.set()
        await asyncio.sleep(0.01)
        pw3._pending_critical_count = 0
        pw3._critical_waiting_event.clear()
        assert await task_std == "ok"
        assert pw3._proc is healthy_proc

        # Respawn consumes deadline -> TimeoutError increments timeouts ONCE, keeps healthy_proc alive
        async def _slow_ensure(_op: str, _dl: float) -> Any:
            await asyncio.sleep(0.08)
            pw3._proc = healthy_proc
            return healthy_proc

        monkeypatch.setattr(pw3, "_ensure_live_and_connected", _slow_ensure)
        with pytest.raises(TimeoutError):
            await pw3.call("__ping__", priority=PRIORITY_STANDARD, timeout=0.03)
        assert pw3._proc is healthy_proc
        assert pw3.consecutive_timeouts == 1

        # Pre-completed fut right before deadline-after-respawn / expired / preempt / timeout skips set_exception
        q_pre = pw3._ensure_loop_worker()
        f_exp = asyncio.get_running_loop().create_future()
        f_exp.set_result("already_expired")
        q_pre.put_nowait((PRIORITY_STANDARD, 900, "__ping__", (), {}, time.monotonic() - 1.0, True, f_exp))
        f_exp_pend = asyncio.get_running_loop().create_future()
        q_pre.put_nowait((PRIORITY_STANDARD, 900, "__ping__", (), {}, time.monotonic() - 1.0, True, f_exp_pend))
        await q_pre.join()
        with pytest.raises(MT5QueueExpiredError):
            f_exp_pend.result()

        f_pre = asyncio.get_running_loop().create_future()

        async def _slow_ensure_pre_done(_op: str, _dl: float) -> Any:
            await asyncio.sleep(0.05)
            if not f_pre.done():
                f_pre.set_result("resolved_early")
            return healthy_proc

        monkeypatch.setattr(pw3, "_ensure_live_and_connected", _slow_ensure_pre_done)
        q_pre.put_nowait((PRIORITY_STANDARD, 901, "__ping__", (), {}, time.monotonic() + 0.02, True, f_pre))
        await q_pre.join()

        async def _healthy_ensure(_op: str, _dl: float) -> Any:
            return healthy_proc

        monkeypatch.setattr(pw3, "_ensure_live_and_connected", _healthy_ensure)
        monkeypatch.setattr(pw3, "_roundtrip_sync", _phantom_rt)

        for outcome_tag in ("preempted", "timeout"):
            f_done_out = asyncio.get_running_loop().create_future()

            async def _out_done(_io: Any, _f: Any, _p: Any, _d: Any, _i: Any, _tag: str = outcome_tag) -> str:
                if not f_done_out.done():
                    f_done_out.set_result("already")
                return _tag

            monkeypatch.setattr(pw3, "_await_io_or_interrupt", _out_done)
            q_pre.put_nowait((PRIORITY_STANDARD, 903, "__ping__", (), {}, time.monotonic() + 2.0, True, f_done_out))
            await q_pre.join()
        pw3._consecutive_timeouts = 1

        # Preemption sets MT5PreemptedError without changing _consecutive_timeouts
        monkeypatch.setattr(
            pw3,
            "_await_io_or_interrupt",
            AsyncMock(return_value="preempted"),
        )
        with pytest.raises(MT5PreemptedError):
            await pw3.call("__ping__", priority=PRIORITY_STANDARD, timeout=2.0)
        assert pw3.consecutive_timeouts == 1

        # close() drains queued & _staged futures (both pending and already-done) cleanly
        q = pw3._ensure_loop_worker()
        st_fut = asyncio.get_running_loop().create_future()
        st_done_fut = asyncio.get_running_loop().create_future()
        st_done_fut.set_result("already")
        pw3._staged.append(
            ((PRIORITY_STANDARD, 998, "__ping__", (), {}, time.monotonic() + 5.0, True, st_done_fut), 0.0)
        )
        pw3._staged.append(((PRIORITY_STANDARD, 999, "__ping__", (), {}, time.monotonic() + 5.0, True, st_fut), 0.0))
        q_fut = asyncio.get_running_loop().create_future()
        q.put_nowait((PRIORITY_STANDARD, 1000, "__ping__", (), {}, time.monotonic() + 5.0, True, q_fut))
    finally:
        await pw3.close()
    # Cover close() with queue already None + staged entry, and _release_critical_once double-release & decrement>0
    pw_rel = pw_mod.MT5ProcessWorker()
    f_c = asyncio.get_running_loop().create_future()
    pw_rel._pending_meta[id(f_c)] = pw_mod._QueuedMeta(enqueued_mono=0.0, dispatched_evt=asyncio.Event())
    pw_rel._pending_critical_count = 2
    pw_rel._release_critical_once(PRIORITY_CRITICAL, id(f_c))
    pw_rel._release_critical_once(PRIORITY_CRITICAL, id(f_c))  # idempotent second call
    assert pw_rel._pending_critical_count == 1
    f_st_none = asyncio.get_running_loop().create_future()
    pw_rel._staged.append(((PRIORITY_STANDARD, 1, "__ping__", (), {}, time.monotonic() + 5.0, True, f_st_none), 0.0))
    await pw_rel.close()
    with pytest.raises(ConnectionError):
        f_st_none.result()
    with pytest.raises(ConnectionError):
        st_fut.result()
    with pytest.raises(ConnectionError):
        q_fut.result()


@pytest.mark.asyncio
async def test_connection_preempt_preserves_health_fallback_aging_and_primitive_symbol_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. MT5ConnectionComponent._run does not reset _last_connected_ok_mono on MT5PreemptedError
    client = MT5Client(settings={"trading": {"mt5": {"_force_process_isolation": True, "process_isolation": True}}})
    client._last_connected_ok_mono = 12345.0
    fake_pw = SimpleNamespace(
        call=AsyncMock(side_effect=MT5PreemptedError("preempted by crit")),
        consecutive_timeouts=0,
        generation=2,
        circuit_open=False,
    )
    monkeypatch.setattr(client, "_get_process_worker", lambda: fake_pw)
    monkeypatch.setattr(client, "_resolve_process_op", lambda _fn: "__ping__")
    with pytest.raises(MT5PreemptedError):
        await client._run(lambda: None)
    assert client._last_connected_ok_mono == 12345.0

    # 2. Fallback _priority_worker_loop anti-starvation staging
    fb_client = MT5Client(settings={"trading": {"mt5": {"process_isolation": False}}})
    seen: list[str] = []

    def _rec(name: str) -> str:
        seen.append(name)
        threading.Event().wait(0.02)
        return name

    f_hold = asyncio.create_task(fb_client._run(_rec, "H", priority=PRIORITY_STANDARD))
    await asyncio.sleep(0.005)
    tasks = [asyncio.create_task(fb_client._run(_rec, f"S{i}", priority=PRIORITY_STANDARD)) for i in range(6)] + [
        asyncio.create_task(fb_client._run(_rec, "BG", priority=PRIORITY_BACKGROUND))
    ]
    await asyncio.gather(f_hold, *tasks)
    assert "BG" in seen and seen.index("BG") < len(seen) - 1
    await fb_client.disconnect()

    # 2b. Cancelling fallback _priority_worker_loop while item is executing rejects staged remainder
    fb_canc = MT5Client(settings={"trading": {"mt5": {"process_isolation": False}}})
    started_evt = threading.Event()
    release_evt = threading.Event()

    def _blocking_inproc() -> str:
        started_evt.set()
        release_evt.wait(timeout=2.0)
        return "done"

    t_run = asyncio.create_task(fb_canc._run(_blocking_inproc, priority=PRIORITY_STANDARD))
    t_queued = asyncio.create_task(fb_canc._run(lambda: "queued", priority=PRIORITY_BACKGROUND))
    t_canc = asyncio.create_task(fb_canc._run(lambda: "cancelled", priority=PRIORITY_BACKGROUND))
    while not started_evt.is_set():
        await asyncio.sleep(0.01)
    t_canc.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_canc
    assert fb_canc._worker_task is not None
    fb_canc._worker_task.cancel()
    release_evt.set()
    with pytest.raises(ConnectionError):
        await t_run
    with pytest.raises(ConnectionError):
        await t_queued
    await fb_canc.disconnect()

    # Fallback MT5_LOGIN env resolution when MT5_ACCOUNT unset
    monkeypatch.delenv("MT5_ACCOUNT", raising=False)
    monkeypatch.setenv("MT5_LOGIN", "777888")
    c_login = MT5Client(settings={"trading": {"mt5": {"process_isolation": False}}})
    assert c_login.account == 777888
    await c_login.disconnect()

    # 3. _SELECTED_SYMBOLS cache & self-healing eviction in primitives
    prim_mod._SELECTED_SYMBOLS.clear()
    sym_calls = {"info": 0, "select": 0}
    tick_side_effect: list[Any] = [SimpleNamespace(bid=1.1, ask=1.2), None, None]

    class _FakeMT5:
        @staticmethod
        def symbol_info(sym: str) -> Any:
            if sym == "ERRSYM":
                raise RuntimeError("sym info err")
            sym_calls["info"] += 1
            return SimpleNamespace(visible=False)

        @staticmethod
        def symbol_select(_s: str, _v: bool) -> bool:
            sym_calls["select"] += 1
            return sym_calls["select"] == 1

        @staticmethod
        def symbol_info_tick(_s: str) -> Any:
            if _s == "ERRSYM":
                return None
            return tick_side_effect.pop(0)

    monkeypatch.setitem(sys.modules, "MetaTrader5", _FakeMT5)
    t1 = prim_mod._get_last_tick("EURUSD")
    t2 = prim_mod._get_last_tick("EURUSD")  # served from _SELECTED_SYMBOLS -> only 1 symbol_info call
    t3 = prim_mod._get_last_tick("EURUSD")  # re-select returns False -> evicted, not re-cached
    prim_mod._get_last_tick("ERRSYM")
    assert t1 is not None
    assert t2 is None  # None return evicts EURUSD from _SELECTED_SYMBOLS
    assert t3 is None
    assert sym_calls["info"] == 2
    assert sym_calls["select"] == 2
    assert "EURUSD" not in prim_mod._SELECTED_SYMBOLS
    prim_mod._SELECTED_SYMBOLS.clear()
