"""
Startup Watchdog — detects deadlocks during TradingAgent initialization.
Arms early before complex imports and monitors initialization phases.
Dumps all thread tracebacks via faulthandler on timeout and enforces bounded exit.
"""

import faulthandler
import logging
import multiprocessing
import os
import sys
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger("TradingAgent.StartupWatchdog")


class StartupWatchdog:
    """Monitors startup progress with phase leases and faulthandler deadlock diagnostics."""

    def __init__(
        self,
        timeout_seconds: float = 180.0,
        on_deadlock: Optional[Callable[[], None]] = None,
        enforce_exit: Optional[bool] = None,
    ):
        self._timeout = timeout_seconds
        self._deadline = time.time() + timeout_seconds
        self._on_deadlock = on_deadlock
        self._enforce_exit = bool(enforce_exit) if enforce_exit is not None else False
        self._complete = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._current_phase = "initialization"
        self._lock = threading.Lock()

    def start(self, timeout_seconds: Optional[float] = None):
        """Start watchdog thread. Safe to call multiple times (idempotent)."""
        # Only the main trading process should run startup deadlock detection
        if multiprocessing.current_process().name != "MainProcess":
            logger.debug(
                "[StartupWatchdog] Skipped startup watchdog in child process %s",
                multiprocessing.current_process().name,
            )
            return

        if any("--multiprocessing" in arg for arg in sys.argv):
            logger.debug("[StartupWatchdog] Skipped startup watchdog in multiprocessing child process")
            return

        with self._lock:
            if timeout_seconds:
                self._timeout = timeout_seconds
            self._deadline = max(self._deadline, time.time() + self._timeout)
            if self._started:
                return
            self._started = True

        try:
            faulthandler.enable()
        except Exception as exc:
            logger.debug("StartupWatchdog faulthandler enable skipped: %s", exc)

        self._thread = threading.Thread(
            target=self._watch,
            daemon=True,
            name="startup-watchdog",
        )
        self._thread.start()
        logger.info(f"[StartupWatchdog] Armed with {self._timeout:.0f}s timeout")

    def report_progress(self, phase: str, lease_seconds: float = 60.0):
        """Extend timeout lease when entering a known slow startup phase (e.g. migrations, MT5 connect)."""
        with self._lock:
            self._current_phase = phase
            self._deadline = max(self._deadline, time.time() + lease_seconds)
        logger.info(f"[StartupWatchdog] Phase '{phase}': extended lease by {lease_seconds:.0f}s")

    def mark_complete(self):
        """Signal that startup completed successfully and disarm watchdog."""
        self._complete.set()
        logger.info("[StartupWatchdog] Startup completed successfully — watchdog disarmed")

    @property
    def is_complete(self) -> bool:
        return self._complete.is_set()

    @staticmethod
    def _dump_asyncio_tasks_diagnostic():
        """Dump active asyncio tasks and call stacks if an asyncio event loop is running."""
        try:
            import asyncio
            import traceback

            loop = None
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError as exc:
                logger.debug("StartupWatchdog running loop unavailable: %s", exc)

            if loop is None:
                try:
                    loop = asyncio.get_event_loop()
                except RuntimeError as exc:
                    logger.debug("StartupWatchdog default event loop unavailable: %s", exc)

            if loop and loop.is_running():
                tasks = [t for t in asyncio.all_tasks(loop) if not t.done()]
                if tasks:
                    sys.stderr.write(f"\n[CRITICAL FATAL] Active Asyncio Tasks Dump ({len(tasks)} in-flight tasks):\n")
                    for idx, t in enumerate(tasks, 1):
                        name = t.get_name()
                        coro = getattr(t, "get_coro", lambda: None)()
                        sys.stderr.write(f"\n--- Task #{idx}: {name} ({coro}) ---\n")
                        stack = t.get_stack()
                        if stack:
                            traceback.print_stack(stack[-1], file=sys.stderr)
                        else:
                            sys.stderr.write(
                                "  (No active python stack frame available — awaiting external I/O or future)\n"
                            )
                    sys.stderr.flush()
        except Exception as e:
            sys.stderr.write(f"Notice dumping asyncio tasks: {e}\n")

    def _watch(self):
        last_cpu = time.process_time()
        cpu_extensions = 0
        max_cpu_extensions = 3
        cpu_progress_min_s = 1.0
        cpu_extension_s = 60.0

        while not self._complete.is_set():
            now = time.time()
            with self._lock:
                remaining = self._deadline - now

            if remaining <= 0:
                # Check if process is actively computing (e.g. heavy migrations, indicator warmup)
                current_cpu = time.process_time()
                delta_cpu = current_cpu - last_cpu
                if delta_cpu >= cpu_progress_min_s and cpu_extensions < max_cpu_extensions:
                    cpu_extensions += 1
                    last_cpu = current_cpu
                    with self._lock:
                        self._deadline = time.time() + cpu_extension_s
                    logger.info(
                        f"[StartupWatchdog] Active CPU progress detected (+{delta_cpu:.2f}s). "
                        f"Extending phase '{self._current_phase}' lease by {cpu_extension_s:.0f}s "
                        f"(extension {cpu_extensions}/{max_cpu_extensions})"
                    )
                    continue
                break
            # Sleep in short increments to allow early exit
            time.sleep(min(remaining, 1.0))

        if not self._complete.is_set():
            sys.stderr.write(
                f"\n[CRITICAL FATAL] Startup DEADLOCK detected during phase '{self._current_phase}'! "
                f"Dumping all thread tracebacks:\n"
            )
            sys.stderr.flush()
            try:
                faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
            except Exception as exc:
                logger.debug("StartupWatchdog faulthandler dump skipped: %s", exc)
            self._dump_asyncio_tasks_diagnostic()

            if self._enforce_exit:
                # Escort thread ensuring process terminates within 10s even if callbacks hang
                def _escort_kill():
                    time.sleep(10.0)
                    os._exit(75)

                escort = threading.Thread(target=_escort_kill, daemon=True, name="deadlock-escort")
                escort.start()

            if self._on_deadlock is not None:
                try:
                    self._on_deadlock()
                except Exception as e:
                    sys.stderr.write(f"Error in deadlock handler: {e}\n")

            if self._enforce_exit:
                os._exit(75)  # EX_TEMPFAIL — signals transient failure to process supervisor


