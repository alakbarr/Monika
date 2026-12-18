# ==============================================================================
# File: application/orchestrator/entrypoints.py
# ==============================================================================

"""
Main executable entry points, CLI arguments, and single-instance PID locking.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from typing import Any, Optional

from monika.application.agent.startup_checks import run_startup_checks as _delegate_startup_checks
from monika.application.agent.task_registry import (
    get_emergency_exit_code,
    mark_clean_shutdown,
)
from monika.application.orchestrator.agent import TradingAgent
from monika.application.orchestrator.lifecycle import BANNER
from monika.core.platform import configure_event_loop
from monika.domain.ports.persistence_port import PersistencePort
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort


async def init_db() -> None:
    """Initialize configured persistence storage through PersistencePort."""
    from monika.core.container import resolve_port

    await resolve_port("persistence_port", PersistencePort).maintenance.initialize()


async def close_db() -> None:
    """Close configured persistence storage through PersistencePort."""
    from monika.core.container import resolve_port

    await resolve_port("persistence_port", PersistencePort).maintenance.close()


logger = logging.getLogger("TradingAgent.Main")

from monika.core.paths import get_logs_dir

PID_FILE = os.path.join(os.getenv("LOG_DIR", str(get_logs_dir())), "trading_agent.pid")
_EMERGENCY_EXIT_CODE: Optional[int] = None


async def run_startup_checks(settings: dict) -> bool:
    """
    Run all startup health checks.
    P2-3: Validasi bahwa PostgreSQL digunakan (bukan SQLite).
    PostgreSQL is REQUIRED — partial unique indexes behave incorrectly on SQLite.

    Returns:
        True if all critical checks pass, False if agent should abort.
    """
    from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

    db_url = os.getenv("DATABASE_URL", "")
    is_paper = resolve_paper_trading_enabled(settings)
    if "sqlite" in db_url.lower() and not is_paper:
        logger.error(
            "[FAIL] SQLite detected. PostgreSQL is REQUIRED for live trading — partial unique indexes behave incorrectly on SQLite."
        )
        return False
    return await _delegate_startup_checks(settings)


_PID_LOCK_GUARD: Optional[Any] = None


def _release_pid_lock_guard() -> None:
    global _PID_LOCK_GUARD
    guard = _PID_LOCK_GUARD
    _PID_LOCK_GUARD = None
    if guard is not None:
        try:
            guard.__exit__(None, None, None)
        except Exception as exc:
            logger.debug("Advisory PID lock release skipped: %s", exc)


def release_single_instance_lock() -> None:
    """Explicitly release single instance lock file and OS advisory lock."""
    try:
        current_pid = os.getpid()
        should_remove = False
        if os.path.exists(PID_FILE):
            with open(PID_FILE, "r", encoding="utf-8") as f:
                if f.read().strip() == str(current_pid):
                    should_remove = True
            if should_remove and os.path.exists(PID_FILE):
                os.remove(PID_FILE)
    except Exception as exc:
        logger.debug("Stale PID file cleanup skipped: %s", exc)
    finally:
        _release_pid_lock_guard()


def _is_active_monika_python_process(proc: Any, psutil_mod: Any) -> bool:
    """Return True if process is an active Monika Python daemon (guards against recycled PIDs)."""
    if not proc.is_running() or "python" not in proc.name().lower():
        return False
    try:
        cmdline_fn = getattr(proc, "cmdline", None)
        raw_cmdline = cmdline_fn() if callable(cmdline_fn) else None
    except psutil_mod.NoSuchProcess, psutil_mod.ZombieProcess:
        return False
    except psutil_mod.AccessDenied:
        return True
    if isinstance(raw_cmdline, (list, tuple)) and len(raw_cmdline) > 0:
        joined = " ".join(str(part).lower() for part in raw_cmdline)
        return "monika" in joined or "trading_agent" in joined
    return True


def acquire_single_instance_lock() -> bool:
    """
    Ensure only one instance of TradingAgent runs at a time using an atomic OS advisory lock + PID cmdline guard.
    Returns True if lock acquired, False if another instance is actively running.
    """
    global _PID_LOCK_GUARD
    import atexit
    import psutil

    from monika.core.primitives.file_lock import FileLockGuard

    # Release any prior in-process lock guard (supports re-entrant calls in tests)
    _release_pid_lock_guard()

    guard = FileLockGuard(f"{PID_FILE}.lock", timeout=0.0)
    try:
        guard.__enter__()
    except TimeoutError:
        logger.warning("[LOCK] Another TradingAgent instance holds %s.lock. Aborting startup.", PID_FILE)
        return False

    current_pid = os.getpid()
    if os.path.exists(PID_FILE):
        try:
            with open(PID_FILE, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if content:
                    existing_pid = int(content)
                    if existing_pid != current_pid and psutil.pid_exists(existing_pid):
                        try:
                            proc = psutil.Process(existing_pid)
                            if _is_active_monika_python_process(proc, psutil):
                                logger.warning(
                                    f"[LOCK] Another instance of TradingAgent is already running (PID: {existing_pid}). "
                                    f"Aborting startup of PID {current_pid} to prevent port/MT5/Telegram conflicts."
                                )
                                guard.__exit__(None, None, None)
                                return False
                        except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
                            logger.debug("PID %s inspection skipped during lock check: %s", existing_pid, exc)
        except Exception as e:
            logger.debug(f"[LOCK] Error inspecting PID file: {e}")

    try:
        os.makedirs(os.path.dirname(PID_FILE), exist_ok=True)
        with open(PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(current_pid))

        _PID_LOCK_GUARD = guard
        atexit.register(release_single_instance_lock)
        return True
    except Exception as e:
        guard.__exit__(None, None, None)
        logger.error(f"[LOCK] Failed to write PID file (Fail-Closed): {e}")
        return False


def _default_init_process_runtime() -> None:
    from monika.application.bootstrap import bootstrap_runtime
    from monika.core.paths import get_logs_dir
    from monika.core.telemetry.activity_logger import setup_logging

    bootstrap_runtime()
    setup_logging(log_dir=str(get_logs_dir()), level=logging.INFO)


async def _amain() -> None:
    """Async main — parse CLI args, harden process runtime, initialize DB, and launch agent."""
    # Parse CLI flags BEFORE lock/DB init so --help/invalid flags exit cleanly without DB leaks
    parser = argparse.ArgumentParser(description="Monika: Autonomous MT5 Trading Agent")
    parser.add_argument("--dry-run", action="store_true", help="Run in dry-run mode (skip MT5 execution)")
    args, _ = parser.parse_known_args()
    args.action = getattr(args, "action", None) or "execute"

    from monika.application.bootstrap import bootstrap_application, get_registered_interface_overrides
    from monika.core.container import get_runtime_hook
    from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

    init_runtime_fn = get_runtime_hook("init_process_runtime")
    if callable(init_runtime_fn):
        init_runtime_fn()
    else:
        _default_init_process_runtime()

    if not acquire_single_instance_lock():
        sys.exit(75)

    overrides = get_registered_interface_overrides(is_dry_run=bool(args.dry_run))
    if args.dry_run:
        overrides["dry_run"] = True
    container = bootstrap_application(overrides=overrides)
    settings = container.settings

    # Fail closed to dry_run if configured in settings
    effective_dry_run = resolve_paper_trading_enabled(settings, dry_run=args.dry_run)
    container.register("dry_run", effective_dry_run)

    # Configure Gemini Rate Limiter limits from settings
    from monika.core.container import resolve_port

    resolve_port("service_operator_store", ServiceOperatorStorePort).configure_llm_rate_limiters(settings)

    # Init DB (create tables)
    logger.info("Initializing database...")
    await init_db()
    logger.info("Database ready")

    # Startup health checks
    logger.info("Running startup health checks...")
    checks_ok = await run_startup_checks(settings)
    if not checks_ok:
        logger.critical("Critical startup check failed — aborting")
        await close_db()
        sys.exit(1)

    agent = TradingAgent(settings, dry_run=effective_dry_run, container=container)
    try:
        await agent.start()
    finally:
        if not getattr(agent, "_shutdown_completed", False):
            await close_db()


def main() -> None:
    """Synchronous entry point."""
    try:
        # Optimal cross-platform loop factory (ProactorEventLoop/IOCP on Windows, uvloop/epoll on Linux)
        factory_kwargs = configure_event_loop()
        asyncio.run(_amain(), **factory_kwargs)
        emerg_code = get_emergency_exit_code() or _EMERGENCY_EXIT_CODE
        release_single_instance_lock()
        if emerg_code is not None and emerg_code != 0:
            sys.exit(emerg_code)
        mark_clean_shutdown()
        sys.exit(0)
    except KeyboardInterrupt:
        # Already handled by signal handler — this is just a safety net
        release_single_instance_lock()
        mark_clean_shutdown()
        sys.exit(0)
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 0
        release_single_instance_lock()
        if code == 0:
            mark_clean_shutdown()
        sys.exit(code)
    except Exception as e:
        logging.critical(f"Fatal error: {e}", exc_info=True)
        release_single_instance_lock()
        emerg_code = get_emergency_exit_code() or _EMERGENCY_EXIT_CODE
        if emerg_code is not None:
            sys.exit(emerg_code)
        sys.exit(1)


__all__ = [
    "BANNER",
    "PID_FILE",
    "_EMERGENCY_EXIT_CODE",
    "_amain",
    "acquire_single_instance_lock",
    "main",
    "release_single_instance_lock",
    "run_startup_checks",
]
