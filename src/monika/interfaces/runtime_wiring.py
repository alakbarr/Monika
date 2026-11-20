"""Interface-layer composition wiring for Telegram and Dashboard ports."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict

from monika.interfaces.dashboard.api import run_dashboard_async, set_dashboard_dependencies
from monika.interfaces.telegram.bot import TelegramBot

logger = logging.getLogger("TradingAgent.Interfaces.RuntimeWiring")


def build_interface_overrides(*, is_dry_run: bool) -> Dict[str, Any]:
    """Build ServiceContainer overrides wiring presentation interfaces into the orchestrator."""

    def _telegram_bot_factory(*, settings: dict, execution_service: Any, cycle_scheduler: Any) -> Any:
        return TelegramBot(
            settings=settings,
            execution_service=execution_service,
            cycle_scheduler=cycle_scheduler,
        )

    async def _dashboard_runner(agent: Any) -> None:
        rg = getattr(agent.execution_service, "risk_gate", None)
        reloader = getattr(agent, "risk_parameter_reloader", None)
        set_dashboard_dependencies(
            cycle_scheduler=agent.cycle_scheduler,
            execution_service=agent.execution_service,
            mt5_client=agent.mt5_client,
            settings=agent.settings,
            agent=agent,
            risk_gate=rg,
            risk_parameter_reloader=reloader,
            position_guardian=getattr(agent, "position_guardian", None),
        )
        host = os.getenv("DASHBOARD_HOST", "127.0.0.1")
        port = int(os.getenv("DASHBOARD_PORT", 8000))
        logger.info(f"Dashboard API starting on http://{host}:{port}")
        while not agent.shutdown_event.is_set():
            try:
                await run_dashboard_async(port=port, shutdown_event=agent.shutdown_event)
                if agent.shutdown_event.is_set():
                    break
                await asyncio.sleep(2)
            except (Exception, SystemExit) as e:
                if agent.shutdown_event.is_set():
                    break
                logger.warning(f"Dashboard API server error on port {port}: {e}. Retrying in 5s...")
                await asyncio.sleep(5)

    return {
        "dry_run": is_dry_run,
        "telegram_bot_factory": _telegram_bot_factory,
        "dashboard_runner": _dashboard_runner,
    }