# Global singleton
global_startup_watchdog = StartupWatchdog()


def arm_startup_watchdog(timeout_s: float = 180.0):
    """Early bootstrap hook to arm watchdog before application imports."""
    if os.environ.get("MONIKA_ARM_STARTUP_WATCHDOG") != "1":
        return
    if multiprocessing.current_process().name != "MainProcess":
        return
    if any("--multiprocessing" in arg for arg in sys.argv):
        return
    global_startup_watchdog.start(timeout_seconds=timeout_s)


import asyncio
import inspect


async def verify_broker_ping(client, timeout: float = 8.0) -> bool:
    """Verify broker connection and terminal responsiveness."""
    if not client:
        return False
    try:
        if hasattr(client, "is_connected") and inspect.iscoroutinefunction(client.is_connected):
            connected = await asyncio.wait_for(client.is_connected(), timeout=timeout)
            if not connected:
                return False
        if hasattr(client, "get_account_info"):
            fn = client.get_account_info
            res = await asyncio.wait_for(fn(), timeout=timeout) if inspect.iscoroutinefunction(fn) else fn()
            return bool(res)
        return True
    except Exception as e:
        logger.warning(f"[StartupWatchdog] Broker ping check failed: {e}")
        return False


async def verify_data_feed_freshness(
    client,
    symbols: list,
    max_stale_sec: float = 600.0,
    *,
    market_hours_aware: bool = False,
) -> dict:
    """Verify that market data feeds are active and returning valid quotes."""
    from datetime import datetime, timezone
    import math

    results = {}
    if not client or not symbols:
        return results

    now = time.time()
    now_dt = datetime.fromtimestamp(now, tz=timezone.utc)
    forex_closed = False
    if market_hours_aware:
        from monika.application.validation.data_validator import is_crypto_symbol, is_forex_market_closed

        forex_closed = is_forex_market_closed(now_dt)
    for sym in symbols[:5]:
        try:
            if hasattr(client, "get_current_price"):
                fn = client.get_current_price
                quote = await asyncio.wait_for(fn(sym), timeout=5.0) if inspect.iscoroutinefunction(fn) else fn(sym)
                if quote and isinstance(quote, dict):
                    ask = float(quote.get("ask") or 0.0)
                    bid = float(quote.get("bid") or 0.0)
                    raw_time = quote.get("time")
                    if isinstance(raw_time, datetime):
                        q_dt = (
                            raw_time.replace(tzinfo=timezone.utc)
                            if raw_time.tzinfo is None
                            else raw_time.astimezone(timezone.utc)
                        )
                        quote_ts = q_dt.timestamp()
                    elif (
                        isinstance(raw_time, (int, float))
                        and not isinstance(raw_time, bool)
                        and math.isfinite(float(raw_time))
                        and float(raw_time) > 0.0
                    ):
                        quote_ts = float(raw_time)
                    else:
                        quote_ts = float(quote.get("fetched_at") or now)
                    eff_max_stale = max_stale_sec
                    if market_hours_aware and forex_closed:
                        from monika.application.validation.data_validator import is_crypto_symbol

                        if not is_crypto_symbol(str(sym)):
                            eff_max_stale = max(max_stale_sec, 68 * 3600.0)
                    is_fresh = (ask > 0 and bid > 0) and ((now - quote_ts) < eff_max_stale)
                    results[sym] = is_fresh
                else:
                    results[sym] = False
            else:
                results[sym] = True
        except Exception as e:
            logger.debug(f"[StartupWatchdog] Feed check for {sym} failed: {e}")
            results[sym] = False
    return results


