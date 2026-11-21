# ==============================================================================
# File: interfaces/dashboard/routes/trading_endpoints/orders.py
# Description: Order ledger, preview, and manual order execution endpoints
# ==============================================================================

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from monika.interfaces.dashboard.rbac import Role, require_role
from monika.interfaces.dashboard.routes.common import (
    BatchCloseRequest,
    BulkBreakevenRequest,
    ClosePositionRequest,
    ManualOrderPreviewRequest,
    ManualOrderSubmitRequest,
    ModifyPositionRequest,
    OverrideRiskRequest,
    SteerRequest,
    TrailingOverrideRequest,
    TriggerCycleRequest,
    _safe_json,
    broadcast_live_event,
    get_dashboard_dependency,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Trading.Orders")

orders_router = APIRouter()


@orders_router.get("/api/v1/orders", tags=["Orders"])
async def get_orders(
    limit: int = Query(default=30, ge=1, le=100),
    action: Optional[str] = Query(default=None, description="Filter: place, modify, close"),
):
    """Audit trail percobaan order (sukses & gagal/tolak)."""
    from monika.application.services.portfolio_service import PortfolioService
    from monika.infrastructure.database.db import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        orders = await PortfolioService.get_order_logs(session=session, limit=limit, action=action)

        orders_out = []
        for o in orders:
            params_obj = _safe_json(o.params_json)
            result_obj = _safe_json(o.result)
            is_paper_val: Optional[bool] = None
            strat_id: Optional[str] = None
            if isinstance(result_obj, dict):
                if "is_paper" in result_obj:
                    is_paper_val = bool(result_obj["is_paper"])
                strat_id = result_obj.get("source_strategy_id") or result_obj.get("strategy_id")
            if isinstance(params_obj, dict):
                if is_paper_val is None and "is_paper" in params_obj:
                    is_paper_val = bool(params_obj["is_paper"])
                if not strat_id:
                    strat_id = params_obj.get("source_strategy_id") or params_obj.get("strategy_id")
            orders_out.append(
                {
                    "id": o.id,
                    "action": o.action,
                    "symbol": o.symbol,
                    "params": params_obj,
                    "requested_by": o.requested_by,
                    "approved_by": o.approved_by,
                    "result": result_obj,
                    "is_paper": is_paper_val,
                    "source_strategy_id": strat_id,
                    "timestamp": o.timestamp.isoformat() if o.timestamp else None,
                }
            )
        return orders_out


@orders_router.post("/api/v1/orders/preview", tags=["Trading"])
@require_role(Role.OPERATOR)
async def preview_manual_order(payload: ManualOrderPreviewRequest, request: Request):
    """Preview manual order metrics via TradingService (Decimal + InstrumentSpec + RiskGate + HMAC token)."""
    import math

    from monika.application.services.config_management_service import is_paper_mode_enabled
    from monika.application.services.trading_service import TradingService
    from monika.infrastructure.database.db import AsyncSessionLocal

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

    mt5_client = get_dashboard_dependency("mt5_client")
    risk_gate = get_dashboard_dependency("risk_gate")
    settings = get_dashboard_dependency("settings")
    if not settings:
        try:
            from monika.core.config.settings import load_settings

            settings = load_settings()
        except Exception:
            settings = {}

    entry_price = payload.price or payload.entry_price
    if entry_price is None and mt5_client:
        try:
            quote = await mt5_client.get_current_price(sym)
            if quote:
                bid = quote.get("bid")
                ask = quote.get("ask")
                entry_price = ask if direction == "buy" else bid
        except Exception:
            pass

    if entry_price is None or not math.isfinite(float(entry_price)) or float(entry_price) <= 0.0:
        return JSONResponse(
            status_code=422,
            content={
                "status": "rejected",
                "message": f"Market price quote unavailable for {sym}. Cannot evaluate trade proposal (Fail-Closed).",
            },
        )

    is_paper = is_paper_mode_enabled(settings)
    try:
        async with AsyncSessionLocal() as session:
            preview = await TradingService.preview_manual_order(
                session=session,
                symbol=sym,
                action=direction,
                volume=float(raw_volume),
                entry_price=float(entry_price),
                stop_loss=payload.sl,
                take_profit=payload.tp,
                is_paper=is_paper,
                broker_adapter=mt5_client,
                risk_gate=risk_gate,
            )
    except ValueError as val_err:
        return JSONResponse(
            status_code=422,
            content={"status": "rejected", "message": str(val_err)},
        )

    return {
        "symbol": preview.symbol,
        "direction": preview.action.lower(),
        "entry_price": preview.entry_price,
        "sl": preview.stop_loss,
        "tp": preview.take_profit,
        "volume": preview.volume,
        "sl_distance_pips": preview.sl_distance_pips,
        "tp_distance_pips": preview.tp_distance_pips,
        "estimated_risk_usd": preview.estimated_risk_usd,
        "estimated_reward_usd": preview.estimated_reward_usd,
        "rr_ratio": preview.risk_reward_ratio if preview.risk_reward_ratio > 0 else None,
        "margin_required": preview.margin_required,
        "risk_gate_allowed": preview.risk_gate_allowed,
        "risk_gate_reason": preview.risk_gate_reason,
        "preview_token": preview.preview_token,
        "expires_at": preview.expires_at,
        "is_paper": preview.is_paper,
    }


@orders_router.post("/api/v1/orders/submit", tags=["Trading"])
@require_role(Role.OPERATOR)
async def submit_manual_order(payload: ManualOrderSubmitRequest, request: Request):
    """Execute a manual trade order via TradingService with HMAC token, Paper shield, and RiskGate."""
    import math

    from monika.application.services.config_management_service import is_paper_mode_enabled
    from monika.application.services.trading_service import TradingService
    from monika.infrastructure.database.db import AsyncSessionLocal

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

    mt5_client = get_dashboard_dependency("mt5_client")
    settings = get_dashboard_dependency("settings")
    if not settings:
        try:
            from monika.core.config.settings import load_settings

            settings = load_settings()
        except Exception:
            settings = {}

    risk_gate = get_dashboard_dependency("risk_gate")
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
    if not is_paper:
        user_role = getattr(request.state, "role", None)
        if user_role != Role.ADMIN:
            return JSONResponse(
                status_code=403,
                content={
                    "status": "forbidden",
                    "message": "Live real-capital manual order submission requires Role.ADMIN privilege.",
                },
            )

    entry_price = payload.price
    if not entry_price and mt5_client and hasattr(mt5_client, "get_current_price"):
        try:
            tick = await mt5_client.get_current_price(sym)
            if tick:
                entry_price = tick.get("ask") if direction == "buy" else tick.get("bid")
        except Exception:
            pass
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

    async with AsyncSessionLocal() as session:
        exec_res = await TradingService.submit_order(
            session=session,
            symbol=sym,
            action=direction,
            volume=volume,
            entry_price=float(entry_price),
            stop_loss=float(payload.sl),
            take_profit=float(payload.tp) if payload.tp is not None else None,
            is_paper=is_paper,
            preview_token=payload.preview_token,
            token_expires_at=payload.token_expires_at,
            actor="operator:dashboard",
            broker_adapter=mt5_client,
            risk_gate=risk_gate,
            require_preview_token=True,
        )

    if not exec_res.success:
        err_msg = exec_res.error_message or "Order execution failed"
        err_lower = err_msg.lower()
        status_code = (
            403
            if ("token" in err_lower or "kill switch" in err_lower)
            else (400 if ("riskgate" in err_lower or "geometry" in err_lower or "volume" in err_lower) else 500)
        )
        return JSONResponse(
            status_code=status_code,
            content={"status": "rejected" if status_code in (400, 403, 422) else "error", "message": err_msg},
        )

    res = {
        "success": True,
        "ticket": exec_res.ticket,
        "price": exec_res.price,
        "volume": exec_res.volume,
        "is_paper": exec_res.is_paper,
        "message": "Order executed successfully via TradingService",
    }

    await broadcast_live_event(
        "manual_order_submitted",
        {
            "symbol": sym,
            "direction": direction,
            "volume": exec_res.volume,
            "is_paper": is_paper,
            "result": res,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )

    return {
        "status": "success" if (res and res.get("success")) else "failed",
        "is_paper": is_paper,
        "result": res,
    }
