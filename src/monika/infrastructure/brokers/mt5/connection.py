"""
Connection lifecycle, priority queue worker, and gateway failover logic for MT5Client.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import functools
import os
import time
from typing import Any, Optional

from monika.core.paths import load_monika_dotenv

from ._ipc_protocol import is_native_mt5_c_extension
from ._process_worker import ALLOWLISTED_WORKER_OPS, MT5ProcessWorker
from .base import MT5ClientBase
from .constants import (
    BrokerConnectionError,
    MT5PreemptedError,
    MT5ProfileMismatchError,
    PRIORITY_BACKGROUND,
    PRIORITY_CRITICAL,
    PRIORITY_STANDARD,
    logger,
)
from .primitives import _connect, _disconnect, _get_account_info, _is_connected

load_monika_dotenv()


class MT5ConnectionComponent(MT5ClientBase):
    """Mixin handling connection lifecycle, worker queues, and secondary gateway failover."""

    def __init__(self, settings: Optional[dict[str, Any]] = None):
        self.settings = settings or {}

        # Centralized credential resolution: settings -> CredentialVault -> os.getenv
        from monika.core.security.credential_vault import vault

        def _resolve_cred(setting_path: list[str], env_var: str, default: Any = "") -> Any:
            # 1. settings dict lookup by nested key path
            cur: Any = self.settings
            for key in setting_path:
                if isinstance(cur, dict) and key in cur:
                    cur = cur[key]
                else:
                    cur = None
                    break
            if cur is not None and cur != "":
                return cur
            # 2. CredentialVault lookup (handles OS vault, encrypted file vault, env)
            vault_val = vault.get_secret(env_var)
            if vault_val is not None and vault_val != "":
                return vault_val
            # 3. Fallback to os.getenv
            return os.getenv(env_var, default)

        raw_acc = _resolve_cred(["execution", "mt5_account"], "MT5_ACCOUNT", 0)
        if not raw_acc:
            raw_acc = _resolve_cred(["execution", "mt5_login"], "MT5_LOGIN", 0)
        try:
            self.account = int(raw_acc)
        except ValueError, TypeError:
            self.account = 0

        self.password = str(_resolve_cred(["execution", "mt5_password"], "MT5_PASSWORD", ""))
        self.server = str(_resolve_cred(["execution", "mt5_server"], "MT5_SERVER", ""))
        self.path = str(
            _resolve_cred(
                ["execution", "mt5_path"],
                "MT5_PATH",
                "C:/Program Files/MetaTrader 5/terminal64.exe",
            )
        )

        # Secondary Gateway Configuration
        raw_sec_acc = _resolve_cred(["execution", "mt5_secondary_account"], "MT5_SECONDARY_ACCOUNT", 0)
        try:
            self.secondary_account = int(raw_sec_acc)
        except ValueError, TypeError:
            self.secondary_account = 0

        self.secondary_password = str(
            _resolve_cred(["execution", "mt5_secondary_password"], "MT5_SECONDARY_PASSWORD", "")
        )
        self.secondary_server = str(_resolve_cred(["execution", "mt5_secondary_server"], "MT5_SECONDARY_SERVER", ""))
        self.secondary_path = str(_resolve_cred(["execution", "mt5_secondary_path"], "MT5_SECONDARY_PATH", ""))
        self.active_gateway: str = "primary"  # "primary" or "secondary"
        self.notifier: Optional[Any] = None

        from monika.core.config.trading_mode import resolve_trading_mode

        self._connected = False
        self._timeframe_map: dict[str, int] = {}
        self.paper_trading = resolve_trading_mode(self.settings).is_paper
        # Dedicated single-thread executor for thread-affine MetaTrader5 COM API calls
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="MT5Worker")
        self._priority_queue: Optional[asyncio.PriorityQueue[Any]] = None
        self._worker_task: Optional[asyncio.Task[None]] = None
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._queue_counter: int = 0
        # Sub-second micro-batch tick poller state (MEDIUM-5)
        self._tick_poller_thread: Optional[Any] = None
        self._tick_poller_stop_event: Optional[Any] = None
        self._last_ticks: dict[str, tuple[float, float]] = {}
        self._poller_interval: float = float(
            self.settings.get("trading", {}).get("schedule", {}).get("tick_poller_interval_seconds", 0.25)
        )
        self._broker_utc_offset_seconds: Optional[int] = None
        # 2-Phase Order Commit Protocol Manager
        from monika.infrastructure.storage.pending_action import PendingActionManager

        self.pending_action_manager = PendingActionManager()
        self.mt5_fail_count = 0
        self._default_ipc_timeout: float = 30.0
        self._consecutive_timeouts: int = 0
        self._worker_generation: int = 0
        self._last_connected_ok_mono: float = 0.0
        self._is_connected_ttl_seconds: float = 2.0
        self._trade_mode: Optional[int] = None
        mt5_cfg = self.settings.get("trading", {}).get("mt5", {}) if isinstance(self.settings, dict) else {}
        mt5_cfg_dict = mt5_cfg if isinstance(mt5_cfg, dict) else {}
        env_iso = os.getenv("MONIKA_MT5_PROCESS_ISOLATION", "").strip().lower()
        if env_iso in ("0", "false", "no", "off"):
            self._process_isolation_enabled = False
        elif env_iso in ("1", "true", "yes", "on"):
            self._process_isolation_enabled = True
        else:
            self._process_isolation_enabled = bool(mt5_cfg_dict.get("process_isolation", True))
        self._force_process_isolation: bool = bool(mt5_cfg_dict.get("_force_process_isolation", False))
        self._critical_preempt_grace: float = float(mt5_cfg_dict.get("critical_preempt_grace_seconds", 0.5))
        self._process_worker: Optional[MT5ProcessWorker] = None
        self._cached_terminal_info: Optional[Any] = None

    def _uses_process_isolation(self) -> bool:
        if not getattr(self, "_process_isolation_enabled", False):
            return False
        if getattr(self, "_force_process_isolation", False):
            return True
        return is_native_mt5_c_extension()

    def _get_process_worker(self) -> MT5ProcessWorker:
        if self._process_worker is None:
            self._process_worker = MT5ProcessWorker(critical_preempt_grace=self._critical_preempt_grace)
        return self._process_worker

    @staticmethod
    def _resolve_process_op(fn: Any) -> Optional[str]:
        base_fn = getattr(fn, "__func__", fn)
        op_name = getattr(base_fn, "__name__", "")
        mod_name = getattr(base_fn, "__module__", "")
        if (
            op_name in ALLOWLISTED_WORKER_OPS
            and isinstance(mod_name, str)
            and mod_name.startswith("monika.infrastructure.")
        ):
            return op_name
        return None

    def get_current_gateway_params(self) -> tuple[str, int, str, str]:
        """Mengembalikan parameter koneksi untuk gateway yang sedang aktif."""
        if self.active_gateway == "secondary" and self.secondary_account > 0:
            return (
                self.secondary_path or self.path,
                self.secondary_account,
                self.secondary_password,
                self.secondary_server,
            )
        return self.path, self.account, self.password, self.server

    # ------------------------------------------------------------------
    # Connection lifecycle & Redundant Failover
    # ------------------------------------------------------------------

    async def connect(self, timeout: float = 15.0) -> bool:
        """Inisialisasi dan login ke MT5 (menggunakan gateway aktif). Mengembalikan True jika berhasil."""
        if not hasattr(self, "_executor") or self._executor is None or getattr(self._executor, "_shutdown", False):
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="MT5Worker")
        curr_path, curr_acc, curr_pass, curr_serv = self.get_current_gateway_params()
        expected_trade_mode = self.settings.get("execution", {}).get("expected_trade_mode") or os.getenv(
            "MT5_EXPECTED_TRADE_MODE"
        )
        try:
            success = await self._run(
                _connect, curr_path, curr_acc, curr_pass, curr_serv, expected_trade_mode, timeout=timeout
            )
            self._connected = success
            if success:
                from . import primitives as _primitives_mod

                pw = getattr(self, "_process_worker", None)
                proc_mode = pw.last_trade_mode if pw is not None else None
                last_mode = (
                    proc_mode if proc_mode is not None else getattr(_primitives_mod, "_LAST_CONNECTED_TRADE_MODE", None)
                )
                if last_mode is not None:
                    self._trade_mode = last_mode
                try:
                    from monika.core.telemetry.metrics_exporter import metrics

                    metrics.set_gauge("active_gateway_is_primary", 1.0 if self.active_gateway == "primary" else 0.0)
                    metrics.set_gauge("mt5_primary_connected", 1.0 if self.active_gateway == "primary" else 0.0)
                    metrics.set_gauge("mt5_secondary_connected", 1.0 if self.active_gateway == "secondary" else 0.0)
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")
            else:
                try:
                    from monika.core.telemetry.metrics_exporter import metrics

                    metrics.set_gauge("active_gateway_is_primary", 0.0)
                    metrics.set_gauge("mt5_primary_connected", 0.0)
                    metrics.set_gauge("mt5_secondary_connected", 0.0)
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")
            return success
        except MT5ProfileMismatchError as pe:
            logger.critical(f"MT5 [{self.active_gateway.upper()}] Profile Mismatch: {pe}")
            self._connected = False
            try:
                from monika.core.telemetry.metrics_exporter import metrics

                metrics.set_gauge("mt5_primary_connected", 0.0)
                metrics.set_gauge("mt5_secondary_connected", 0.0)
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
            raise
        except (ConnectionError, TimeoutError) as ce:
            logger.error(f"MT5 [{self.active_gateway.upper()}] Connection failed or timed out: {ce}")
            self._connected = False
            try:
                from monika.core.telemetry.metrics_exporter import metrics

                metrics.set_gauge("mt5_primary_connected", 0.0)
                metrics.set_gauge("mt5_secondary_connected", 0.0)
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
            return False
        except Exception as e:
            logger.error(f"MT5 [{self.active_gateway.upper()}] Init unexpectedly failed: {e}")
            self._connected = False
            try:
                from monika.core.telemetry.metrics_exporter import metrics

                metrics.set_gauge("mt5_primary_connected", 0.0)
                metrics.set_gauge("mt5_secondary_connected", 0.0)
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
            return False

    async def failover_to_secondary(self) -> bool:
        """Berpindah ke gateway MT5 sekunder saat gateway primer tidak dapat dihubungi."""
        if not self.secondary_account or not self.secondary_server:
            logger.warning("Failover to secondary MT5 gateway requested, but secondary credentials are not configured.")
            return False
        logger.warning(f"Initiating MT5 Failover: Switching from {self.active_gateway} -> secondary gateway...")
        await self.disconnect()
        self.active_gateway = "secondary"
        success = await self.connect()
        if success:
            logger.warning("MT5 Failover SUCCESSFUL: Operating on secondary terminal gateway.")
            if self.notifier is not None:
                try:
                    t = asyncio.create_task(
                        self.notifier.send_warning(
                            "[DARURAT] <b>MT5 FAILOVER</b>: System switched to secondary MT5 gateway."
                        )
                    )
                    self._background_tasks.add(t)
                    t.add_done_callback(self._background_tasks.discard)
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")
        else:
            logger.error("MT5 Failover FAILED: Could not establish connection to secondary MT5 gateway.")
        return success

    async def fallback_to_primary(self) -> bool:
        """Kembali ke gateway MT5 primer saat sudah pulih."""
        logger.info("Attempting fallback from secondary to primary MT5 gateway...")
        await self.disconnect()
        self.active_gateway = "primary"
        success = await self.connect()
        if success:
            logger.info("MT5 Fallback SUCCESSFUL: Restored primary gateway connection.")
            if self.notifier is not None:
                try:
                    t = asyncio.create_task(
                        self.notifier.send_info("[INFO] <b>MT5 RESTORED</b>: System returned to primary MT5 gateway.")
                    )
                    self._background_tasks.add(t)
                    t.add_done_callback(self._background_tasks.discard)
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")
        else:
            logger.warning("MT5 Fallback failed: Primary gateway still down, reverting to secondary.")
            self.active_gateway = "secondary"
            await self.connect()
        return success

    @property
    def trade_mode(self) -> Optional[int]:
        """MT5 account trade mode: 0=DEMO, 1=CONTEST, 2=REAL."""
        return getattr(self, "_trade_mode", None)

    @property
    def is_demo_account(self) -> bool:
        """True if MT5 account is verified to be a DEMO account (trade_mode == 0)."""
        return getattr(self, "_trade_mode", None) == 0

    async def disconnect(self) -> None:
        """Tutup koneksi MT5."""
        self.stop_tick_poller()
        try:
            if getattr(self, "_process_worker", None) is None or not self._uses_process_isolation():
                await self._run(_disconnect, priority=PRIORITY_CRITICAL, timeout=3.0)
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")
        finally:
            self._connected = False
            self._last_connected_ok_mono = 0.0
            self._trade_mode = None
            self._broker_utc_offset_seconds = None
            self._cached_terminal_info = None
            pw = getattr(self, "_process_worker", None)
            self._process_worker = None
            if pw is not None:
                try:
                    await pw.close()
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")
            queue = self._priority_queue
            self._priority_queue = None
            if self._worker_task and not self._worker_task.done():
                self._worker_task.cancel()
                try:
                    await self._worker_task
                except asyncio.CancelledError, Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")
            for bg_task in list(getattr(self, "_background_tasks", ())):
                if not bg_task.done():
                    bg_task.cancel()
            getattr(self, "_background_tasks", set()).clear()
            if queue is not None:
                while not queue.empty():
                    try:
                        item = queue.get_nowait()
                        fut = item[-1]
                        if hasattr(fut, "done") and not fut.done() and not fut.cancelled():
                            fut.set_exception(ConnectionError("MT5 disconnected"))
                    except Exception:
                        break
            try:
                if hasattr(self, "_executor") and self._executor:
                    self._executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
        logger.info(f"MT5 ({self.active_gateway}) disconnected.")

    async def is_connected(self) -> bool:
        """Periksa apakah terminal MT5 masih hidup."""
        if not getattr(self, "_connected", False):
            return False
        connected = await self._run(_is_connected)
        if connected:
            self._last_connected_ok_mono = time.monotonic()
        else:
            self._connected = False
            self._last_connected_ok_mono = 0.0
        return connected

    async def ensure_connected(self) -> bool:
        """Cek koneksi dan lakukan reconnect dengan auto-failover ke gateway sekunder jika perlu."""
        ttl = float(getattr(self, "_is_connected_ttl_seconds", 2.0))
        if (
            getattr(self, "_connected", False)
            and getattr(self, "mt5_fail_count", 0) == 0
            and ttl > 0.0
            and (time.monotonic() - getattr(self, "_last_connected_ok_mono", 0.0)) < ttl
        ):
            return True
        if await self.is_connected():
            if getattr(self, "mt5_fail_count", 0) > 0:
                self.mt5_fail_count = 0
                try:
                    from monika.domain.ports.risk_ports import get_default_notifier

                    notifier = get_default_notifier()
                    if notifier is not None:
                        await notifier.send_info("[OK] <b>MT5 Reconnected</b>")
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")
            return True

        logger.info(f"MT5 ({self.active_gateway}) connection lost, attempting to reconnect...")

        max_attempts = 2 if self.paper_trading else 4
        delay = 2.0

        for attempt in range(1, max_attempts + 1):
            if await self.connect():
                logger.info(f"MT5 ({self.active_gateway}) reconnected successfully on attempt {attempt}")
                self.mt5_fail_count = 0
                return True
            logger.warning(f"MT5 reconnect attempt {attempt} failed, waiting {delay}s...")
            await asyncio.sleep(delay)
            delay = min(20.0, delay * 2)

        # Jika primary gagal dan secondary terkonfigurasi, coba failover
        if self.active_gateway == "primary" and self.secondary_account > 0:
            logger.warning("Primary MT5 reconnect exhausted. Triggering automatic failover to secondary gateway...")
            return await self.failover_to_secondary()

        if self.paper_trading:
            logger.warning(
                "MT5 auto-reconnect failed. Operating in offline mode because paper_trading=True. Continuing without MT5."
            )
            return False

        logger.error("MT5 auto-reconnect failed after maximum attempts.")
        self.mt5_fail_count = getattr(self, "mt5_fail_count", 0) + 1

        if self.mt5_fail_count % 6 == 1:
            try:
                from monika.domain.ports.risk_ports import get_default_notifier

                notifier = get_default_notifier()
                if notifier is not None:
                    await notifier.send_critical(
                        f"[DARURAT] <b>MT5 CONNECTION FAILED</b>\n"
                        f"Cannot reconnect to MetaTrader5 after max attempts.\n"
                        f"(Fail count: {self.mt5_fail_count}).\n"
                        f"Please check MT5 terminal immediately!"
                    )
            except Exception as notif_err:
                logger.error(f"Failed to send MT5 connection critical alert: {notif_err}")
        return False

    def _ensure_worker(self) -> asyncio.PriorityQueue[Any]:
        """Menginisialisasi asyncio PriorityQueue dan worker task secara lazy."""
        loop = asyncio.get_running_loop()
        if not hasattr(self, "_executor") or self._executor is None or getattr(self._executor, "_shutdown", False):
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="MT5Worker")
        if self._priority_queue is None or self._worker_task is None or self._worker_task.done():
            self._priority_queue = asyncio.PriorityQueue(maxsize=256)
            self._worker_task = loop.create_task(self._priority_worker_loop())
        return self._priority_queue

    async def _priority_worker_loop(self) -> None:
        """Dedicated worker loop yang mengambil tugas dari PriorityQueue dan menjalankannya di STA ThreadPoolExecutor."""
        staged: list[tuple[tuple[Any, ...], float]] = []
        std_streak = 0
        max_std_before_bg = 4
        bg_aging_sec = 1.5

        def _safe_task_done(q: Any) -> None:
            try:
                q.task_done()
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")

        while True:
            queue = self._priority_queue
            if queue is None:
                break
            try:
                if not staged:
                    first_item = await queue.get()
                    if not isinstance(first_item, tuple) or len(first_item) < 6:
                        _safe_task_done(queue)
                        continue
                    staged.append((first_item, time.monotonic()))

                if isinstance(queue, asyncio.PriorityQueue):
                    now_drain = time.monotonic()
                    while True:
                        try:
                            raw_item = queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                        staged.append((raw_item, now_drain))
            except asyncio.CancelledError, GeneratorExit:
                break
            except Exception as ex:
                logger.error(f"[MT5PriorityWorker] Queue retrieval error: {ex}")
                continue

            now_mono = time.monotonic()
            kept: list[tuple[tuple[Any, ...], float]] = []
            for item, enq in staged:
                if item[5].cancelled():
                    _safe_task_done(queue)
                    continue
                kept.append((item, enq))
            staged = kept
            if not staged:
                continue

            crit_idxs = [(idx, entry[0][1]) for idx, entry in enumerate(staged) if entry[0][0] == PRIORITY_CRITICAL]
            if crit_idxs:
                pick_idx = min(crit_idxs, key=lambda pair: pair[1])[0]
                std_streak = 0
            else:
                bg_idxs = [
                    (idx, entry[1], entry[0][1])
                    for idx, entry in enumerate(staged)
                    if entry[0][0] >= PRIORITY_BACKGROUND
                ]
                non_bg_exists = any(entry[0][0] < PRIORITY_BACKGROUND for entry in staged)
                pick_idx = -1
                if bg_idxs:
                    oldest_bg_idx, oldest_bg_enq, _ = min(bg_idxs, key=lambda pair: pair[2])
                    if (
                        not non_bg_exists
                        or (now_mono - oldest_bg_enq) >= bg_aging_sec
                        or std_streak >= max_std_before_bg
                    ):
                        pick_idx = oldest_bg_idx
                        std_streak = 0
                if pick_idx < 0:
                    pick_idx = min(range(len(staged)), key=lambda idx: (staged[idx][0][0], staged[idx][0][1]))
                    std_streak = (std_streak + 1) if staged[pick_idx][0][0] < PRIORITY_BACKGROUND else 0

            chosen_item, _ = staged.pop(pick_idx)
            priority, counter, fn, args, kwargs, future = chosen_item

            try:
                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(self._executor, functools.partial(fn, *args, **kwargs))
                if not future.cancelled() and not future.done():
                    future.set_result(result)
            except asyncio.CancelledError:
                if not future.cancelled() and not future.done():
                    future.set_exception(ConnectionError("MT5 disconnected"))
                _safe_task_done(queue)
                for rem_item, _ in staged:
                    rem_fut = rem_item[5]
                    if not rem_fut.cancelled() and not rem_fut.done():
                        rem_fut.set_exception(ConnectionError("MT5 disconnected"))
                    _safe_task_done(queue)
                staged.clear()
                break
            except Exception as exc:
                if not future.cancelled() and not future.done():
                    future.set_exception(exc)
            finally:
                _safe_task_done(queue)

    def _resolve_priority(self, fn: Any, explicit_priority: Optional[int] = None) -> int:
        """Menentukan tingkat prioritas eksekusi MT5 (0=Critical, 5=Standard, 10=Background)."""
        if explicit_priority is not None:
            return explicit_priority
        fn_name = getattr(fn, "__name__", "")
        if fn_name in (
            "_place_order",
            "place_order",
            "_modify_position",
            "modify_position",
            "_modify_order",
            "modify_order",
            "_close_position",
            "close_position",
            "_close_all_positions",
            "close_all_positions",
            "emergency_close_all",
            "kill_switch",
            "_disconnect",
            "disconnect",
        ):
            return PRIORITY_CRITICAL
        if fn_name in ("_copy_rates_from_pos", "_copy_rates_range", "copy_rates_range", "fetch_and_save_all"):
            return PRIORITY_BACKGROUND
        return PRIORITY_STANDARD

    def _reset_worker_pipeline(self, expected_generation: int) -> bool:
        """Atomically detach a stalled worker loop/queue and spin up a fresh executor once per generation."""
        if self._worker_generation != expected_generation:
            return False
        self._worker_generation = expected_generation + 1
        self._connected = False
        self._last_connected_ok_mono = 0.0
        self._consecutive_timeouts = 0
        logger.critical(
            "[MT5Client] 3 consecutive timeouts detected on MT5 worker. "
            "Resetting worker executor and marking MT5 disconnected."
        )
        old_worker = self._worker_task
        old_queue = self._priority_queue
        self._worker_task = None
        self._priority_queue = None
        if old_worker is not None and not old_worker.done():
            old_worker.cancel()
        if old_queue is not None:
            while not old_queue.empty():
                item = old_queue.get_nowait()
                fut = item[-1]
                if not fut.done():
                    fut.set_exception(TimeoutError("MT5 worker reset after consecutive timeouts"))
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="MT5Worker-Healed")
        return True

    async def _run(
        self,
        fn: Any,
        *args: Any,
        priority: Optional[int] = None,
        timeout: Optional[float] = None,
        **kwargs: Any,
    ) -> Any:
        """Jalankan fungsi sinkron MT5 via subprocess terisolasi atau PriorityQueue executor."""
        if isinstance(fn, functools.partial):
            op_fn = fn.func
            op_args = (*fn.args, *args)
            op_kwargs = {**fn.keywords, **kwargs}
        else:
            op_fn = fn
            op_args = args
            op_kwargs = kwargs

        eff_priority = self._resolve_priority(op_fn, priority)
        effective_timeout = timeout if timeout is not None else getattr(self, "_default_ipc_timeout", 30.0)

        if self._uses_process_isolation():
            op_name = self._resolve_process_op(op_fn)
            if op_name is not None:
                pw = self._get_process_worker()
                try:
                    result = await pw.call(
                        op_name,
                        *op_args,
                        priority=eff_priority,
                        timeout=effective_timeout,
                        **op_kwargs,
                    )
                    self._consecutive_timeouts = 0
                    self._worker_generation = pw.generation
                    if op_name == "_get_terminal_info" and result is not None:
                        self._cached_terminal_info = result
                    return result
                except MT5PreemptedError:
                    self._consecutive_timeouts = pw.consecutive_timeouts
                    self._worker_generation = pw.generation
                    raise
                except TimeoutError:
                    self._last_connected_ok_mono = 0.0
                    self._consecutive_timeouts = pw.consecutive_timeouts
                    self._worker_generation = pw.generation
                    if pw.circuit_open:
                        self._connected = False
                    raise

        loop = asyncio.get_running_loop()
        queue = self._ensure_worker()
        self._queue_counter += 1
        future = loop.create_future()
        work_item = (eff_priority, self._queue_counter, op_fn, op_args, op_kwargs, future)

        try:
            queue.put_nowait(work_item)
        except asyncio.QueueFull:
            raise BrokerConnectionError("MT5 worker queue full (256 items) — terminal IPC may be stalled")

        gen = self._worker_generation
        try:
            result = await asyncio.wait_for(asyncio.shield(future), timeout=effective_timeout)
            self._consecutive_timeouts = 0
            return result
        except asyncio.CancelledError:
            future.cancel()
            raise
        except asyncio.TimeoutError:
            future.cancel()
            self._last_connected_ok_mono = 0.0
            fn_name = getattr(op_fn, "__name__", str(op_fn))
            if self._worker_generation == gen:
                self._consecutive_timeouts += 1
                logger.warning(
                    f"[MT5Client] Operation {fn_name} exceeded timeout {effective_timeout}s "
                    f"(consecutive timeouts: {self._consecutive_timeouts}); future cancelled."
                )
                if self._consecutive_timeouts >= 3:
                    self._reset_worker_pipeline(gen)
            else:
                logger.warning(
                    f"[MT5Client] Operation {fn_name} timed out on superseded worker generation {gen}; future cancelled."
                )
            raise TimeoutError(f"MT5 operation {fn_name} timed out")

    async def _run_in_executor(
        self,
        fn: Any,
        *args: Any,
        priority: Optional[int] = None,
        timeout: Optional[float] = None,
        **kwargs: Any,
    ) -> Any:
        """
        Executes synchronous MT5 calls through the serialized priority queue worker,
        providing serialization across all MT5 COM/IPC calls.
        """
        return await self._run(fn, *args, priority=priority, timeout=timeout, **kwargs)


MT5ConnectionMixin = MT5ConnectionComponent
