# ==============================================================================
# File: interfaces/dashboard/routes/trading_endpoints/actions.py
# Description: Operator commands, kill switches, cycle triggers, and trade approvals
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from monika.application.services.dashboard_query_service import DashboardQueryService
from monika.application.services.dashboard_trading_service import DashboardTradingService
from monika.application.services.onboarding_service import OnboardingService
from monika.application.services.risk_control_service import RiskControlService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    SteerRequest,
    TriggerCycleRequest,
    broadcast_live_event,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.schemas import TradingActionResponse

logger = logging.getLogger("TradingAgent.DashboardAPI.Trading.Actions")
_background_tasks: set[asyncio.Task[Any]] = set()

actions_router = APIRouter()


@actions_router.post("/api/v1/actions/trigger-cycle", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.OPERATOR)
async def action_trigger_cycle(
    request: Request,
    body: Optional[TriggerCycleRequest] = None,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Trigger the LangGraph analysis cycle immediately with optional symbol and context guidance."""
    body = body or TriggerCycleRequest()
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    cycle_sched = resolve_container_dependency(eff_container, "cycle_scheduler", get_dashboard_dependency)
    if not cycle_sched:
        return JSONResponse(
            status_code=503, content={"status": "error", "message": "CycleScheduler is not initialized or registered."}
        )

    if hasattr(cycle_sched, "_cycle_lock") and cycle_sched._cycle_lock.locked():
        return JSONResponse(
            status_code=409,
            content={"status": "skipped", "message": "An analysis cycle is already actively executing."},
        )

    if body.symbol or body.context:
        try:
            await DashboardTradingService.record_tactical_directive(
                title="Manual Cycle Directive",
                summary=f"Focus cycle on {body.symbol or 'ALL'}. Context: {body.context or body.reason}",
                target_cycle="next_cycle_only",
                affected_symbols=body.symbol or "ALL",
            )
        except Exception as e:
            logger.warning(f"Failed to record tactical directive for trigger-cycle: {e}")

    task = asyncio.create_task(cycle_sched.run_once(forced=body.forced))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)

    await DashboardQueryService.record_activity(
        category="system",
        description=f"Analysis cycle manually triggered via Dashboard ({body.reason}, symbol={body.symbol})",
        actor="dashboard",
    )

    await broadcast_live_event(
        "cycle_triggered",
        {
            "triggered_at": datetime.now(timezone.utc).isoformat(),
            "forced": body.forced,
            "reason": body.reason,
            "symbol": body.symbol,
        },
    )

    return {
        "status": "triggered",
        "message": "Analysis cycle dispatched successfully.",
        "triggered_at": datetime.now(timezone.utc).isoformat(),
        "forced": body.forced,
        "symbol": body.symbol,
    }


@actions_router.post("/api/v1/actions/steer", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.OPERATOR)
async def action_steer(body: SteerRequest, request: Request):
    """Inject operator steering instruction / directive into active or next cycle."""
    symbols_str = ",".join(body.symbols) if body.symbols else "ALL"
    try:
        now = await DashboardTradingService.record_tactical_directive(
            title="Operator Steer Directive",
            summary=body.message,
            target_cycle="next_cycle_only" if body.mode == "follow_up" else "continuous",
            affected_symbols=symbols_str,
            activity_category="analysis",
            activity_description=f"Operator steer injected ({body.mode}): {body.message[:150]}",
            activity_actor="operator",
        )
    except Exception as e:
        err_id = uuid.uuid4().hex[:8]
        logger.error(f"Failed to persist operator steer directive [ErrorID: {err_id}]: {e}")
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": f"Failed to persist steer directive (error_id={err_id})"},
        )

    await broadcast_live_event(
        "steer_injected",
        {
            "message": body.message,
            "mode": body.mode,
            "symbols": body.symbols,
            "injected_at": now.isoformat(),
        },
    )

    return {
        "status": "steered",
        "message": "Steer directive successfully recorded and broadcasted.",
        "mode": body.mode,
        "injected_at": now.isoformat(),
    }


@actions_router.post("/api/v1/actions/kill-symbol/{symbol}", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.ADMIN)
async def action_kill_symbol(
    symbol: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Emergency close all open positions for a single currency/symbol."""
    sym = symbol.strip().upper().replace("/", "")
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    exec_svc = resolve_container_dependency(eff_container, "execution_service", get_dashboard_dependency)
    emergency = resolve_container_dependency(eff_container, "emergency_manager", get_dashboard_dependency) or exec_svc

    if emergency and hasattr(emergency, "close_positions_batch"):
        res = await emergency.close_positions_batch(
            symbol=sym,
            requested_by="dashboard_kill_symbol",
            reason=f"Emergency liquidation for symbol {sym}",
        )
    else:
        raise HTTPException(
            status_code=503,
            detail=f"Execution service unavailable. Cannot verify broker liquidation for symbol {sym}; positions remain open on broker.",
        )

    await broadcast_live_event(
        "symbol_liquidated",
        {
            "symbol": sym,
            "result": res,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )

    return {"status": "success", "symbol": sym, "result": res}


@actions_router.post("/api/v1/actions/emergency-kill", response_model=TradingActionResponse, tags=["Actions"])
@actions_router.post("/api/v1/kill", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.ADMIN, allow_safe_mode_override=True)
async def action_emergency_kill(request: Request, container: ServiceContainer = _CONTAINER_DEP):
    """Latch ESTOP, disk kill_switch.flag, and DB state FIRST (<10ms), then trigger broker liquidation."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    exec_svc = resolve_container_dependency(eff_container, "execution_service", get_dashboard_dependency)
    guardian = resolve_container_dependency(eff_container, "position_guardian", get_dashboard_dependency)

    outcome = await RiskControlService.emergency_kill(
        reason="Dashboard emergency kill switch",
        actor="admin",
        session_factory=OnboardingService.get_async_session_factory(),
        execution_service=exec_svc,
        position_guardian=guardian,
        db_timeout_seconds=0.04,
        liquidation_timeout_seconds=15.0,
        timeout_factory=asyncio.timeout,
    )

    if outcome.unbound_executor:
        await broadcast_live_event(
            "kill_switch_activated",
            {
                "activated_at": datetime.now(timezone.utc).isoformat(),
                "reason": "Emergency kill switch latched (executor unbound)",
            },
        )
        raise HTTPException(
            status_code=503,
            detail="Emergency kill switch latched (ESTOP + disk flag + DB), but no execution service is bound.",
        )

    if outcome.timed_out:
        raise HTTPException(
            status_code=504,
            detail="Emergency kill switch timed out after 15 seconds. ESTOP is latched; reconcile broker state immediately.",
        )

    await broadcast_live_event(
        "kill_switch_activated",
        {
            "activated_at": datetime.now(timezone.utc).isoformat(),
            "reason": "Emergency kill switch triggered",
        },
    )
    return {
        "status": "success",
        "message": "Emergency kill switch activated.",
        "executed": outcome.executed,
        "liquidation": outcome.liquidation_result,
    }


@actions_router.post("/api/v1/actions/resume", response_model=TradingActionResponse, tags=["Actions"])
@actions_router.post("/api/v1/actions/resume-trading", response_model=TradingActionResponse, tags=["Actions"])
@actions_router.post("/api/v1/resume", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.ADMIN)
async def action_resume_trading(request: Request, container: ServiceContainer = _CONTAINER_DEP):
    """Resume system trading operations, clearing kill switch, pause flags, and resetting EffectGate."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    exec_svc = resolve_container_dependency(eff_container, "execution_service", get_dashboard_dependency)
    risk_gate = resolve_container_dependency(eff_container, "risk_gate", get_dashboard_dependency)
    settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency) or {}
    session_factory = OnboardingService.get_async_session_factory()

    async with session_factory() as session:
        res = await RiskControlService.resume_trading(
            session,
            clear_kill_switch=True,
            actor="dashboard_admin",
            execution_service=exec_svc,
            risk_gate=risk_gate,
            settings=settings,
        )

    if not res.get("success", False):
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": res.get("message") or "Failed to resume trading."},
        )

    await broadcast_live_event(
        "trading_resumed",
        {"resumed_at": datetime.now(timezone.utc).isoformat(), "actor": "admin"},
    )
    return {"status": "success", "message": "Trading resumed. All pause & kill flags cleared, EffectGate reset."}


