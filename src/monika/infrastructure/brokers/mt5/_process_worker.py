"""Process-isolated, priority-queued MT5 IPC worker supervisor."""

from __future__ import annotations

import asyncio
import collections
from concurrent.futures import ThreadPoolExecutor
import ctypes
import ctypes.wintypes as wt
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any, Optional

from monika.infrastructure.brokers.mt5._ipc_protocol import (
    decode_value,
    encode_value,
    read_frame,
    write_frame,
)
from monika.infrastructure.brokers.mt5._process_worker_queue import (
    QueuedMeta as _QueuedMeta,
    drain_pending_queues_on_close,
    drain_queue_into_staged,
    pick_next_staged,
    release_critical_once,
)
from monika.infrastructure.brokers.mt5.constants import (
    BrokerConnectionError,
    MT5PreemptedError,
    MT5ProfileMismatchError,
    MT5QueueExpiredError,
    PRIORITY_BACKGROUND,
    PRIORITY_CRITICAL,
    PRIORITY_STANDARD,
    logger,
)


NON_IDEMPOTENT_OPS: frozenset[str] = frozenset(
    {
        "_place_order",
        "_modify_position",
        "_modify_pending_order",
        "_close_position",
        "_cancel_order",
    }
)

ALLOWLISTED_WORKER_OPS: frozenset[str] = frozenset(
    {
        "__ping__",
        "_connect",
        "_disconnect",
        "_is_connected",
        "_get_account_info",
        "_get_symbol_info",
        "_get_all_tradable_symbols",
        "_get_last_tick",
        "_get_terminal_info",
        "_copy_rates_from_pos",
        "_copy_rates_range",
        "_copy_ticks_range",
        "_calculate_dom_vwap",
        "_market_book_add",
        "_market_book_get",
        "_market_book_release",
        "_capture_chart_screenshot",
        "_calc_margin_sync",
        "_fetch_ticks_sync",
        "_probe_broker_ticks",
        "_place_order",
        "_modify_position",
        "_modify_pending_order",
        "_close_position",
        "_cancel_order",
        "_get_open_positions",
        "_get_orders",
        "_get_deal_history",
        "_get_order_history",
        "_probe_vix_sync",
    }
)


class _JobObjectBasicLimitInfo(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wt.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wt.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wt.DWORD),
        ("SchedulingClass", wt.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        (field, ctypes.c_uint64)
        for field in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    ]


class _JobObjectExtendedLimitInfo(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobObjectBasicLimitInfo),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _create_kill_on_close_job() -> Optional[int]:
    if sys.platform != "win32":
        return None
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
    k32.CreateJobObjectW.restype = wt.HANDLE
    k32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
    k32.SetInformationJobObject.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _JobObjectExtendedLimitInfo()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        k32.CloseHandle(job)
        return None
    return int(job)


def _assign_pid_to_job(job_handle: Optional[int], pid: int) -> bool:
    if not job_handle or sys.platform != "win32":
        return False
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.OpenProcess.restype = wt.HANDLE
    k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    k32.AssignProcessToJobObject.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL
    proc_handle = k32.OpenProcess(0x0100 | 0x0001 | 0x0200, False, pid)
    if not proc_handle:
        return False
    try:
        return bool(k32.AssignProcessToJobObject(job_handle, proc_handle))
    finally:
        k32.CloseHandle(proc_handle)


def _close_job_handle(job_handle: Optional[int]) -> None:
    if job_handle and sys.platform == "win32":
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL
        k32.CloseHandle(job_handle)


def _consume_future_exception(fut: asyncio.Future[Any]) -> None:
    if fut.done() and not fut.cancelled():
        _ = fut.exception()


def _build_remote_exception(err_type: str, err_msg: str) -> Exception:
    if err_type == "MT5ProfileMismatchError":
        return MT5ProfileMismatchError(err_msg)
    if err_type == "BrokerConnectionError":
        return BrokerConnectionError(err_msg)
    if err_type == "ValueError":
        return ValueError(err_msg)
    if err_type == "ConnectionError":
        return ConnectionError(err_msg)
    if err_type == "TimeoutError":
        return TimeoutError(err_msg)
    return RuntimeError(f"{err_type}: {err_msg}")


