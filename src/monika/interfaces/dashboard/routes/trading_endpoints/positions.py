# ==============================================================================
# File: interfaces/dashboard/routes/trading_endpoints/positions.py
# Description: Open positions, batch closure, breakeven, and trailing stop endpoints
# ==============================================================================

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
import io
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from monika.application.services.dashboard_trading_service import DashboardTradingService
from monika.application.services.terminal_workspace_service import TerminalWorkspaceService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    BatchCloseRequest,
    BulkBreakevenRequest,
    ClosePositionRequest,
    ModifyPositionRequest,
    TrailingOverrideRequest,
    broadcast_live_event,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.schemas import PositionItem, TradeHistoryResponse, TradingActionResponse

logger = logging.getLogger("TradingAgent.DashboardAPI.Trading.Positions")

positions_router = APIRouter()


@positions_router.get("/api/v1/positions", response_model=List[PositionItem], tags=["Positions"])
async def get_positions(
    status: str = Query(default="open", description="Filter by status: open, closed, all"),
    limit: int = Query(default=50, ge=1, le=200),
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Daftar historis atau posisi yang masih terbuka dengan data yang diperkaya."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await DashboardTradingService.get_positions(
        status=status,
        limit=limit,
        mt5_client=resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency),
    )


@positions_router.post("/api/v1/actions/close-position", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.OPERATOR)
async def action_close_position(
    payload: ClosePositionRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Close floating position in MT5/broker or synthetic paper trade (full or partial)."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    code, res = await DashboardTradingService.close_position(
        ticket=payload.ticket,
        position_id=payload.position_id,
        volume=payload.volume,
        percentage=payload.percentage,
        reason=payload.reason,
        exec_svc=resolve_container_dependency(eff_container, "execution_service", get_dashboard_dependency),
        mt5_client=resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency),
    )
    if code != 200:
        return JSONResponse(status_code=code, content=res)
    await broadcast_live_event(
        "position_closed",
        {**res["event_payload"], "timestamp": datetime.now(timezone.utc).isoformat()},
    )
    return res["body"]


@positions_router.post("/api/v1/positions/{ticket}/breakeven", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.OPERATOR)
async def action_position_breakeven(
    ticket: int,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Move Stop Loss to Entry Price (Breakeven) for a single open position."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    code, res = await DashboardTradingService.breakeven_position(
        ticket=ticket,
        exec_svc=resolve_container_dependency(eff_container, "execution_service", get_dashboard_dependency),
        mt5_client=resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency),
    )
    if code != 200:
        return JSONResponse(status_code=code, content=res)
    if "event_payload" in res:
        await broadcast_live_event(
            "position_breakeven",
            {**res["event_payload"], "timestamp": datetime.now(timezone.utc).isoformat()},
        )
    return res["body"]


@positions_router.post("/api/v1/actions/bulk-breakeven", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.OPERATOR)
async def action_bulk_breakeven(
    payload: BulkBreakevenRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Move Stop Loss to Entry Price across profitable positions."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    res = await DashboardTradingService.bulk_breakeven(
        only_profit=payload.only_profit,
        symbol=payload.symbol,
        exec_svc=resolve_container_dependency(eff_container, "execution_service", get_dashboard_dependency),
        guardian=resolve_container_dependency(eff_container, "position_guardian", get_dashboard_dependency),
    )
    await broadcast_live_event(
        "bulk_breakeven_applied",
        {"result": res, "timestamp": datetime.now(timezone.utc).isoformat()},
    )
    return {"status": "success", "result": res}


@positions_router.post("/api/v1/positions/{ticket}/trailing", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.OPERATOR)
async def action_trailing_override(ticket: int, payload: TrailingOverrideRequest, request: Request):
    """Set dynamic or static trailing stop override per position ticket."""
    override_data: Optional[Dict[str, Any]] = None
    if payload.reset_to_default:
        msg = f"Reset trailing override to default for ticket #{ticket}"
    else:
        override_data = {}
        if payload.enabled is False:
            override_data["disabled"] = True
        if payload.trailing_pips is not None:
            override_data["trailing_pips"] = payload.trailing_pips
        if payload.breakeven_pips is not None:
            override_data["breakeven_pips"] = payload.breakeven_pips
        if payload.trail_atr_multiple is not None:
            override_data["trail_atr_multiple"] = payload.trail_atr_multiple
        msg = f"Updated trailing override for ticket #{ticket}: {override_data}"

    found = await DashboardTradingService.set_trailing_override(
        ticket=ticket,
        override_data=override_data,
        reset_to_default=bool(payload.reset_to_default),
    )
    if not found:
        return JSONResponse(status_code=404, content={"status": "error", "message": f"Position #{ticket} not found."})

    await broadcast_live_event(
        "trailing_override_updated",
        {"ticket": ticket, "trailing_override": override_data, "timestamp": datetime.now(timezone.utc).isoformat()},
    )
    return {"status": "success", "ticket": ticket, "message": msg}


