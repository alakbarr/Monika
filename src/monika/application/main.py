# ==============================================================================
# File: application/main.py
# ==============================================================================

"""
AI Trading Agent — Main Orchestrator Facade
===========================================

Backward-compatible facade for daemon runtime orchestrator, entrypoints, and subsystems.
All implementations have been refactored into `monika.application.orchestrator.*`.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import logging
import os
import signal
import sys
import types
from typing import Any, Optional

# Arm startup watchdog early before heavy application imports (skipped in test runner and child processes)
import multiprocessing

if (
    os.environ.get("MONIKA_ARM_STARTUP_WATCHDOG") == "1"
    and multiprocessing.current_process().name == "MainProcess"
    and not any("--multiprocessing" in arg for arg in sys.argv)
):
    from monika.application.agent.monitors.startup_watchdog import arm_startup_watchdog

    arm_startup_watchdog(timeout_s=180.0)

from monika.core.paths import load_monika_dotenv

# ---------------------------------------------------------------------------
# Environment Variable Security Fence (Phase 6.3)
# Protect host bootstrap variables against project-level .env hijacking
# ---------------------------------------------------------------------------
FORBIDDEN_ENV_OVERRIDES = {"PATH", "PYTHONPATH", "SYSTEMROOT", "COMSPEC"}
_initial_host_env = {k: os.environ[k] for k in FORBIDDEN_ENV_OVERRIDES if k in os.environ}

load_monika_dotenv(
    override=False,
    fallback_paths=(
        os.path.join(os.path.dirname(__file__), "..", ".env"),
        os.path.join(os.path.dirname(__file__), ".env"),
    ),
)

for _fence_key, _fence_val in _initial_host_env.items():
    if os.environ.get(_fence_key) != _fence_val:
        os.environ[_fence_key] = _fence_val

_PROCESS_RUNTIME_INITIALIZED = False


def init_process_runtime(*, log_level: Optional[int] = None) -> None:
    """Explicitly initialize process runtime hardening and logging (never on import)."""
    global _PROCESS_RUNTIME_INITIALIZED
    if _PROCESS_RUNTIME_INITIALIZED:
        return
    from monika.application.bootstrap import bootstrap_runtime
    from monika.core.paths import get_logs_dir
    from monika.core.telemetry.activity_logger import setup_logging

    bootstrap_runtime()
    eff_level = log_level if log_level is not None else logging.INFO
    setup_logging(log_dir=str(get_logs_dir()), level=eff_level)
    _PROCESS_RUNTIME_INITIALIZED = True


def _register_process_runtime_hook() -> None:
    from monika.core.container import register_runtime_hook

    register_runtime_hook("init_process_runtime", lambda: init_process_runtime())


_register_process_runtime_hook()


logger = logging.getLogger("TradingAgent.Main")

# ---------------------------------------------------------------------------
# Common re-exports
# ---------------------------------------------------------------------------
from monika.application.agent.task_registry import (
    CLEAN_SHUTDOWN_FLAG,
    CORE_TRADING_TASKS,
    LONG_RETRY_ERRORS,
    PERMANENT_ERRORS,
    TaskDefinition,
    TaskRegistry,
    _run_with_restart,
    _safe_notify_critical,
    _safe_notify_warning,
    get_emergency_exit_code,
    mark_clean_shutdown,
    set_emergency_exit_code,
)
from monika.core.config.settings import load_all_config, load_settings
from monika.core.telemetry.activity_logger import ActivityLogger


async def init_db() -> None:
    """Initialize database schema via PersistencePort."""
    from monika.core.container import resolve_port
    from monika.domain.ports.persistence_port import PersistencePort

    await resolve_port("persistence_port", PersistencePort).maintenance.initialize()


async def close_db() -> None:
    """Close database engine pools via PersistencePort."""
    from monika.core.container import resolve_port
    from monika.domain.ports.persistence_port import PersistencePort

    await resolve_port("persistence_port", PersistencePort).maintenance.close()


# ---------------------------------------------------------------------------
# Modular orchestrator components
# ---------------------------------------------------------------------------
import monika.application.orchestrator as _orchestrator_pkg
from monika.application.orchestrator import (
    BANNER,
    PID_FILE,
    _EMERGENCY_EXIT_CODE,
    AgentBuilderComponent,
    AgentLifecycleComponent,
    AgentMonitorsComponent,
    AgentRecoveryComponent,
    TradingAgent,
    _amain,
    acquire_single_instance_lock,
    agent as _agent_mod,
    builder as _builder_mod,
    entrypoints as _entrypoints_mod,
    lifecycle as _lifecycle_mod,
    main,
    monitors as _monitors_mod,
    recovery as _recovery_mod,
    release_single_instance_lock,
    run_startup_checks,
)

__all__ = [
    "BANNER",
    "PID_FILE",
    "_EMERGENCY_EXIT_CODE",
    "_amain",
    "_run_with_restart",
    "acquire_single_instance_lock",
    "main",
    "release_single_instance_lock",
    "run_startup_checks",
    "TradingAgent",
    "AgentBuilderComponent",
    "AgentRecoveryComponent",
    "AgentMonitorsComponent",
    "AgentLifecycleComponent",
    "close_db",
    "init_db",
    "load_all_config",
    "load_settings",
    "ActivityLogger",
    "CLEAN_SHUTDOWN_FLAG",
    "CORE_TRADING_TASKS",
    "LONG_RETRY_ERRORS",
    "PERMANENT_ERRORS",
    "init_process_runtime",
    "TaskDefinition",
    "TaskRegistry",
]

if __name__ == "__main__":
    main()
