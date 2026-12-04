# ==============================================================================
# File: interfaces/dashboard/routes/trading_endpoints/orders.py
# Description: Order ledger, preview, and manual order execution endpoints
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from monika.application.services.config_management_service import is_paper_mode_enabled
from monika.application.services.dashboard_trading_service import DashboardTradingService
from monika.application.services.terminal_workspace_service import TerminalWorkspaceService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    ManualOrderPreviewRequest,
    ManualOrderSubmitRequest,
    PendingOrderModifyRequest,
    broadcast_live_event,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.schemas import (
    ManualOrderPreviewResponse,
    ManualOrderSubmitResponse,
    OrderLogItem,
    PendingOrderMutationResponse,
    PendingOrdersResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Trading.Orders")

orders_router = APIRouter()


@orders_router.get("/api/v1/orders", response_model=List[OrderLogItem], tags=["Orders"])
async def get_orders(
    limit: int = Query(default=30, ge=1, le=100),
    action: Optional[str] = Query(default=None, description="Filter: place, modify, close"),
):
    """Audit trail percobaan order (sukses & gagal/tolak)."""
    return await DashboardTradingService.get_orders(limit=limit, action=action)


@orders_router.post("/api/v1/orders/preview", response_model=ManualOrderPreviewResponse, tags=["Trading"])
@require_role(Role.OPERATOR)
async def preview_manual_order(
    payload: ManualOrderPreviewRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Preview manual order metrics via TradingService (Decimal + InstrumentSpec + RiskGate + HMAC token)."""
    sym = payload.symbol.strip().upper().replace("/", "")
    direction = payload.direction.strip().lower()
    raw_volume = payload.volume if payload.volume is not None else payload.fixed_lots
    if raw_volume is None or not math.isfinite(float(raw_volume)) or float(raw_volume) <= 0.0:
        return JSONResponse(
            status_code=422,
            content={
                "status": "rejected",
                "message": "Order volume must be explicitly provided and > 0 (Fail-Closed).",
            },
        )

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    mt5_client = resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency)
    risk_gate = resolve_container_dependency(eff_container, "risk_gate", get_dashboard_dependency)
    settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    if not settings:
        try:
            from monika.core.config.settings import load_settings

            settings = await asyncio.to_thread(load_settings)
        except Exception:
            settings = {}

    order_type = (payload.order_type or "market").strip().lower()
    quote_dir = "buy" if "buy" in order_type else ("sell" if "sell" in order_type else direction)
    entry_price = payload.price or payload.entry_price
    if entry_price is None and mt5_client:
        try:
            quote = await mt5_client.get_current_price(sym)
            if quote:
                entry_price = quote.get("ask") if quote_dir == "buy" else quote.get("bid")
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    if entry_price is None or not math.isfinite(float(entry_price)) or float(entry_price) <= 0.0:
        return JSONResponse(
            status_code=422,
            content={
                "status": "rejected",
                "message": f"Market price quote unavailable for {sym}. Cannot evaluate trade proposal (Fail-Closed).",
            },
        )

    try:
        return await DashboardTradingService.preview_manual_order(
            symbol=sym,
            direction=direction,
            volume=float(raw_volume),
            entry_price=float(entry_price),
            sl=payload.sl,
            tp=payload.tp,
            is_paper=is_paper_mode_enabled(settings),
            mt5_client=mt5_client,
            risk_gate=risk_gate,
            order_type=order_type,
            expiration_utc=payload.expiration_utc,
        )
    except ValueError as val_err:
        return JSONResponse(status_code=422, content={"status": "rejected", "message": str(val_err)})


@orders_router.post("/api/v1/orders/submit", response_model=ManualOrderSubmitResponse, tags=["Trading"])
@require_role(Role.OPERATOR)
async def submit_manual_order(
    payload: ManualOrderSubmitRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Execute a manual trade order via TradingService with HMAC token, Paper shield, and RiskGate."""
    sym = payload.symbol.strip().upper().replace("/", "")
    direction = payload.direction.strip().lower()
    raw_volume = payload.volume if payload.volume is not None else payload.lots
    if raw_volume is None or not math.isfinite(float(raw_volume)) or float(raw_volume) <= 0.0:
        return JSONResponse(
            status_code=422,
            content={
                "status": "rejected",
                "message": "Explicit positive order volume (> 0) is required (Fail-Closed).",
            },
        )
    volume = float(raw_volume)

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    mt5_client = resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency)
    settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    if not settings:
        try:
            from monika.core.config.settings import load_settings

            settings = await asyncio.to_thread(load_settings)
        except Exception:
            settings = {}

    risk_gate = resolve_container_dependency(eff_container, "risk_gate", get_dashboard_dependency)
    if not risk_gate:
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "message": "RiskGate unavailable. Order submission blocked by Mechanical Fortress Principle.",
            },
        )

    is_paper_setting = is_paper_mode_enabled(settings)
    if payload.is_paper is False and is_paper_setting:
        return JSONResponse(
            status_code=403,
            content={
                "status": "forbidden",
                "message": "Live real-capital order blocked while system is in PAPER mode (Fail-Closed).",
            },
        )
    is_paper = payload.is_paper if payload.is_paper is not None else is_paper_setting
    if not is_paper and getattr(request.state, "role", None) != Role.ADMIN:
        return JSONResponse(
            status_code=403,
            content={
                "status": "forbidden",
                "message": "Live real-capital manual order submission requires Role.ADMIN privilege.",
            },
        )

    order_type = (payload.order_type or "market").strip().lower()
    is_pending = order_type in ("buy_limit", "sell_limit", "buy_stop", "sell_stop", "limit", "stop")
    entry_price = payload.price
    if is_pending and (entry_price is None or not math.isfinite(float(entry_price)) or float(entry_price) <= 0.0):
        return JSONResponse(
            status_code=422,
            content={
                "status": "rejected",
                "message": f"Explicit positive trigger price is required for pending order '{order_type}'.",
            },
        )
    if not entry_price and mt5_client and hasattr(mt5_client, "get_current_price"):
        try:
            tick = await mt5_client.get_current_price(sym)
            if tick:
                entry_price = tick.get("ask") if direction == "buy" else tick.get("bid")
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
    if not entry_price or not math.isfinite(float(entry_price)) or float(entry_price) <= 0.0:
        return JSONResponse(
            status_code=422,
            content={
                "status": "rejected",
                "message": f"Valid market entry price unavailable for symbol {sym}. Order submission rejected.",
            },
        )
    if not payload.sl or not math.isfinite(float(payload.sl)) or float(payload.sl) <= 0.0:
        return JSONResponse(
            status_code=422,
            content={
                "status": "rejected",
                "message": f"Valid stop_loss (> 0) required for symbol {sym}. Order submission rejected.",
            },
        )

    if not payload.preview_token or not payload.token_expires_at:
        return JSONResponse(
            status_code=422,
            content={
                "status": "rejected",
                "message": "Valid preview_token and token_expires_at from /orders/preview are required.",
            },
        )

    exec_res = await DashboardTradingService.submit_manual_order(
        symbol=sym,
        direction=direction,
        volume=volume,
        entry_price=float(entry_price),
        sl=float(payload.sl),
        tp=float(payload.tp) if payload.tp is not None else None,
        is_paper=is_paper,
        preview_token=payload.preview_token,
        token_expires_at=payload.token_expires_at,
        order_type=order_type,
        expiration_utc=payload.expiration_utc,
        mt5_client=mt5_client,
        risk_gate=risk_gate,
    )

    if not exec_res.success:
        err_msg = exec_res.error_message or "Order execution failed"
        err_lower = err_msg.lower()
        status_code = (
            403
            if ("token" in err_lower or "kill switch" in err_lower)
            else (
                503
                if "unavailable" in err_lower
                else (
                    400
                    if (
                        "riskgate" in err_lower
                        or "geometry" in err_lower
                        or "volume" in err_lower
                        or "trigger" in err_lower
                        or "expiration" in err_lower
                        or "rejected" in err_lower
                    )
                    else 500
                )
            )
        )
        return JSONResponse(
            status_code=status_code,
            content={"status": "rejected" if status_code in (400, 403, 422) else "error", "message": err_msg},
        )

    res = {
        "success": True,
        "ticket": exec_res.ticket,
        "order_id": getattr(exec_res, "order_id", None),
        "order_type": order_type,
        "price": exec_res.price,
        "volume": exec_res.volume,
        "is_paper": exec_res.is_paper,
        "message": (
            "Pending order staged successfully" if is_pending else "Order executed successfully via TradingService"
        ),
    }

    await broadcast_live_event(
        "pending_order_created" if is_pending else "manual_order_submitted",
        {
            "symbol": sym,
            "direction": direction,
            "order_type": order_type,
            "volume": exec_res.volume,
            "is_paper": is_paper,
            "result": res,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )

    return {
        "status": "success" if (res and res.get("success")) else "failed",
        "is_paper": is_paper,
        "ticket": exec_res.ticket,
        "price": exec_res.price,
        "result": res,
    }


@orders_router.get("/api/v1/orders/pending", response_model=PendingOrdersResponse, tags=["Orders"])
@require_role(Role.VIEWER)
async def list_pending_orders(
    request: Request,
    symbol: Optional[str] = Query(default=None, description="Optional symbol filter"),
    is_paper: Optional[bool] = Query(default=None, description="Filter paper vs live pending orders"),
):
    """List resting limit and stop pending orders across manual and strategy sources."""
    return await TerminalWorkspaceService.list_pending_orders(symbol=symbol, is_paper=is_paper)


@orders_router.put("/api/v1/orders/pending/{ticket}", response_model=PendingOrderMutationResponse, tags=["Orders"])
@require_role(Role.OPERATOR)
async def modify_pending_order(
    ticket: str,
    payload: PendingOrderModifyRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Modify trigger price, SL/TP, or GTD expiration of an active pending order with full RiskGate re-check."""
    for field_name, val in (("trigger_price", payload.trigger_price), ("sl", payload.sl), ("tp", payload.tp)):
        if val is not None and not math.isfinite(float(val)):
            return JSONResponse(
                status_code=422, content={"status": "rejected", "message": f"{field_name} must be finite."}
            )
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    mt5_client = resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency)
    risk_gate = resolve_container_dependency(eff_container, "risk_gate", get_dashboard_dependency)
    code, body = await TerminalWorkspaceService.modify_pending_order(
        ticket,
        trigger_price=payload.trigger_price,
        sl=payload.sl,
        tp=payload.tp,
        expiration_utc=payload.expiration_utc,
        clear_expiration=payload.clear_expiration,
        mt5_client=mt5_client,
        risk_gate=risk_gate,
    )
    if code != 200:
        return JSONResponse(status_code=code, content=body)
    await broadcast_live_event(
        "pending_order_modified",
        {"ticket": ticket, "order": body.get("order"), "timestamp": datetime.now(timezone.utc).isoformat()},
    )
    return body


@orders_router.delete("/api/v1/orders/pending/{ticket}", response_model=PendingOrderMutationResponse, tags=["Orders"])
@require_role(Role.OPERATOR)
async def cancel_pending_order(
    ticket: str,
    request: Request,
    reason: str = Query(default="Cancelled by operator"),
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Cancel an active pending order on broker (when live) and mark CANCELLED in ledger."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    mt5_client = resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency)
    code, body = await TerminalWorkspaceService.cancel_pending_order(
        ticket,
        mt5_client=mt5_client,
        reason=reason,
    )
    if code != 200:
        return JSONResponse(status_code=code, content=body)
    await broadcast_live_event(
        "pending_order_cancelled",
        {"ticket": ticket, "order": body.get("order"), "timestamp": datetime.now(timezone.utc).isoformat()},
    )
    return body
