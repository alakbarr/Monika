# ==============================================================================
# File: application/orchestrator/_executive_wiring.py
# ==============================================================================

"""
Startup & Shutdown Wiring for Monika's Always-On Autonomous Executive Stack.

Coordinates lifecycle ordering safely:
1. `AgentMemoryService.warm_cache()` (ensures permanent coaching rules are hot from Cycle #1)
2. `RoleActivityBridge` (Layer-A universal 47-role telemetry)
3. `ExecutiveFeedbackEvaluator` (closed-loop coaching & remediation)
4. `AutonomousSelfHealingEngine` & `ExecutiveReportingService`
5. `AutonomousExecutiveDaemon` (single-leader 30s supervision loop)
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from monika.application.orchestrator.autonomous_executive_daemon import AutonomousExecutiveDaemon
from monika.application.orchestrator.autonomous_self_healing import AutonomousSelfHealingEngine
from monika.application.orchestrator.executive_reporting_service import ExecutiveReportingService
from monika.application.services.agent_memory_service import AgentMemoryService
from monika.application.services.executive_feedback_evaluator import get_executive_feedback_evaluator
from monika.application.services.role_activity_bridge import get_role_activity_bridge
from monika.core.container import get_container

logger = logging.getLogger("TradingAgent.Orchestrator.ExecutiveWiring")

_STATE_LOCK = threading.Lock()
_REPORTING_INSTANCE: Optional[ExecutiveReportingService] = None
_HEALING_INSTANCE: Optional[AutonomousSelfHealingEngine] = None
_DAEMON_INSTANCE: Optional[AutonomousExecutiveDaemon] = None


def get_executive_reporting_service() -> ExecutiveReportingService:
    """Return shared ExecutiveReportingService SSOT instance."""
    global _REPORTING_INSTANCE
    with _STATE_LOCK:
        if _REPORTING_INSTANCE is None:
            _REPORTING_INSTANCE = ExecutiveReportingService()
        return _REPORTING_INSTANCE


def get_self_healing_engine() -> AutonomousSelfHealingEngine:
    """Return shared AutonomousSelfHealingEngine SSOT instance."""
    global _HEALING_INSTANCE
    reporting = get_executive_reporting_service()
    with _STATE_LOCK:
        if _HEALING_INSTANCE is None:
            _HEALING_INSTANCE = AutonomousSelfHealingEngine(reporting=reporting)
        return _HEALING_INSTANCE


def get_autonomous_daemon() -> AutonomousExecutiveDaemon:
    """Return shared AutonomousExecutiveDaemon SSOT instance."""
    global _DAEMON_INSTANCE
    reporting = get_executive_reporting_service()
    healing = get_self_healing_engine()
    with _STATE_LOCK:
        if _DAEMON_INSTANCE is None:
            _DAEMON_INSTANCE = AutonomousExecutiveDaemon(reporting=reporting, self_healing=healing)
        return _DAEMON_INSTANCE


def reset_executive_wiring_singletons() -> None:
    """Reset shared executive singletons cleanly between isolated tests."""
    global _REPORTING_INSTANCE, _HEALING_INSTANCE, _DAEMON_INSTANCE
    with _STATE_LOCK:
        _REPORTING_INSTANCE = None
        _HEALING_INSTANCE = None
        _DAEMON_INSTANCE = None


async def start_executive_orchestration(
    orchestrator: Any,
    *,
    launch_task: Optional[Callable[..., Any]] = None,
) -> None:
    """Warm coaching cache and boot Monika's autonomous executive stack."""
    settings = getattr(orchestrator, "settings", None)
    cfg = settings if isinstance(settings, dict) else {}
    raw_orch_cfg = cfg.get("autonomous_orchestrator")
    orch_cfg: dict[str, Any] = raw_orch_cfg if isinstance(raw_orch_cfg, dict) else {}
    if not bool(orch_cfg.get("enabled", True)):
        return

    if get_container().has("agent_memory_store"):
        try:
            warmed = await AgentMemoryService.warm_cache()
            logger.info("[ExecutiveWiring] Warmed %d agent memory coaching note(s) on boot.", warmed)
        except Exception as exc:
            logger.debug("[ExecutiveWiring] AgentMemoryService.warm_cache skipped: %s", exc)

    reporting = get_executive_reporting_service()
    reporting.configure(settings=cfg)
    healing = get_self_healing_engine()
    healing.configure(settings=cfg)
    healing.start()

    bridge = get_role_activity_bridge()
    bridge._flush_interval = max(0.05, float(orch_cfg.get("role_activity_flush_seconds", 15) or 15))
    bridge.start()

    evaluator = get_executive_feedback_evaluator()
    evaluator._settings = dict(cfg)
    evaluator._sample_every = max(1, int(orch_cfg.get("feedback_audit_sample_every", 5) or 5))
    evaluator._max_revision_loops = max(0, int(orch_cfg.get("max_revision_loops", 2) or 2))
    if bool(orch_cfg.get("feedback_evaluator_enabled", True)):
        evaluator.start()

    daemon = get_autonomous_daemon()
    daemon.configure(settings=cfg)
    orchestrator.executive_daemon = daemon
    orchestrator.executive_reporting = reporting
    orchestrator.self_healing_engine = healing

    if callable(launch_task):
        launch_task("AutonomousExecutiveDaemon", daemon.run_forever, "autonomous_executive_daemon")


async def stop_executive_orchestration(orchestrator: Any = None) -> None:
    """Flush room activity telemetry, release leader lease, and stop executive workers."""
    daemon = getattr(orchestrator, "executive_daemon", None) or _DAEMON_INSTANCE
    if daemon is not None:
        await daemon.stop()
    get_self_healing_engine().stop()
    get_executive_feedback_evaluator().stop()
    await get_role_activity_bridge().stop()


__all__ = [
    "get_autonomous_daemon",
    "get_executive_reporting_service",
    "get_self_healing_engine",
    "reset_executive_wiring_singletons",
    "start_executive_orchestration",
    "stop_executive_orchestration",
]