async def run_cold_start_preflight(agent, max_wait_sec: float = 30.0) -> dict:
    """
    PR-22: Cold-Start Pre-Flight Verification before enabling schedulers.
    Runs broker ping, position reconciliation, and data feed freshness checks.
    """
    summary = {
        "broker_ping": False,
        "positions_reconciled": False,
        "feed_freshness": {},
        "ready": False,
    }

    watchdog = global_startup_watchdog

    # 1. Broker Ping
    watchdog.report_progress("broker_ping", lease_seconds=20.0)
    broker_client = getattr(agent, "mt5_client", None)
    if not broker_client and hasattr(agent, "execution_service") and agent.execution_service:
        broker_client = getattr(agent.execution_service, "mt5", None)

    is_alive = await verify_broker_ping(broker_client)
    summary["broker_ping"] = is_alive or agent.dry_run

    from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

    is_paper = resolve_paper_trading_enabled(
        getattr(agent, "settings", None) or {},
        dry_run=bool(getattr(agent, "dry_run", False)),
    )
    if not is_alive and not agent.dry_run and is_paper:
        summary["degraded_paper_mode"] = True
        summary["ready"] = True
        agent._mt5_degraded = True
        logger.warning("[StartupWatchdog] MT5 offline in paper mode; entering degraded standby awaiting reconnect.")
        watchdog.report_progress("schedulers_arming", lease_seconds=30.0)
        return summary

    # 2. Position & PendingAction Boot Reconciliation
    watchdog.report_progress("position_reconciliation", lease_seconds=30.0)
    try:
        if agent.execution_service:
            await agent.execution_service.sync_positions()
            if hasattr(agent.execution_service, "reconcile_inflight_orders"):
                await agent.execution_service.reconcile_inflight_orders(cold_boot=True)
        pam = getattr(broker_client, "pending_action_manager", None)
        if pam is not None and hasattr(pam, "reconcile_at_boot"):
            active_broker = getattr(getattr(agent, "execution_service", None), "broker_adapter", None) or broker_client
            boot_results = await pam.reconcile_at_boot(active_broker)
            if any(r.get("status") in ("RECONCILED_AMBIGUOUS", "RECONCILED_UNCONFIRMED") for r in boot_results) or (
                hasattr(pam, "has_ambiguous_actions") and pam.has_ambiguous_actions()
            ):
                eg = getattr(getattr(agent, "execution_service", None), "effect_gate", None)
                if eg is not None and hasattr(eg, "require_reconciliation"):
                    eg.require_reconciliation("Unconfirmed/ambiguous pending order markers detected at cold-start")
        summary["positions_reconciled"] = True
    except Exception as e:
        logger.warning(f"[StartupWatchdog] Position reconciliation non-fatal: {e}")
        summary["positions_reconciled"] = agent.dry_run

    # 3. Data Feed Freshness
    watchdog.report_progress("data_feed_freshness", lease_seconds=20.0)
    universe = agent.settings.get("trading", {}).get("asset_universe", ["EURUSD", "USDJPY", "XAUUSD"])
    feeds = await verify_data_feed_freshness(broker_client, universe, market_hours_aware=True)
    summary["feed_freshness"] = feeds

    # Determine readiness
    summary["ready"] = summary["broker_ping"] and summary["positions_reconciled"]
    watchdog.report_progress("schedulers_arming", lease_seconds=30.0)
    return summary
