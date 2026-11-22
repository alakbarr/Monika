# ==============================================================================
# File: services/system_status_service.py
# ==============================================================================

"""
System Status Application Service.
Provides unified health checks, component availability, and plugin telemetry
for CLI, Telegram Bot, and Dashboard.
"""

import logging
from typing import Any, Dict, List, Optional

from monika.application.agent.estop import is_estop_active
from monika.application.plugins.engine.engine import PluginEngine
from monika.core.container import ServiceContainer, get_container
from monika.core.paths import get_data_dir

logger = logging.getLogger("TradingAgent.Services.SystemStatus")


class SystemStatusService:
    """Consolidates system observability and component state queries."""

    @staticmethod
    def _evaluate_health_snapshot(
        container: Optional[ServiceContainer] = None,
        engine: Optional[PluginEngine] = None,
        *,
        db_ok: Optional[bool] = None,
    ) -> Dict[str, Any]:
        c = container or get_container()
        pe = engine or PluginEngine.get_instance()

        mt5_client = c.get("mt5_client")
        broker_adapter = c.get("broker_adapter")
        mt5_connected = bool(
            (getattr(mt5_client, "connected", False) if mt5_client else False)
            or (getattr(broker_adapter, "connected", False) if broker_adapter else False)
        )

        execution_service = c.get("execution_service")
        paper_mode = getattr(execution_service, "paper_trading", True) if execution_service else True

        def _is_true_flag(val: Any) -> bool:
            return val is True or (isinstance(val, str) and val.strip().lower() in ("true", "1", "yes"))

        risk_gate = c.get("risk_gate") or (getattr(execution_service, "risk_gate", None) if execution_service else None)
        risk_paused = _is_true_flag(getattr(risk_gate, "trading_paused", False)) if risk_gate else False
        ks_cb = getattr(risk_gate, "_kill_switch_callback", None) if risk_gate else None
        disk_kill = (get_data_dir() / "kill_switch.flag").exists()
        kill_switch_active = bool(is_estop_active() or disk_kill or (callable(ks_cb) and _is_true_flag(ks_cb())))

        effect_gate = c.get("effect_gate") or (
            getattr(execution_service, "effect_gate", None) if execution_service else None
        )
        effect_blocked = bool(
            effect_gate is not None
            and (
                _is_true_flag(getattr(effect_gate, "is_aborted", False))
                or _is_true_flag(getattr(effect_gate, "needs_reconciliation", False))
            )
        )

        plugins_count = len(pe.registry) if pe else 0
        plugins_running = len([p for p in pe.ordered_plugins if p.status == "RUNNING"]) if pe else 0
        plugins_error = (
            len([p for p in pe.ordered_plugins if getattr(p, "status", "") in ("ERROR", "FAILED")]) if pe else 0
        )

        if db_ok is None:
            db_flag = c.get("database_healthy")
            db_ok = bool(db_flag) if db_flag is not None else True

        broker_ready = mt5_connected if not paper_mode else True
        is_healthy = (
            broker_ready
            and db_ok
            and not kill_switch_active
            and not risk_paused
            and not effect_blocked
            and plugins_error == 0
        )

        return {
            "status": "HEALTHY" if is_healthy else "DEGRADED",
            "broker": {
                "type": "paper" if paper_mode else "mt5_live",
                "connected": mt5_connected,
            },
            "database": {
                "healthy": db_ok,
            },
            "safety": {
                "kill_switch_active": kill_switch_active,
                "risk_paused": risk_paused,
                "effect_gate_blocked": effect_blocked,
            },
            "plugins": {
                "total": plugins_count,
                "running": plugins_running,
                "errors": plugins_error,
            },
            "environment": {
                "paper_trading": paper_mode,
            },
        }

    @staticmethod
    def get_system_health(
        container: Optional[ServiceContainer] = None,
        engine: Optional[PluginEngine] = None,
    ) -> Dict[str, Any]:
        """Aggregate health across container services, safety latches, DB state, and plugins."""
        return SystemStatusService._evaluate_health_snapshot(container=container, engine=engine)

    @staticmethod
    async def get_system_health_async(
        container: Optional[ServiceContainer] = None,
        engine: Optional[PluginEngine] = None,
        session: Any = None,
    ) -> Dict[str, Any]:
        """Async health check performing a real DB connectivity probe before reporting status."""
        db_ok = True
        try:
            from sqlalchemy import text

            if session is not None:
                await session.execute(text("SELECT 1"))
            else:
                from monika.infrastructure.database.db import _session_factory, get_session

                if _session_factory is not None:
                    async with get_session() as db_sess:
                        await db_sess.execute(text("SELECT 1"))
        except Exception as db_err:
            logger.warning("[SystemStatusService] DB probe failed (DEGRADED): %s", db_err)
            db_ok = False
        return SystemStatusService._evaluate_health_snapshot(container=container, engine=engine, db_ok=db_ok)

    @staticmethod
    def get_plugin_summary(engine: Optional[PluginEngine] = None) -> List[Dict[str, Any]]:
        """Return a structured summary of all registered plugins."""
        pe = engine or PluginEngine.get_instance()
        if not pe:
            return []

        summary = []
        for p in pe.ordered_plugins:
            summary.append(
                {
                    "id": p.metadata.id,
                    "name": p.metadata.name,
                    "version": p.metadata.version,
                    "category": getattr(p.metadata.category, "value", str(p.metadata.category)),
                    "enabled": p.is_enabled,
                    "status": getattr(p, "status", "UNKNOWN"),
                    "is_core": p.metadata.is_core,
                }
            )
        return summary
