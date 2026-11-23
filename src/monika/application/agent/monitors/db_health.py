"""
File: src/monika/application/agent/monitors/db_health.py
Database connection pool health monitoring.
"""

import asyncio
import logging
from typing import Any

logger = logging.getLogger("TradingAgent.DBHealth")


async def run_db_health_check(agent: Any) -> None:
    """Monitor Database connection pool health."""
    from monika.application.bootstrap import resolve_port
    from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort
    from monika.domain.ports.notification_port import NotificationPort

    while not agent.shutdown_event.is_set():
        try:
            await resolve_port("agent_runtime_store", AgentRuntimeStorePort).ping_database()
        except Exception as e:
            logger.error(f"Database health check failed: {e}")
            try:
                await resolve_port("notification_port", NotificationPort).send_critical(
                    f"[DARURAT] <b>CRITICAL: Database Health Check Failed!</b>\n"
                    f"PostgreSQL connection pool query <code>SELECT 1</code> error:\n"
                    f"<code>{e}</code>\n"
                    f"Trading operations may fail."
                )
            except Exception as notify_err:
                logger.debug(f"Failed to send DB health check alert: {notify_err}")

        try:
            await asyncio.wait_for(agent.shutdown_event.wait(), timeout=300)
        except asyncio.TimeoutError:
            logging.getLogger("monika.suppressed").debug("suppressed")
