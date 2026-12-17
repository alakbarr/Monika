# ==============================================================================
# File: infrastructure/mcp/mcp_death_supervisor.py
# ==============================================================================

"""
Zero-Polling Orphan Process Supervisor for MCP Server Subprocesses.
Ensures external MCP servers are cleanly terminated when Monika shuts down
or receives SIGINT/SIGTERM without deadlocking signal handlers.
"""

from __future__ import annotations

import atexit
import logging
import os
import signal
import subprocess
import sys
import threading
from typing import Any, Set

logger = logging.getLogger("TradingAgent.MCP.DeathSupervisor")


class McpDeathSupervisor:
    """
    Tracks and guarantees termination of MCP child processes to prevent orphaned daemons.
    """

    _lock: threading.Lock = threading.Lock()
    _tracked_pids: Set[int] = set()
    _installed: bool = False
    _previous_sigint: Any = None
    _previous_sigterm: Any = None

    @classmethod
    def register_process(cls, pid: int) -> None:
        """Registers a child PID for automatic termination on exit."""
        if not pid or pid <= 0:
            return
        with cls._lock:
            cls._install_hooks_if_needed()
            cls._tracked_pids.add(int(pid))
        logger.debug(f"[McpDeathSupervisor] Registered PID {pid} for orphan protection.")

    @classmethod
    def unregister_process(cls, pid: int) -> None:
        """Unregisters a cleanly stopped process."""
        with cls._lock:
            cls._tracked_pids.discard(int(pid))

    @classmethod
    def _install_hooks_if_needed(cls) -> None:
        """Installs atexit and signal handlers once (caller holds _lock)."""
        if cls._installed:
            return
        cls._installed = True
        atexit.register(cls.kill_all_orphans)

        if threading.current_thread() is not threading.main_thread():
            return

        try:
            cls._previous_sigint = signal.getsignal(signal.SIGINT)
            if cls._previous_sigint is not signal.SIG_IGN:
                signal.signal(signal.SIGINT, cls._signal_handler)
        except (ValueError, AttributeError) as exc:
            logger.debug("[McpDeathSupervisor] SIGINT hook registration skipped: %s", exc)

        try:
            cls._previous_sigterm = signal.getsignal(signal.SIGTERM)
            if cls._previous_sigterm is not signal.SIG_IGN:
                signal.signal(signal.SIGTERM, cls._signal_handler)
        except (ValueError, AttributeError) as exc:
            logger.debug("[McpDeathSupervisor] SIGTERM hook registration skipped: %s", exc)

    @classmethod
    def _terminate_pid_nosync(cls, pid: int) -> None:
        """Best-effort lock-free/logger-free PID termination safe inside POSIX signal handlers."""
        try:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    timeout=2.0,
                    check=False,
                )
            else:
                sig_kill = getattr(signal, "SIGKILL", signal.SIGTERM)
                os.kill(pid, sig_kill)
        except Exception as exc:
            logger.debug("[McpDeathSupervisor] Process kill skipped for pid %s: %s", pid, exc)

    @classmethod
    def _signal_handler(cls, signum: int, frame: Any) -> None:
        """Lock-free, logger-free signal handler chaining cleanly to previous disposition."""
        # Lock-free atomic snapshot via list() on CPython set without acquiring cls._lock
        pids = list(cls._tracked_pids)
        cls._tracked_pids.clear()
        for pid in pids:
            cls._terminate_pid_nosync(pid)

        prev = cls._previous_sigint if signum == signal.SIGINT else cls._previous_sigterm
        if prev is signal.SIG_IGN:
            return
        if callable(prev):
            prev(signum, frame)
            return
        if prev == signal.SIG_DFL:
            try:
                signal.signal(signum, signal.SIG_DFL)
            except Exception as exc:
                logger.debug("[McpDeathSupervisor] Restoring SIG_DFL failed: %s", exc)
            if sys.platform != "win32":
                os.kill(os.getpid(), signum)
                return
        raise SystemExit(128 + signum)

    @classmethod
    def kill_all_orphans(cls) -> None:
        """Kills all registered child processes immediately."""
        with cls._lock:
            pids = list(cls._tracked_pids)
            cls._tracked_pids.clear()
        for pid in pids:
            cls._terminate_pid_nosync(pid)
            logger.debug(f"[McpDeathSupervisor] Cleaned up child PID {pid}")
