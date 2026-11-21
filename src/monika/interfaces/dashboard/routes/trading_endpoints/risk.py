# ==============================================================================
# File: interfaces/dashboard/routes/trading_endpoints/risk.py
# Description: Risk dashboard, scorecards, correlation matrices, and override controls
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from monika.core.serialization import fast_json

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

logger = logging.getLogger("TradingAgent.DashboardAPI.Trading.Risk")

risk_router = APIRouter()


@risk_router.get("/api/v1/risk", tags=["Risk"])
async def get_risk():
    """State PnL hari ini, status auto-trading (paused/active), margin, dan parameter risiko."""
    from sqlalchemy import desc, select

    from monika.infrastructure.database.db import AsyncSessionLocal
    from monika.infrastructure.database.models import PaperTradeRecord, RiskState
    from monika.infrastructure.database.repositories import PositionRepository

    settings = get_dashboard_dependency("settings") or {}
    trading_risk = settings.get("trading", {}).get("risk", {}) if isinstance(settings, dict) else {}
    max_risk_pct = float(trading_risk.get("risk_percent_per_trade", 1.0))
    max_daily_dd = float(trading_risk.get("max_daily_drawdown_percent", 4.0))
    max_positions = int(trading_risk.get("max_concurrent_positions", 5))
    trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
    pt_cfg = (trading_cfg.get("paper_trading") if isinstance(trading_cfg, dict) else None) or (
        settings.get("paper_trading") if isinstance(settings, dict) else {}
    )
    is_paper = bool(pt_cfg.get("enabled", True)) if isinstance(pt_cfg, dict) else True
    strategy_profile = (
        str(trading_cfg.get("strategy_profile") or "ai_only") if isinstance(trading_cfg, dict) else "ai_only"
    )

    now_utc = datetime.now(timezone.utc)
    is_weekend = now_utc.weekday() >= 5

    mt5_client = get_dashboard_dependency("mt5_client")
    account_info = None
    if mt5_client and hasattr(mt5_client, "get_account_info"):
        try:
            account_info = await mt5_client.get_account_info()
        except Exception:
            pass

    async with AsyncSessionLocal() as session:
        today_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        risk = (
            await session.execute(
                select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
            )
        ).scalar_one_or_none()

        # Count real consecutive losses from closed trades
        consecutive_losses = 0
        recent_closed = (
            await session.execute(
                select(PaperTradeRecord.exit_reason, PaperTradeRecord.pnl_pct)
                .where(PaperTradeRecord.status == "closed")
                .order_by(PaperTradeRecord.closed_at.desc())
                .limit(10)
            )
        ).all()
        for row in recent_closed:
            pnl = row.pnl_pct or 0.0
            if row.exit_reason == "sl_hit" or pnl < 0:
                consecutive_losses += 1
            else:
                break

        # Open positions actual Decimal risk exposure calculation (fail-closed)
        from decimal import ROUND_HALF_UP, Decimal

        from monika.domain.risk.position_math import compute_proposal_risk_metrics
        from monika.domain.risk.position_sizing import get_instrument_spec

        pos_repo = PositionRepository(session)
        open_positions = list(await pos_repo.get_open_positions())
        active_pos_count = len(open_positions)

        # Margin and exposure calculations
        equity = 0.0
        balance = 0.0
        margin_used = 0.0
        margin_free = 0.0
        margin_level_pct = 0.0
        margin_usage_pct = 0.0

        has_account_info = bool(account_info and isinstance(account_info, dict))
        if has_account_info and isinstance(account_info, dict):
            equity = float(account_info.get("equity") or 0.0)
            balance = float(account_info.get("balance") or 0.0)
            margin_used = float(account_info.get("margin") or 0.0)
            margin_free = float(account_info.get("margin_free") or 0.0)
            margin_level_pct = float(account_info.get("margin_level") or 0.0)
            margin_usage_pct = (margin_used / equity * 100.0) if equity > 0 else 0.0

        max_consecutive_losses = int(trading_risk.get("max_consecutive_losses", 3))

        def _compute_actual_open_risk_pct(ref_equity: Optional[float]) -> Optional[float]:
            if active_pos_count == 0:
                return 0.0
            if ref_equity is None or ref_equity <= 0.0:
                return None
            total_pct = Decimal("0")
            for p in open_positions:
                spec = get_instrument_spec(p.symbol) if getattr(p, "symbol", None) else None
                pos_sl = getattr(p, "sl", None)
                pos_entry = getattr(p, "entry_price", None)
                if spec is None or not pos_sl or not pos_entry:
                    return None
                metrics = compute_proposal_risk_metrics(
                    direction=str(getattr(p, "direction", "") or ""),
                    entry_price=float(pos_entry),
                    stop_loss=float(pos_sl),
                    lot_size=float(p.volume or 0.0),
                    account_equity=float(ref_equity),
                    pip_size=spec.pip_size,
                    pip_value_per_lot=spec.pip_value_usd,
                    digits=spec.digits,
                )
                if metrics is None:
                    return None
                total_pct += Decimal(str(metrics[3]))
            return float(total_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

        if not risk:
            total_open_risk_pct = _compute_actual_open_risk_pct(equity if equity > 0 else None)
            # Fail closed: missing risk state must reflect uninitialized state
            return {
                "date": now_utc.date().isoformat(),
                "account_balance": round(balance, 2) if balance > 0 else None,
                "account_equity": round(equity, 2) if equity > 0 else None,
                "daily_pnl": 0.0,
                "daily_pnl_pct": 0.0,
                "current_drawdown": 0.0,
                "trading_paused": True,
                "reason": "RiskState uninitialized for current trading session (Fail-Closed)",
                "margin_used": round(margin_used, 2) if has_account_info else None,
                "margin_free": round(margin_free, 2) if has_account_info else None,
                "margin_level_pct": round(margin_level_pct, 2) if has_account_info else None,
                "margin_usage_pct": round(margin_usage_pct, 2) if has_account_info else None,
                "total_open_risk_pct": total_open_risk_pct,
                "consecutive_losses": consecutive_losses,
                "max_consecutive_losses": max_consecutive_losses,
                "max_risk_pct": max_risk_pct,
                "max_daily_drawdown_pct": max_daily_dd,
                "max_positions": max_positions,
                "is_paper": is_paper,
                "strategy_profile": strategy_profile,
                "avg_spread_pips": None,
                "avg_rr_ratio": None,
                "is_weekend": is_weekend,
            }

        daily_pnl_pct = getattr(risk, "daily_pnl_pct", None)
        starting_bal = getattr(risk, "starting_balance", None)
        if daily_pnl_pct is None and hasattr(risk, "daily_pnl") and starting_bal:
            daily_pnl_pct = (risk.daily_pnl / starting_bal) * 100
        elif daily_pnl_pct is None:
            daily_pnl_pct = 0.0

        verified_bal = (
            round(balance, 2)
            if balance > 0
            else (round(float(starting_bal), 2) if (starting_bal and float(starting_bal) > 0) else None)
        )
        verified_eq = (
            round(equity, 2)
            if equity > 0
            else (round(verified_bal + risk.daily_pnl, 2) if verified_bal is not None else None)
        )
        total_open_risk_pct = _compute_actual_open_risk_pct(verified_eq)

        return {
            "date": (
                risk.date.date() if hasattr(risk.date, "date") and callable(getattr(risk.date, "date")) else risk.date
            ).isoformat()
            if risk.date
            else None,
            "account_balance": verified_bal,
            "account_equity": verified_eq,
            "daily_pnl": round(risk.daily_pnl, 2),
            "daily_pnl_pct": round(daily_pnl_pct, 2),
            "current_drawdown": round(risk.current_drawdown, 2),
            "trading_paused": risk.trading_paused,
            "reason": risk.reason,
            "margin_used": round(margin_used, 2) if has_account_info else None,
            "margin_free": round(margin_free, 2) if has_account_info else None,
            "margin_level_pct": round(margin_level_pct, 2) if has_account_info else None,
            "margin_usage_pct": round(margin_usage_pct, 2) if has_account_info else None,
            "total_open_risk_pct": total_open_risk_pct,
            "consecutive_losses": consecutive_losses,
            "max_consecutive_losses": max_consecutive_losses,
            "max_risk_pct": max_risk_pct,
            "max_daily_drawdown_pct": max_daily_dd,
            "max_positions": max_positions,
            "is_paper": is_paper,
            "strategy_profile": strategy_profile,
            "avg_spread_pips": None,
            "avg_rr_ratio": None,
            "is_weekend": is_weekend,
        }


@risk_router.get("/api/v1/risk/scorecard", tags=["Risk"])
@require_role(Role.VIEWER)
async def get_risk_scorecard(
    symbol: str = Query(default="EURUSD", description="Asset symbol to evaluate against risk gate"),
):
    """Evaluate 22-point deterministic Risk Gate rules scorecard for live telemetry."""
    from monika.application.bootstrap import resolve_shared_risk_gate
    from monika.core.config.settings import load_settings
    from monika.infrastructure.database.db import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        settings = get_dashboard_dependency("settings") or load_settings()
        risk_gate = get_dashboard_dependency("risk_gate") or resolve_shared_risk_gate(settings=settings)
        return await risk_gate.get_current_scorecard(session=session, symbol=symbol.upper())


@risk_router.get("/api/v1/risk/correlation-matrix", tags=["Risk"])
@require_role(Role.VIEWER)
async def get_risk_correlation_matrix():
    """Compute rolling cross-asset correlation matrix and aggregate portfolio heat score."""
    from monika.application.services.portfolio_service import PortfolioService
    from monika.domain.risk.correlation_matrix import DynamicCorrelationMatrix
    from monika.infrastructure.database.db import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        open_positions = await PortfolioService.get_open_positions(session)

        pos_list = [
            {"symbol": p.symbol, "direction": p.direction, "volume": float(p.volume or 0.01)} for p in open_positions
        ]

        active_symbols = list({p.symbol.upper() for p in open_positions if p.symbol})
        default_symbols = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD"]
        for s in default_symbols:
            if s not in active_symbols:
                active_symbols.append(s)

        corr_engine = DynamicCorrelationMatrix()
        matrix = await corr_engine.get_matrix(session, active_symbols)
        heat = corr_engine.calculate_portfolio_heat(pos_list, matrix)

        return {
            "symbols": active_symbols,
            "matrix": matrix,
            "portfolio_heat": heat.get("portfolio_heat", 0.0),
            "status": heat.get("status", "normal"),
            "correlated_pairs": heat.get("correlated_pairs", []),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }


@risk_router.post("/api/v1/actions/override-risk", tags=["Actions"])
@require_role(Role.ADMIN)
async def action_override_risk(payload: OverrideRiskRequest, request: Request):
    """Update dynamic risk parameters in SystemConfig and runtime settings with strict bounds."""
    from monika.application.services.risk_control_service import RiskControlService
    from monika.infrastructure.database.db import AsyncSessionLocal
    from monika.interfaces.dashboard.routes.config import reload_runtime_components

    payload_dict = payload.model_dump(exclude_none=True, exclude={"reason"})
    if not payload.clear_max_risk_usd_cap:
        payload_dict.pop("clear_max_risk_usd_cap", None)

    if not payload_dict:
        return JSONResponse(
            status_code=400, content={"status": "error", "message": "No risk fields provided to override."}
        )

    settings = get_dashboard_dependency("settings")
    try:
        async with AsyncSessionLocal() as session:
            result = await RiskControlService.apply_risk_override(
                session=session,
                payload_dict=payload_dict,
                actor="dashboard",
                reason=payload.reason,
                settings=settings if isinstance(settings, dict) else None,
                reload_fn=reload_runtime_components,
            )
    except Exception as val_err:
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": str(val_err)},
        )

    await broadcast_live_event(
        "risk_override_updated",
        {
            "updated_fields": result["updated"],
            "current_overrides": result["current_overrides"],
            "reason": payload.reason,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )

    return {
        "status": "success",
        "message": result["message"],
        "updated": result["updated"],
        "current_overrides": result["current_overrides"],
        "effective_config": result["current_overrides"],
    }
