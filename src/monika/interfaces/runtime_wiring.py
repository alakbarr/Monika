"""Interface-layer composition wiring for Telegram, Gateway, and Dashboard ports."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict

from fastapi import FastAPI

from monika.application.services.onboarding_service import OnboardingService
from monika.application.services.webhook_signal_service import WebhookSignalService
from monika.core.container import get_container
from monika.interfaces.dashboard.api import app as dashboard_app
from monika.interfaces.dashboard.api import run_dashboard_async, set_dashboard_dependencies
from monika.interfaces.dashboard.api_gateway_adapter import InterfacesMonikaApiGatewayAdapter
from monika.interfaces.dashboard.ui_bridge_adapter import InterfacesUiBridgeAdapter
from monika.interfaces.gateway.api_server import gateway_router
from monika.interfaces.gateway.webhook_ingress import get_webhook_router
from monika.interfaces.telegram.bot import TelegramBot

logger = logging.getLogger("TradingAgent.Interfaces.RuntimeWiring")


def assemble_unified_dashboard_app() -> FastAPI:
    """Mount gateway routes and wire WebhookSignalService onto the Dashboard FastAPI app (idempotent)."""
    already_mounted = any(
        getattr(r, "original_router", None) is gateway_router or getattr(r, "path", None) == "/v1/chat/completions"
        for r in dashboard_app.routes
    )
    if not already_mounted:
        dashboard_app.include_router(gateway_router)
        dashboard_app.openapi_schema = None
        # Keep SPA catch-all route last so GET gateway routes (/health, /v1/models) match first.
        catch_all = [r for r in dashboard_app.router.routes if getattr(r, "path", None) == "/{full_path:path}"]
        if catch_all:
            dashboard_app.router.routes[:] = [
                r for r in dashboard_app.router.routes if getattr(r, "path", None) != "/{full_path:path}"
            ] + catch_all

    try:
        WebhookSignalService().register_with_router(get_webhook_router())
    except Exception as wh_err:
        logger.warning(f"[RuntimeWiring] WebhookSignalService wiring skipped: {wh_err}")

    container = get_container()
    container.set_port("monika_api_gateway_port", InterfacesMonikaApiGatewayAdapter(dashboard_app))
    container.set_port("ui_bridge_port", InterfacesUiBridgeAdapter())
    return dashboard_app


def build_interface_overrides(*, is_dry_run: bool) -> Dict[str, Any]:
    """Build ServiceContainer overrides wiring presentation interfaces into the orchestrator."""

    def _telegram_bot_factory(*, settings: dict, execution_service: Any, cycle_scheduler: Any) -> Any:
        return TelegramBot(
            settings=settings,
            execution_service=execution_service,
            cycle_scheduler=cycle_scheduler,
        )

    async def _dashboard_runner(agent: Any) -> None:
        from monika.core.container import ServiceContainer, get_container as get_global_container

        assemble_unified_dashboard_app()
        recovery_tasks: set[asyncio.Task[Any]] = set()

        async def _nonblocking_recovery() -> None:
            try:
                await OnboardingService.run_dashboard_startup_recovery()
            except asyncio.CancelledError:
                raise
            except Exception as rec_err:
                logger.warning(f"[RuntimeWiring] Startup recovery notice (non-fatal): {rec_err}")

        recovery_task = asyncio.create_task(_nonblocking_recovery(), name="runtime_wiring_startup_recovery")
        recovery_tasks.add(recovery_task)
        recovery_task.add_done_callback(recovery_tasks.discard)
        try:
            agent_container = getattr(agent, "container", None)
            if not isinstance(agent_container, ServiceContainer):
                agent_container = get_global_container()
            dashboard_app.state.container = agent_container
            rg = getattr(agent.execution_service, "risk_gate", None)
            reloader = getattr(agent, "risk_parameter_reloader", None)
            set_dashboard_dependencies(
                container=agent_container,
                cycle_scheduler=agent.cycle_scheduler,
                execution_service=agent.execution_service,
                mt5_client=agent.mt5_client,
                settings=agent.settings,
                agent=agent,
                risk_gate=rg,
                risk_parameter_reloader=reloader,
                position_guardian=getattr(agent, "position_guardian", None),
                macro_brief_scheduler=getattr(agent, "macro_brief_scheduler", None),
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
        finally:
            if not recovery_task.done():
                recovery_task.cancel()
            await asyncio.gather(recovery_task, return_exceptions=True)

    return {
        "dry_run": is_dry_run,
        "telegram_bot_factory": _telegram_bot_factory,
        "dashboard_runner": _dashboard_runner,
    }


try:
    from monika.application.bootstrap import register_interface_overrides_builder

    register_interface_overrides_builder(build_interface_overrides)
except Exception as _reg_err:
    logger.debug("Interface overrides registration skipped: %s", _reg_err)
