"""
Risk overview, correlation matrix, tactical directives, and trade approval operations
for DashboardTradingService.
Extracted from dashboard_trading_service.py to keep each module below 680 physical lines.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
import logging
from typing import Any, Callable, Dict, List, Optional

from monika.core.container import (
    resolve_port,
    resolve_shared_risk_gate,
)
from monika.domain.ports.service_dashboard_store_port import ServiceDashboardTradingStorePort
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort

logger = logging.getLogger("TradingAgent.Application.DashboardTradingService")


def _trading_store() -> ServiceDashboardTradingStorePort:
    return resolve_port("service_dashboard_trading_store", ServiceDashboardTradingStorePort)


def _op_store() -> ServiceOperatorStorePort:
    return resolve_port("service_operator_store", ServiceOperatorStorePort)


def _default_session_factory() -> Any:
    return _op_store().get_tx_factory()


async def get_risk(
    *,
    mt5_client: Any = None,
    settings: Optional[Dict[str, Any]] = None,
    session_factory: Optional[Callable[[], Any]] = None,
    trading_store_fn: Optional[Callable[[], ServiceDashboardTradingStorePort]] = None,
) -> Dict[str, Any]:
    from monika.domain.risk.position_math import compute_proposal_risk_metrics
    from monika.domain.risk.position_sizing import get_instrument_spec

    store = (trading_store_fn or _trading_store)()
    cfg = settings if isinstance(settings, dict) else {}
    trading_risk = cfg.get("trading", {}).get("risk", {})
    max_risk_pct = float(trading_risk.get("risk_percent_per_trade", 1.0))
    max_daily_dd = float(trading_risk.get("max_daily_drawdown_percent", 4.0))
    max_positions = int(trading_risk.get("max_concurrent_positions", 5))
    from monika.core.config.trading_mode import resolve_trading_mode

    trading_cfg = cfg.get("trading", {})
    is_paper = resolve_trading_mode(cfg).is_paper
    strategy_profile = str(trading_cfg.get("strategy_profile") or "ai_only")
    now_utc = datetime.now(timezone.utc)
    is_weekend = now_utc.weekday() >= 5

    account_info = None
    if mt5_client and hasattr(mt5_client, "get_account_info"):
        try:
            account_info = await mt5_client.get_account_info()
        except Exception as exc:
            logger.debug("Dashboard risk approval equity probe skipped: %s", exc)

    today_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    raw = await store.fetch_risk_overview_records(
        today_start=today_start,
        tx_opener=session_factory or _default_session_factory(),
    )
    risk: Any = raw.get("risk")
    raw_closed = raw.get("recent_closed")
    recent_closed: List[Any] = list(raw_closed) if isinstance(raw_closed, list) else []
    raw_open = raw.get("open_positions")
    open_positions: List[Any] = list(raw_open) if isinstance(raw_open, list) else []
    consecutive_losses = 0
    for exit_reason, pnl_pct in recent_closed:
        if exit_reason == "sl_hit" or (pnl_pct or 0.0) < 0:
            consecutive_losses += 1
        else:
            break

    active_pos_count = len(open_positions)
    equity = balance = margin_used = margin_free = margin_level_pct = margin_usage_pct = 0.0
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
            "total_open_risk_pct": _compute_actual_open_risk_pct(equity if equity > 0 else None),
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
    from monika.core import paths as core_paths
    from monika.core.security.estop import is_estop_active

    disk_kill_active = is_estop_active() or (core_paths.get_data_dir() / "kill_switch.flag").exists()
    risk_paused = bool(risk.trading_paused) or disk_kill_active
    risk_reason = risk.reason or ("Emergency kill switch active" if disk_kill_active else None)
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
        "trading_paused": risk_paused,
        "reason": risk_reason,
        "margin_used": round(margin_used, 2) if has_account_info else None,
        "margin_free": round(margin_free, 2) if has_account_info else None,
        "margin_level_pct": round(margin_level_pct, 2) if has_account_info else None,
        "margin_usage_pct": round(margin_usage_pct, 2) if has_account_info else None,
        "total_open_risk_pct": _compute_actual_open_risk_pct(verified_eq),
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


_DEFAULT_FALLBACK_SYMBOLS: tuple[str, ...] = ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD")
_PREFERRED_CORRELATION_ANCHORS: tuple[str, ...] = (
    "US500",
    "XAUUSD",
    "BTCUSD",
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "US100",
    "EURJPY",
    "GBPJPY",
)


def _resolve_configured_universe(settings: Optional[Dict[str, Any]]) -> List[str]:
    trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
    raw = trading_cfg.get("asset_universe") or trading_cfg.get("symbols") or [] if isinstance(trading_cfg, dict) else []
    out: List[str] = []
    seen: set[str] = set()
    if isinstance(raw, (list, tuple)):
        for item in raw:
            sym = str(item).strip().upper()
            if sym and sym not in seen:
                seen.add(sym)
                out.append(sym)
    return out


def _resolve_default_risk_symbol(settings: Optional[Dict[str, Any]], open_positions: List[Any]) -> str:
    for pos in open_positions:
        raw = getattr(pos, "symbol", None)
        sym = str(raw).strip().upper() if raw else ""
        if sym:
            return sym
    configured = _resolve_configured_universe(settings)
    return configured[0] if configured else _DEFAULT_FALLBACK_SYMBOLS[0]


def _resolve_correlation_symbols(
    settings: Optional[Dict[str, Any]],
    open_positions: List[Any],
    *,
    max_baseline: int = 5,
) -> List[str]:
    active: List[str] = []
    seen: set[str] = set()
    for pos in open_positions:
        raw = getattr(pos, "symbol", None)
        sym = str(raw).strip().upper() if raw else ""
        if sym and sym not in seen:
            seen.add(sym)
            active.append(sym)
    configured = _resolve_configured_universe(settings)
    if configured:
        candidates = [s for s in _PREFERRED_CORRELATION_ANCHORS if s in configured] + [
            s for s in configured if s not in _PREFERRED_CORRELATION_ANCHORS
        ]
    else:
        candidates = list(_DEFAULT_FALLBACK_SYMBOLS)
    target_len = max(max_baseline, len(active))
    for sym in candidates:
        if len(active) >= target_len:
            break
        if sym not in seen:
            seen.add(sym)
            active.append(sym)
    return active


async def get_risk_scorecard(
    *,
    symbol: Optional[str] = None,
    settings: Optional[Dict[str, Any]] = None,
    risk_gate: Any = None,
    session_factory: Optional[Callable[[], Any]] = None,
    op_store_fn: Optional[Callable[[], ServiceOperatorStorePort]] = None,
) -> Dict[str, Any]:
    from monika.application.services.portfolio_service import PortfolioService
    from monika.core.config.settings import load_settings

    op_store = (op_store_fn or _op_store)()
    eff_settings = settings or load_settings()
    eff_gate = risk_gate or resolve_shared_risk_gate(settings=eff_settings)
    req_symbol = (symbol or "").strip().upper()
    async with op_store.open_tx(tx_opener=session_factory or _default_session_factory()) as session:
        if req_symbol:
            eff_symbol = req_symbol
        else:
            open_positions = await PortfolioService.get_open_positions(session)
            eff_symbol = _resolve_default_risk_symbol(eff_settings, list(open_positions))
        return dict(await eff_gate.get_current_scorecard(session=session, symbol=eff_symbol))


async def get_risk_correlation_matrix(
    *,
    settings: Optional[Dict[str, Any]] = None,
    session_factory: Optional[Callable[[], Any]] = None,
    op_store_fn: Optional[Callable[[], ServiceOperatorStorePort]] = None,
) -> Dict[str, Any]:
    from monika.application.services.portfolio_service import PortfolioService
    from monika.core.config.settings import load_settings
    from monika.domain.risk.correlation_matrix import DynamicCorrelationMatrix

    op_store = (op_store_fn or _op_store)()
    eff_settings = settings or load_settings()
    async with op_store.open_tx(tx_opener=session_factory or _default_session_factory()) as session:
        open_positions = await PortfolioService.get_open_positions(session)
        pos_list = [
            {"symbol": p.symbol, "direction": p.direction, "volume": float(p.volume or 0.01)} for p in open_positions
        ]
        active_symbols = _resolve_correlation_symbols(eff_settings, list(open_positions))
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


async def approve_trade(
    *,
    trade_id: int,
    exec_svc: Any = None,
    risk_gate: Any = None,
    session_factory: Optional[Callable[[], Any]] = None,
    trading_store_fn: Optional[Callable[[], ServiceDashboardTradingStorePort]] = None,
    op_store_fn: Optional[Callable[[], ServiceOperatorStorePort]] = None,
) -> tuple[int, Dict[str, Any]]:
    store = (trading_store_fn or _trading_store)()
    op_store = (op_store_fn or _op_store)()

    async with op_store.open_tx(tx_opener=session_factory or _default_session_factory()) as session:
        trigger: Any = await store.get_trade_trigger_by_id(trade_id, tx=session)
        if trigger:
            if getattr(trigger, "status", None) not in (None, "pending", "pending_approval"):
                return 409, {
                    "status": "rejected",
                    "message": f"TradeTrigger #{trade_id} is already in state '{trigger.status}'.",
                }
            if risk_gate and hasattr(risk_gate, "is_trading_paused") and await risk_gate.is_trading_paused(session):
                return 400, {"status": "rejected", "message": "Trading is paused by RiskGate."}
            claim_fn = getattr(store, "claim_trigger_for_approval", None)
            commit_fn = getattr(session, "commit", None)
            prior_status = str(getattr(trigger, "status", None) or "pending_approval")
            if callable(claim_fn):
                import inspect as _inspect

                claim_res = claim_fn(
                    trade_id=trade_id,
                    allowed_statuses=("pending", "pending_approval"),
                    new_status="executing",
                    tx=session,
                )
                claimed = bool(await claim_res if _inspect.isawaitable(claim_res) else claim_res)
                if not claimed:
                    return 409, {
                        "status": "rejected",
                        "message": f"TradeTrigger #{trade_id} is already being processed or executed.",
                    }
                if callable(commit_fn):
                    cm_res = commit_fn()
                    if _inspect.isawaitable(cm_res):
                        await cm_res
            exec_res_info: Dict[str, Any] = {}
            analysis_id_raw = getattr(trigger, "asset_analysis_id", None)
            if exec_svc and hasattr(exec_svc, "execute_by_analysis_id") and analysis_id_raw is not None:
                try:
                    exec_res = await exec_svc.execute_by_analysis_id(int(analysis_id_raw))
                except Exception:
                    if callable(claim_fn):
                        import inspect as _inspect

                        rb_res = claim_fn(
                            trade_id=trade_id,
                            allowed_statuses=("executing",),
                            new_status=prior_status,
                            tx=session,
                        )
                        if _inspect.isawaitable(rb_res):
                            await rb_res
                        if callable(commit_fn):
                            cm_res = commit_fn()
                            if _inspect.isawaitable(cm_res):
                                await cm_res
                    raise
                if not getattr(exec_res, "executed", False):
                    if callable(claim_fn):
                        import inspect as _inspect

                        rb_res = claim_fn(
                            trade_id=trade_id,
                            allowed_statuses=("executing",),
                            new_status=prior_status,
                            tx=session,
                        )
                        if _inspect.isawaitable(rb_res):
                            await rb_res
                        if callable(commit_fn):
                            cm_res = commit_fn()
                            if _inspect.isawaitable(cm_res):
                                await cm_res
                    reasons = "; ".join(getattr(exec_res, "risk_rejection_reasons", []) or []) or getattr(
                        exec_res, "mt5_error", "Rejected by RiskGate"
                    )
                    return 400, {"status": "rejected", "message": f"TradeTrigger #{trade_id} blocked: {reasons}"}
                new_status = "fired"
                exec_res_info = {"executed": True, "ticket": getattr(exec_res, "mt5_ticket", None)}
            else:
                new_status = "approved"
            await store.finalize_trigger_approval(
                trigger=trigger,
                new_status=new_status,
                fired_at=datetime.now(timezone.utc),
                trade_id=trade_id,
                tx=session,
            )
            return 200, {
                "type": "TradeTrigger",
                "event_payload": {"trade_id": trade_id, "type": "TradeTrigger", "status": new_status},
                "body": {
                    "status": "success",
                    "type": "TradeTrigger",
                    "id": trade_id,
                    "message": f"TradeTrigger #{trade_id} {new_status}.",
                    **exec_res_info,
                },
            }

        analysis: Any = await store.get_asset_analysis_by_id(trade_id, tx=session)

    if not analysis:
        return 404, {"status": "error", "message": f"No pending trade or trigger found with ID {trade_id}."}
    if analysis.decision not in ("buy", "sell"):
        return 400, {
            "status": "rejected",
            "message": f"AssetAnalysis #{trade_id} has non-tradeable decision '{analysis.decision}'.",
        }

    async with op_store.open_tx(tx_opener=session_factory or _default_session_factory()) as session:
        sess: Any = session
        analysis_db: Any = await store.get_asset_analysis_by_id(trade_id, tx=session)
        if exec_svc and analysis_db:
            exec_result = await exec_svc.execute_analysis(session, analysis_db)
            await sess.commit()
            res_dict = {
                "executed": exec_result.executed,
                "ticket": exec_result.mt5_ticket,
                "price": exec_result.executed_price,
                "lots": exec_result.executed_lots,
                "error": exec_result.mt5_error,
            }
        elif analysis_db:
            analysis_db.execution_status = "approved_manual"
            await sess.commit()
            res_dict = {"executed": False, "note": "Marked approved_manual (standalone mode)"}
        else:
            return 404, {"status": "error", "message": f"AssetAnalysis #{trade_id} missing."}

    return 200, {
        "type": "AssetAnalysis",
        "event_payload": {"trade_id": trade_id, "type": "AssetAnalysis", "result": res_dict},
        "body": {"status": "success", "type": "AssetAnalysis", "id": trade_id, "execution": res_dict},
    }