@actions_router.post("/api/v1/actions/pause", response_model=TradingActionResponse, tags=["Actions"])
@actions_router.post("/api/v1/actions/pause-trading", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.ADMIN, allow_safe_mode_override=True)
async def action_pause_trading(request: Request):
    """Pause system trading operations."""
    session_factory = OnboardingService.get_async_session_factory()
    async with session_factory() as session:
        await RiskControlService.pause_trading(session, reason="Dashboard/CLI pause command", actor="dashboard_admin")

    await broadcast_live_event(
        "system_state_change",
        {
            "state": "paused",
            "reason": "Dashboard/CLI pause command",
            "paused_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    return {"status": "success", "message": "System trading paused."}


@actions_router.post("/api/v1/actions/unsuspend", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.ADMIN)
async def action_unsuspend_symbols(request: Request):
    """Lift trading suspension on all instruments or specific symbol."""
    try:
        body = await request.json()
    except Exception:
        body = {}

    sym_list = await DashboardTradingService.unsuspend_symbols(symbol=body.get("symbol"))
    await broadcast_live_event(
        "symbols_unsuspended",
        {"symbols": sym_list, "cleared_at": datetime.now(timezone.utc).isoformat()},
    )
    return {"status": "success", "cleared": sym_list}


@actions_router.post("/api/v1/actions/approve-trade/{trade_id}", response_model=TradingActionResponse, tags=["Actions"])
@actions_router.put(
    "/api/v1/actions/approve-trade/{trade_id}",
    response_model=TradingActionResponse,
    tags=["Actions"],
    include_in_schema=False,
)
@require_role(Role.OPERATOR)
async def action_approve_trade(
    trade_id: int,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Approve a pending trade trigger or asset analysis for order execution."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    code, res = await DashboardTradingService.approve_trade(
        trade_id=trade_id,
        exec_svc=resolve_container_dependency(eff_container, "execution_service", get_dashboard_dependency),
        risk_gate=resolve_container_dependency(eff_container, "risk_gate", get_dashboard_dependency),
    )
    if code != 200:
        return JSONResponse(status_code=code, content=res)

    await broadcast_live_event(
        "trade_approved",
        {**res["event_payload"], "timestamp": datetime.now(timezone.utc).isoformat()},
    )
    return res["body"]
