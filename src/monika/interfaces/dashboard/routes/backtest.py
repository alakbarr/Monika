# ==============================================================================
# File: logging_observability/dashboard/routes/backtest.py
# Description: REST API endpoints for Backtest management and telemetry
# ==============================================================================

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from monika.application.services.backtest_service import BacktestService
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.schemas import (
    BacktestRunDetailsResponse,
    BacktestRunsResponse,
    BacktestTriggerResponse,
)

logger = logging.getLogger("TradingAgent.Dashboard.Backtest")

backtest_router = APIRouter(
    prefix="/api/v1/backtest",
    tags=["Backtest"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


class BacktestRunRequest(BaseModel):
    days: int = Field(default=30, ge=1, le=365, description="Lookback days")
    mode: str = Field(default="full", description="Backtest mode: full, replay, walk_forward, custom")
    initial_equity: float = Field(default=10000.0, gt=0, description="Initial account equity")
    step_hours: int = Field(default=6, ge=1, le=24, description="Step hours")
    strategy_profile: Optional[str] = Field(
        default=None,
        description="Optional strategy profile override (hybrid_macro_council, profile_a_conservative, profile_b_optimal, profile_c_low_dd, ai_only)",
    )
    decision_mode: Optional[str] = Field(
        default=None, description="Optional decision mode override (quant_profile, hybrid, ai_only)"
    )
    custom_strategy_id: Optional[str] = Field(default=None, description="Optional custom strategy ID from Strategy Lab")
    symbol: Optional[str] = Field(default=None, description="Optional symbol override for custom strategy run")
    timeframe: Optional[str] = Field(default=None, description="Optional timeframe override for custom strategy run")


@backtest_router.get("/runs", response_model=BacktestRunsResponse)
@require_role(Role.VIEWER)
async def list_backtest_runs(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """List historical backtest run records with summary metrics."""
    return await BacktestService.list_runs(limit=limit, offset=offset)


@backtest_router.get("/runs/{run_id}", response_model=BacktestRunDetailsResponse)
@require_role(Role.VIEWER)
async def get_backtest_run_details(
    run_id: int,
    request: Request,
    limit: Optional[int] = Query(None, ge=1, le=1000, description="Max trades to return"),
    offset: int = Query(0, ge=0, description="Offset for trades pagination"),
):
    """Get detailed telemetry and executed trades for a specific backtest run."""
    details = await BacktestService.get_run_details(run_id=run_id, limit=limit, offset=offset)
    if details is None:
        raise HTTPException(status_code=404, detail=f"Backtest run {run_id} not found")
    return details


async def _execute_background_backtest(
    days: int,
    mode: str,
    initial_equity: float,
    step_hours: int,
    strategy_profile: Optional[str] = None,
    decision_mode: Optional[str] = None,
    custom_strategy_id: Optional[str] = None,
    symbol: Optional[str] = None,
    timeframe: Optional[str] = None,
) -> None:
    """Background task to run point-in-time or custom strategy backtest."""
    from datetime import datetime, timezone
    from monika.interfaces.dashboard.routes.common import broadcast_live_event

    try:
        run_id = await BacktestService.execute_backtest(
            days=days,
            mode=mode,
            initial_equity=initial_equity,
            step_hours=step_hours,
            strategy_profile=strategy_profile,
            decision_mode=decision_mode,
            custom_strategy_id=custom_strategy_id,
            symbol=symbol,
            timeframe=timeframe,
        )
        logger.info(f"Dashboard-triggered backtest completed: {run_id or 'unknown'}")
        await broadcast_live_event(
            "backtest_completed",
            {
                "run_id": run_id,
                "custom_strategy_id": custom_strategy_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )
    except Exception as e:
        logger.error(f"Background backtest failed: {e}", exc_info=True)
        await broadcast_live_event(
            "backtest_failed",
            {
                "custom_strategy_id": custom_strategy_id,
                "error": str(e),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )


@backtest_router.post("/run", response_model=BacktestTriggerResponse)
@require_role(Role.OPERATOR)
async def trigger_backtest_run(
    req: BacktestRunRequest,
    background_tasks: BackgroundTasks,
    request: Request,
):
    """Trigger an asynchronous backtest run in the background."""
    if req.custom_strategy_id:
        from monika.application.services.custom_strategy_service import CustomStrategyService

        found = await CustomStrategyService.get_strategy(req.custom_strategy_id)
        if found is None:
            raise HTTPException(status_code=404, detail=f"Custom strategy '{req.custom_strategy_id}' not found")

    background_tasks.add_task(
        _execute_background_backtest,
        days=req.days,
        mode="custom" if req.custom_strategy_id else req.mode,
        initial_equity=req.initial_equity,
        step_hours=req.step_hours,
        strategy_profile=req.strategy_profile,
        decision_mode=req.decision_mode,
        custom_strategy_id=req.custom_strategy_id,
        symbol=req.symbol,
        timeframe=req.timeframe,
    )
    return {
        "status": "queued",
        "message": (
            f"Custom strategy backtest queued ({req.custom_strategy_id}) for {req.days} days."
            if req.custom_strategy_id
            else f"Backtest queued for {req.days} days in {req.mode} mode "
            f"(profile={req.strategy_profile or 'active'}) with ${req.initial_equity:,.2f} initial equity."
        ),
    }