def _replay_worker_logs(records: list[Any]) -> None:
    for item in records:
        if isinstance(item, (list, tuple)) and len(item) == 3:
            log_name, level_no, msg = item
            logging.getLogger(str(log_name)).log(int(level_no), str(msg))


class MT5ProcessWorker:
    """Supervises an isolated MetaTrader5 child process over anonymous binary-framed pipes."""

    def __init__(
        self,
        *,
        critical_preempt_grace: float = 0.5,
        max_consecutive_timeouts: int = 3,
        worker_script: Optional[Path] = None,
        auto_relogin_timeout: float = 10.0,
        bg_aging_seconds: float = 1.5,
        max_std_before_bg: int = 4,
    ) -> None:
        self._worker_script = worker_script or Path(__file__).with_name("_worker_entry.py")
        self._critical_preempt_grace = max(0.05, float(critical_preempt_grace))
        self._max_consecutive_timeouts = max(1, int(max_consecutive_timeouts))
        self._auto_relogin_timeout = max(0.05, float(auto_relogin_timeout))
        self._bg_aging_seconds = max(0.05, float(bg_aging_seconds))
        self._max_std_before_bg = max(1, int(max_std_before_bg))
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._proc_connected = False
        self._connect_params: Optional[tuple[Any, ...]] = None
        self._last_trade_mode: Optional[int] = None
        self._job_handle: Optional[int] = _create_kill_on_close_job()
        self._stderr_lines: collections.deque[str] = collections.deque(maxlen=200)
        self._io_executor: ThreadPoolExecutor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="MT5PipeIO")
        self._queue: Optional[asyncio.PriorityQueue[Any]] = None
        self._worker_task: Optional[asyncio.Task[None]] = None
        self._counter = 0
        self._req_id = 0
        self._generation = 0
        self._consecutive_timeouts = 0
        self._circuit_open = False
        self._critical_waiting_event: Optional[asyncio.Event] = None
        self._pending_critical_count = 0
        self._active_io_fut: Optional[asyncio.Future[Any]] = None
        self._staged: list[tuple[tuple[Any, ...], float]] = []
        self._std_streak = 0
        self._pending_meta: dict[int, _QueuedMeta] = {}
        self.respawn_count = 0
        self.auto_relogin_count = 0
        self.spawned_pids: list[int] = []

    def _release_critical_once(self, priority: int, fid: int) -> None:
        release_critical_once(self, priority, fid)

    def _record_real_timeout(self, op: str) -> None:
        """Record a genuine execution/relogin timeout and trip circuit breaker at threshold."""
        self._consecutive_timeouts += 1
        logger.warning(
            "[MT5Client] Operation %s timed out on isolated worker (consecutive=%d/%d)",
            op,
            self._consecutive_timeouts,
            self._max_consecutive_timeouts,
        )
        if self._consecutive_timeouts >= self._max_consecutive_timeouts:
            self._circuit_open = True
            logger.critical(
                "[MT5Client] %d consecutive timeouts detected on isolated MT5 worker. "
                "Opening circuit breaker for background tasks until reconnect or critical recovery.",
                self._consecutive_timeouts,
            )

    @property
    def last_trade_mode(self) -> Optional[int]:
        return self._last_trade_mode

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def consecutive_timeouts(self) -> int:
        return self._consecutive_timeouts

    @property
    def circuit_open(self) -> bool:
        return self._circuit_open

    def _ensure_io_executor(self) -> ThreadPoolExecutor:
        if getattr(self._io_executor, "_shutdown", False):
            self._io_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="MT5PipeIO")
        return self._io_executor

    def _build_child_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.pop("COVERAGE_PROCESS_START", None)
        src_root = str(Path(__file__).resolve().parents[4])
        existing_pp = env.get("PYTHONPATH", "")
        if src_root not in existing_pp.split(os.pathsep):
            env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root
        return env

    def _spawn_sync(self) -> subprocess.Popen[bytes]:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
        proc = subprocess.Popen(
            [sys.executable, "-u", str(self._worker_script)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=self._build_child_env(),
            creationflags=creationflags,
        )
        _assign_pid_to_job(self._job_handle, proc.pid)
        self.spawned_pids.append(proc.pid)

        def _drain_stderr(child: subprocess.Popen[bytes]) -> None:
            assert child.stderr is not None
            try:
                for raw_line in iter(child.stderr.readline, b""):
                    line = raw_line.decode("utf-8", errors="replace").rstrip()
                    self._stderr_lines.append(line)
                    if line:
                        logger.debug(f"[MT5WorkerStderr] {line}")
            except (OSError, ValueError) as exc:
                logger.debug("[MT5WorkerStderr] Stream drain closed: %s", exc)

        threading.Thread(target=_drain_stderr, args=(proc,), name="MT5WorkerStderr", daemon=True).start()
        return proc

    @staticmethod
    def _close_pipes_and_wait_sync(proc: subprocess.Popen[bytes]) -> None:
        try:
            proc.wait(timeout=3.0)
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.debug("[MT5Worker] Subprocess wait timed out or closed: %s", exc)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except (OSError, ValueError) as exc:
                    logger.debug("[MT5Worker] Pipe close skipped: %s", exc)

    async def _terminate_and_reap(
        self,
        proc: Optional[subprocess.Popen[bytes]],
        io_fut: Optional[asyncio.Future[Any]] = None,
    ) -> None:
        """Terminate worker process first so blocked reader unblocks cleanly, then close pipes."""
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
        except OSError as exc:
            logger.debug("[MT5Worker] Force kill skipped: %s", exc)
        if io_fut is not None:
            io_fut.add_done_callback(_consume_future_exception)
            if not io_fut.done():
                await asyncio.wait({io_fut}, timeout=1.5)
            _consume_future_exception(io_fut)
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._ensure_io_executor(), self._close_pipes_and_wait_sync, proc)

    def _roundtrip_sync(
        self,
        proc: subprocess.Popen[bytes],
        req_id: int,
        op: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> tuple[dict[str, Any], list[bytes]]:
        assert proc.stdin is not None and proc.stdout is not None
        payload = {
            "id": req_id,
            "op": op,
            "args": [encode_value(a) for a in args],
            "kwargs": {str(k): encode_value(v) for k, v in kwargs.items()},
        }
        write_frame(proc.stdin, payload)
        resp, blobs = read_frame(proc.stdout)
        if resp.get("id") != req_id:
            raise ConnectionError(f"MT5 IPC frame req_id mismatch: expected {req_id}, got {resp.get('id')}")
        return resp, blobs

    async def _ensure_live_and_connected(self, op: str, deadline_mono: float) -> subprocess.Popen[bytes]:
        loop = asyncio.get_running_loop()
        executor = self._ensure_io_executor()
        proc = self._proc
        if proc is None or proc.poll() is not None:
            if proc is not None:
                self._proc = None
                self._proc_connected = False
                await self._terminate_and_reap(proc)
            proc = await loop.run_in_executor(executor, self._spawn_sync)
            self._proc = proc
            self._proc_connected = False
            self.respawn_count += 1

        if (
            not self._proc_connected
            and self._connect_params is not None
            and op not in ("_connect", "_disconnect", "__ping__")
        ):
            min_boot_grace = min(3.0, self._auto_relogin_timeout)
            rem = min(self._auto_relogin_timeout, max(min_boot_grace, deadline_mono - time.monotonic()))
            self._req_id += 1
            boot_fut = loop.run_in_executor(
                executor,
                self._roundtrip_sync,
                proc,
                self._req_id,
                "_connect",
                self._connect_params,
                {},
            )
            self._active_io_fut = boot_fut
            done, _ = await asyncio.wait({boot_fut}, timeout=rem)
            self._active_io_fut = None
            if boot_fut not in done:
                self._proc = None
                self._proc_connected = False
                self._generation += 1
                await self._terminate_and_reap(proc, boot_fut)
                raise TimeoutError("MT5 worker auto-relogin timed out after respawn")
            boot_resp, _ = boot_fut.result()
            _replay_worker_logs(boot_resp.get("logs") or [])
            if boot_resp.get("ok") and boot_resp.get("result"):
                self._proc_connected = True
                self._last_trade_mode = boot_resp.get("trade_mode")
                self.auto_relogin_count += 1
            else:
                raise ConnectionError(f"MT5 worker auto-relogin failed: {boot_resp.get('err_msg')}")
        return proc

    def _ensure_loop_worker(self) -> asyncio.PriorityQueue[Any]:
        if self._critical_waiting_event is None:
            self._critical_waiting_event = asyncio.Event()
        if self._queue is None or self._worker_task is None or self._worker_task.done():
            self._queue = asyncio.PriorityQueue(maxsize=256)
            self._worker_task = asyncio.get_running_loop().create_task(self._worker_loop())
        return self._queue

    async def _await_io_or_interrupt(
        self,
        io_fut: asyncio.Future[Any],
        fut: asyncio.Future[Any],
        priority: int,
        deadline_mono: float,
        is_idempotent: bool,
    ) -> str:
        """Await worker response while honoring deadlines, caller cancellation, and critical preemption."""
        cancel_evt = asyncio.Event()
        fut.add_done_callback(lambda f: cancel_evt.set() if f.cancelled() else None)
        crit_evt = self._critical_waiting_event

        while not io_fut.done():
            if fut.cancelled():
                return "cancelled"
            rem = deadline_mono - time.monotonic()
            if rem <= 0:
                return "timeout"
            cancel_waiter: asyncio.Task[bool] = asyncio.create_task(cancel_evt.wait())
            wait_set: list[asyncio.Future[Any]] = [io_fut, cancel_waiter]
            crit_waiter: Optional[asyncio.Task[bool]] = None
            if priority > PRIORITY_CRITICAL and is_idempotent and crit_evt is not None:
                crit_waiter = asyncio.create_task(crit_evt.wait())
                wait_set.append(crit_waiter)

            done, pending = await asyncio.wait(wait_set, timeout=rem, return_when=asyncio.FIRST_COMPLETED)
            for pending_task in pending:
                if pending_task is not io_fut:
                    pending_task.cancel()
                    pending_task.add_done_callback(_consume_future_exception)

            if io_fut.done():
                return "done"
            if fut.cancelled() or cancel_waiter in done:
                return "cancelled"
            if crit_waiter is not None and crit_waiter in done:
                grace = min(self._critical_preempt_grace, max(0.0, deadline_mono - time.monotonic()))
                done_grace, _ = await asyncio.wait({io_fut}, timeout=grace)
                if io_fut in done_grace:
                    return "done"
                if self._pending_critical_count <= 0:
                    continue
                return "preempted"
            return "timeout"
        return "done"

    def _drain_queue_into_staged(self, queue: asyncio.PriorityQueue[Any]) -> None:
        drain_queue_into_staged(self, queue)

    def _pick_next_staged(self, queue: asyncio.PriorityQueue[Any]) -> Optional[tuple[Any, ...]]:
        return pick_next_staged(self, queue)

    async def _worker_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            queue = self._queue
            if queue is None:
                break
            if not self._staged:
                try:
                    first_item = await queue.get()
                except asyncio.CancelledError:
                    break
                first_fut = first_item[7]
                first_meta = self._pending_meta.get(id(first_fut))
                first_enq = first_meta.enqueued_mono if first_meta is not None else time.monotonic()
                self._staged.append((first_item, first_enq))

            self._drain_queue_into_staged(queue)
            picked = self._pick_next_staged(queue)
            if picked is None:
                continue

            priority, _counter, op, args, kwargs, deadline_mono, is_idempotent, fut = picked
            io_fut: Optional[asyncio.Future[Any]] = None
            try:
                proc = await self._ensure_live_and_connected(op, deadline_mono)
                if time.monotonic() >= deadline_mono:
                    self._record_real_timeout(op)
                    if not fut.done() and not fut.cancelled():
                        fut.set_exception(TimeoutError(f"MT5 operation {op} timed out after worker respawn"))
                    continue
                self._req_id += 1
                rid = self._req_id
                io_fut = loop.run_in_executor(
                    self._ensure_io_executor(),
                    self._roundtrip_sync,
                    proc,
                    rid,
                    op,
                    args,
                    kwargs,
                )
                self._active_io_fut = io_fut
                outcome = await self._await_io_or_interrupt(io_fut, fut, priority, deadline_mono, is_idempotent)

                if outcome != "done":
                    stale_proc = self._proc
                    self._proc = None
                    self._proc_connected = False
                    self._generation += 1
                    self._active_io_fut = None
                    await self._terminate_and_reap(stale_proc, io_fut)
                    if outcome == "preempted":
                        if not fut.done() and not fut.cancelled():
                            fut.set_exception(MT5PreemptedError(f"MT5 operation {op} preempted by PRIORITY_CRITICAL"))
                    elif outcome == "timeout":
                        self._record_real_timeout(op)
                        if not fut.done() and not fut.cancelled():
                            fut.set_exception(TimeoutError(f"MT5 operation {op} timed out"))
                    continue

                self._active_io_fut = None
                resp, blobs = io_fut.result()
                _replay_worker_logs(resp.get("logs") or [])

                if op == "_connect":
                    if resp.get("ok") and resp.get("result"):
                        self._proc_connected = True
                        self._connect_params = args
                        self._last_trade_mode = resp.get("trade_mode")
                    else:
                        self._proc_connected = False
                elif op == "_disconnect":
                    self._proc_connected = False
                    self._connect_params = None
                    self._last_trade_mode = None

                if resp.get("ok"):
                    self._consecutive_timeouts = 0
                    self._circuit_open = False
                    val = decode_value(resp.get("result"), blobs)
                    if not fut.done() and not fut.cancelled():
                        fut.set_result(val)
                else:
                    exc = _build_remote_exception(
                        str(resp.get("err_type") or "RuntimeError"),
                        str(resp.get("err_msg") or "Unknown MT5 worker error"),
                    )
                    if not fut.done() and not fut.cancelled():
                        fut.set_exception(exc)
            except asyncio.CancelledError:
                if not fut.done() and not fut.cancelled():
                    fut.set_exception(ConnectionError("MT5 disconnected"))
                break
            except TimeoutError as timeout_err:
                self._active_io_fut = None
                self._record_real_timeout(op)
                if not fut.done() and not fut.cancelled():
                    fut.set_exception(timeout_err)
            except (EOFError, BrokenPipeError, OSError) as io_err:
                stale_io = self._proc
                self._proc = None
                self._proc_connected = False
                self._generation += 1
                self._active_io_fut = None
                await self._terminate_and_reap(stale_io, io_fut)
                if not fut.done() and not fut.cancelled():
                    fut.set_exception(ConnectionError(f"MT5 worker IPC died: {io_err}"))
            except Exception as exc:
                self._active_io_fut = None
                if not fut.done() and not fut.cancelled():
                    fut.set_exception(exc)
            finally:
                queue.task_done()

    async def call(
        self,
        op: str,
        *args: Any,
        priority: int = PRIORITY_STANDARD,
        timeout: float = 30.0,
        is_idempotent: Optional[bool] = None,
        **kwargs: Any,
    ) -> Any:
        """Execute an allowlisted MT5 operation in the isolated worker process."""
        if op not in ALLOWLISTED_WORKER_OPS:
            raise ValueError(f"Operation {op!r} is not allowlisted on MT5 worker")
        if (
            self._circuit_open
            and priority >= PRIORITY_BACKGROUND
            and op not in ("_connect", "_disconnect", "_is_connected")
        ):
            raise BrokerConnectionError("MT5 worker circuit open after consecutive timeouts; awaiting reconnect")

        eff_idempotent = (op not in NON_IDEMPOTENT_OPS) if is_idempotent is None else is_idempotent
        loop = asyncio.get_running_loop()
        queue = self._ensure_loop_worker()
        self._counter += 1
        fut: asyncio.Future[Any] = loop.create_future()
        now_mono = time.monotonic()
        deadline_mono = now_mono + float(timeout)
        fid = id(fut)
        dispatched_evt = asyncio.Event()
        self._pending_meta[fid] = _QueuedMeta(enqueued_mono=now_mono, dispatched_evt=dispatched_evt)
        if priority == PRIORITY_CRITICAL:
            self._pending_critical_count += 1
            if self._critical_waiting_event is not None:
                self._critical_waiting_event.set()
        try:
            queue.put_nowait((priority, self._counter, op, args, kwargs, deadline_mono, eff_idempotent, fut))
        except asyncio.QueueFull as exc:
            self._release_critical_once(priority, fid)
            self._pending_meta.pop(fid, None)
            raise BrokerConnectionError("MT5 worker queue full (256 items) — terminal IPC may be stalled") from exc

        disp_task = asyncio.create_task(dispatched_evt.wait())
        try:
            wait_rem = max(0.0, deadline_mono - time.monotonic())
            done, _ = await asyncio.wait(
                {fut, disp_task},
                timeout=wait_rem,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done and not fut.done() and not dispatched_evt.is_set():
                self._release_critical_once(priority, fid)
                self._pending_meta.pop(fid, None)
                fut.cancel()
                raise MT5QueueExpiredError(f"MT5 operation {op} expired in queue before dispatch")
        except asyncio.CancelledError:
            self._release_critical_once(priority, fid)
            self._pending_meta.pop(fid, None)
            fut.cancel()
            raise
        finally:
            if not disp_task.done():
                disp_task.cancel()
                disp_task.add_done_callback(_consume_future_exception)

        try:
            return await fut
        except asyncio.CancelledError:
            self._release_critical_once(priority, fid)
            self._pending_meta.pop(fid, None)
            fut.cancel()
            raise

    async def reset_pipeline(self) -> None:
        """Terminate any hung child process and reset circuit-breaker state."""
        self._generation += 1
        self._consecutive_timeouts = 0
        self._circuit_open = False
        self._proc_connected = False
        stale_proc = self._proc
        self._proc = None
        active_io = self._active_io_fut
        self._active_io_fut = None
        await self._terminate_and_reap(stale_proc, active_io)

    async def close(self) -> None:
        """Shut down worker loop, gracefully close or kill child, and release OS handles."""
        wt_task = self._worker_task
        self._worker_task = None
        queue = self._queue
        self._queue = None

        from monika.core.primitives.async_tasks import cancel_and_await_task

        await cancel_and_await_task(wt_task, name="mt5_process_worker.wait_task", logger=logger)

        active_io = self._active_io_fut
        self._active_io_fut = None
        if self._proc is not None and self._proc.poll() is None and active_io is None:
            try:
                self._req_id += 1
                shut_fut = asyncio.get_running_loop().run_in_executor(
                    self._ensure_io_executor(),
                    self._roundtrip_sync,
                    self._proc,
                    self._req_id,
                    "__shutdown__",
                    (),
                    {},
                )
                await asyncio.wait({shut_fut}, timeout=1.0)
                _consume_future_exception(shut_fut)
            except Exception as exc:
                logger.debug("[MT5Worker] Shutdown RPC skipped: %s", exc)

        drain_pending_queues_on_close(self, queue)

        if self._proc is not None:
            proc = self._proc
            self._proc = None
            self._proc_connected = False
            await self._terminate_and_reap(proc, active_io)
        elif active_io is not None:
            active_io.add_done_callback(_consume_future_exception)

        self._connect_params = None
        self._last_trade_mode = None
        self._io_executor.shutdown(wait=True, cancel_futures=True)
        _close_job_handle(self._job_handle)
        self._job_handle = None