@positions_router.post("/api/v1/actions/close-batch", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.OPERATOR)
async def action_close_batch(
    payload: BatchCloseRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Close multiple positions selectively in a single batch request."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    exec_svc = resolve_container_dependency(eff_container, "execution_service", get_dashboard_dependency)
    code, res = await DashboardTradingService.close_batch(
        tickets=payload.tickets,
        symbol=payload.symbol,
        filter_type=getattr(payload, "filter_type", "all") or "all",
        reason=payload.reason or "Batch close via Dashboard",
        exec_svc=exec_svc,
        emergency=resolve_container_dependency(eff_container, "emergency_manager", get_dashboard_dependency)
        or exec_svc,
        mt5_client=resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency),
    )
    if code != 200:
        return JSONResponse(status_code=code, content=res)

    tickets = res["tickets"]
    batch_res = res["result"]
    await broadcast_live_event(
        "batch_positions_closed",
        {"tickets": tickets, "result": batch_res, "timestamp": datetime.now(timezone.utc).isoformat()},
    )
    closed_c = batch_res.get("closed_count", len(tickets)) if isinstance(batch_res, dict) else len(tickets)
    failed_c = batch_res.get("failed_count", 0) if isinstance(batch_res, dict) else 0
    return {
        "status": "success",
        "message": f"Successfully processed batch close: {closed_c} closed",
        "closed_count": closed_c,
        "failed_count": failed_c,
        "result": batch_res,
    }


@positions_router.post("/api/v1/positions/{ticket}/modify", response_model=TradingActionResponse, tags=["Actions"])
@require_role(Role.OPERATOR)
async def modify_position(
    ticket: int,
    payload: ModifyPositionRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Modify Stop Loss and Take Profit levels of an active position (monotonic SL guard + tick rounding)."""
    if payload.sl is None and payload.tp is None:
        return JSONResponse(
            status_code=422, content={"status": "validation_error", "message": "At least one of sl or tp is required."}
        )
    if payload.sl is not None and (not math.isfinite(float(payload.sl)) or float(payload.sl) <= 0.0):
        return JSONResponse(
            status_code=422, content={"status": "validation_error", "message": "SL must be finite > 0."}
        )
    if payload.tp is not None and (not math.isfinite(float(payload.tp)) or float(payload.tp) <= 0.0):
        return JSONResponse(
            status_code=422, content={"status": "validation_error", "message": "TP must be finite > 0."}
        )

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    code, res = await DashboardTradingService.modify_position(
        ticket=ticket,
        sl=payload.sl,
        tp=payload.tp,
        exec_svc=resolve_container_dependency(eff_container, "execution_service", get_dashboard_dependency),
        mt5_client=resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency),
    )
    if code != 200:
        return JSONResponse(status_code=code, content=res)

    await broadcast_live_event(
        "position_modified",
        {"ticket": ticket, "sl": payload.sl, "tp": payload.tp, "timestamp": datetime.now(timezone.utc).isoformat()},
    )
    return {"status": "success", "result": res}


@positions_router.get("/api/v1/trades/history", response_model=TradeHistoryResponse, tags=["Positions"])
@require_role(Role.VIEWER)
async def get_closed_trade_history(
    request: Request,
    symbol: Optional[str] = Query(default=None),
    mode: str = Query(default="all", description="all | paper | live"),
    source: str = Query(default="all", description="all | ai | quant | manual"),
    strategy_id: Optional[str] = Query(default=None),
    date_from: Optional[str] = Query(default=None),
    date_to: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """Unified non-duplicated closed trade history across Live Position and PaperTradeRecord ledgers."""
    try:
        return await TerminalWorkspaceService.get_trade_history(
            symbol=symbol,
            mode=mode,
            source=source,
            strategy_id=strategy_id,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "rejected", "message": f"Invalid filter: {exc}"})


@positions_router.get("/api/v1/trades/history/export", response_class=StreamingResponse, tags=["Positions"])
@require_role(Role.VIEWER)
async def export_closed_trade_history_csv(
    request: Request,
    symbol: Optional[str] = Query(default=None),
    mode: str = Query(default="all", description="all | paper | live"),
    source: str = Query(default="all", description="all | ai | quant | manual"),
    strategy_id: Optional[str] = Query(default=None),
    date_from: Optional[str] = Query(default=None),
    date_to: Optional[str] = Query(default=None),
):
    """Download formula-safe CSV export of filtered closed trade history."""
    try:
        csv_body = await TerminalWorkspaceService.export_trade_history_csv(
            symbol=symbol,
            mode=mode,
            source=source,
            strategy_id=strategy_id,
            date_from=date_from,
            date_to=date_to,
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "rejected", "message": f"Invalid filter: {exc}"})
    return StreamingResponse(
        io.BytesIO(csv_body.encode("utf-8")),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="monika_trade_history.csv"'},
    )
