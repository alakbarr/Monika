# ==============================================================================
# File: application/services/dashboard_trading_service.py
# ==============================================================================

"""Application facade for Dashboard Trading, Positions, Orders, Risk & Operator Actions."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
import json
import logging
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import select

from monika.core.serialization import fast_json

logger = logging.getLogger("TradingAgent.Application.DashboardTradingService")


def _default_session_factory() -> Any:
    from monika.infrastructure.database.db import AsyncSessionLocal

    return AsyncSessionLocal


def _safe_json(val: Optional[str]) -> Any:
    if not val:
        return None
    try:
        return json.loads(val)
    except Exception:
        return val


class DashboardTradingService:
    """Encapsulates DB, PositionRepository, TradingService, and RiskGate calls for Dashboard routes."""

    @staticmethod
    async def get_positions(
        *,
        status: str = "open",
        limit: int = 50,
        mt5_client: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.repositories import PositionRepository

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            positions = list(await PositionRepository(session).get_recent_positions(limit=limit, status=status))
            current_quotes: Dict[str, dict] = {}
            if mt5_client and status in ("open", "all"):
                for sym in {p.symbol for p in positions if p.symbol and p.status == "open"}:
                    try:
                        quote = await mt5_client.get_current_price(sym)
                        if quote:
                            current_quotes[sym] = quote
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

            results = []
            for p in positions:
                quote = current_quotes.get(p.symbol)
                curr_price = quote.get("bid" if (p.direction or "").lower() == "buy" else "ask") if quote else None
                trailing_data = None
                if p.trailing_override_json:
                    try:
                        trailing_data = fast_json.loads(p.trailing_override_json)
                    except Exception:
                        trailing_data = p.trailing_override_json
                results.append(
                    {
                        "id": p.id,
                        "mt5_ticket": p.mt5_ticket,
                        "symbol": p.symbol,
                        "direction": p.direction,
                        "volume": p.volume,
                        "initial_volume": p.initial_volume,
                        "entry_price": p.entry_price,
                        "price_current": curr_price,
                        "sl": p.sl,
                        "tp": p.tp,
                        "opened_at": p.opened_at.isoformat() if p.opened_at else None,
                        "closed_at": p.closed_at.isoformat() if p.closed_at else None,
                        "status": p.status,
                        "pnl": round(p.pnl, 2) if p.pnl is not None else None,
                        "is_paper": bool(getattr(p, "is_paper", False)),
                        "source_strategy_id": getattr(p, "source_strategy_id", None),
                        "decision_source": getattr(p, "decision_source", None),
                        "pair_group_id": p.pair_group_id,
                        "trailing_override": trailing_data,
                        "mae_pips": p.mae_pips,
                        "mfe_pips": p.mfe_pips,
                        "slippage_pips": p.slippage_pips,
                    }
                )
            return results

    @staticmethod
    async def close_position(
        *,
        ticket: Optional[int],
        position_id: Optional[int],
        volume: Optional[float],
        percentage: Optional[float],
        reason: str,
        exec_svc: Any = None,
        mt5_client: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> tuple[int, Dict[str, Any]]:
        from monika.application.services.trading_service import TradingService
        from monika.domain.risk.position_math import quantize_volume_down
        from monika.domain.risk.position_sizing import get_instrument_spec
        from monika.infrastructure.database.repositories import PositionRepository

        target_ticket = ticket
        target_volume = volume
        factory = session_factory or _default_session_factory()

        async with factory() as session:
            pos_repo = PositionRepository(session)
            if target_ticket is None and position_id is not None:
                pos = await pos_repo.get_by_id(position_id)
                if not pos:
                    return 404, {"status": "error", "message": f"Position {position_id} not found."}
                target_ticket = pos.mt5_ticket
                if percentage is not None and target_volume is None and pos.volume:
                    spec = get_instrument_spec(pos.symbol) if pos.symbol else None
                    raw_vol = float(pos.volume) * (float(percentage) / 100.0)
                    try:
                        target_volume = quantize_volume_down(
                            raw_vol,
                            step=spec.lot_step if (spec and spec.lot_step > 0) else 0.01,
                            min_vol=spec.min_lot if (spec and spec.min_lot > 0) else 0.01,
                            max_vol=spec.max_lot if (spec and spec.max_lot > 0) else 100.0,
                        )
                    except ValueError as vol_err:
                        return 422, {"status": "rejected", "message": str(vol_err)}
                if target_ticket is None and pos.is_paper and exec_svc and hasattr(exec_svc, "close_paper_position"):
                    res = await exec_svc.close_paper_position(
                        session, pos, requested_by="dashboard", reason=reason, volume=target_volume
                    )
                    return 200, {
                        "event": "position_closed",
                        "event_payload": {
                            "ticket": pos.mt5_ticket,
                            "position_id": pos.id,
                            "volume": target_volume,
                            "result": res,
                        },
                        "body": {"status": "success", "result": res},
                    }
            elif target_ticket is not None and percentage is not None and target_volume is None:
                pos = await pos_repo.get_by_ticket(target_ticket)
                if pos and pos.volume:
                    spec = get_instrument_spec(pos.symbol) if pos.symbol else None
                    raw_vol = float(pos.volume) * (float(percentage) / 100.0)
                    try:
                        target_volume = quantize_volume_down(
                            raw_vol,
                            step=spec.lot_step if (spec and spec.lot_step > 0) else 0.01,
                            min_vol=spec.min_lot if (spec and spec.min_lot > 0) else 0.01,
                            max_vol=spec.max_lot if (spec and spec.max_lot > 0) else 100.0,
                        )
                    except ValueError as vol_err:
                        return 422, {"status": "rejected", "message": str(vol_err)}

        if target_ticket is None:
            return 400, {"status": "error", "message": "Must provide ticket or position_id."}

        if exec_svc and hasattr(exec_svc, "close_position_by_ticket"):
            close_kwargs: Dict[str, Any] = {"ticket": target_ticket, "requested_by": "dashboard", "reason": reason}
            if target_volume is not None:
                close_kwargs["volume"] = target_volume
            res = await exec_svc.close_position_by_ticket(**close_kwargs)
        else:
            async with factory() as session:
                ok = await TradingService.close_position(
                    session=session,
                    ticket=target_ticket,
                    reason=reason or "Closed via dashboard",
                    actor="operator:dashboard",
                    broker_adapter=mt5_client,
                    volume=target_volume,
                )
                if not ok:
                    return 404, {"status": "error", "message": f"Ticket {target_ticket} not found."}
                res = {"success": True, "ticket": target_ticket, "note": "Closed via TradingService"}

        return 200, {
            "event": "position_closed",
            "event_payload": {"ticket": target_ticket, "volume": target_volume, "result": res},
            "body": {
                "status": "success" if res.get("success") else "failed",
                "ticket": target_ticket,
                "volume": target_volume,
                "result": res,
            },
        }

    @staticmethod
    async def breakeven_position(
        *,
        ticket: int,
        exec_svc: Any = None,
        mt5_client: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> tuple[int, Dict[str, Any]]:
        from monika.application.services.trading_service import TradingService
        from monika.infrastructure.database.repositories import PositionRepository

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            pos = await PositionRepository(session).get_by_ticket(ticket, open_only=True)
            if not pos:
                return 404, {"status": "error", "message": f"Open position #{ticket} not found."}
            entry_price = float(pos.entry_price or 0.0)
            current_sl = float(pos.sl or 0.0) if pos.sl is not None else None
            dir_clean = (pos.direction or "").lower()
            if current_sl is not None:
                if (dir_clean == "buy" and current_sl >= entry_price) or (
                    dir_clean == "sell" and current_sl <= entry_price
                ):
                    return 200, {"body": {"status": "skipped", "message": f"Position #{ticket} SL already at/past BE."}}
            res = None
            if exec_svc and hasattr(exec_svc, "modify_position_sl_tp"):
                res = await exec_svc.modify_position_sl_tp(
                    ticket=ticket, sl=entry_price, tp=pos.tp, requested_by="dashboard"
                )
                if isinstance(res, dict) and not res.get("success"):
                    return 400, {"status": "error", "message": res.get("error") or "Breakeven rejected"}
            else:
                ok = await TradingService.modify_position(
                    session=session,
                    ticket=ticket,
                    sl=entry_price,
                    tp=pos.tp,
                    actor="dashboard",
                    broker_adapter=mt5_client,
                )
                if not ok:
                    return 400, {"status": "error", "message": f"Failed to move position #{ticket} to breakeven."}

        return 200, {
            "event_payload": {"ticket": ticket, "entry_price": entry_price},
            "body": {
                "status": "success",
                "ticket": ticket,
                "entry_price": entry_price,
                "result": res or {"success": True, "note": "Updated in DB"},
            },
        }

    @staticmethod
    async def bulk_breakeven(
        *,
        only_profit: bool,
        symbol: Optional[str],
        exec_svc: Any = None,
        guardian: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Any:
        from monika.application.services.trading_service import TradingService

        target = exec_svc if (exec_svc and hasattr(exec_svc, "apply_immediate_breakeven")) else guardian
        if target and hasattr(target, "apply_immediate_breakeven"):
            return await target.apply_immediate_breakeven(
                only_profit=only_profit, symbol=symbol, requested_by="dashboard_bulk_be"
            )
        factory = session_factory or _default_session_factory()
        async with factory() as session:
            return await TradingService.bulk_breakeven(session=session, symbol=symbol, actor="dashboard")

    @staticmethod
    async def set_trailing_override(
        *,
        ticket: int,
        override_data: Optional[Dict[str, Any]],
        reset_to_default: bool,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> bool:
        from monika.application.services.trading_service import TradingService

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            pos = await TradingService.set_trailing_override(
                session=session,
                ticket=ticket,
                override_data=override_data,
                reset_to_default=reset_to_default,
                actor="dashboard",
            )
            return bool(pos)

    @staticmethod
    async def close_batch(
        *,
        tickets: Optional[List[int]],
        symbol: Optional[str],
        filter_type: str,
        reason: str,
        exec_svc: Any = None,
        emergency: Any = None,
        mt5_client: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> tuple[int, Dict[str, Any]]:
        from monika.application.services.trading_service import TradingService
        from monika.infrastructure.database.repositories import PositionRepository

        norm_filter = (filter_type or "all").strip().lower()
        norm_filter = {"profit": "profit_only", "loss": "loss_only"}.get(norm_filter, norm_filter)
        if norm_filter not in ("all", "profit_only", "loss_only"):
            return 422, {
                "status": "validation_error",
                "message": f"Invalid filter_type '{filter_type}'. Expected 'all', 'profit_only', or 'loss_only'.",
            }

        factory = session_factory or _default_session_factory()
        target_tickets = list(tickets or [])
        if not target_tickets:
            async with factory() as session:
                open_positions = await PositionRepository(session).get_open_positions(
                    symbol=symbol.upper() if symbol else None
                )
                live_quotes: Dict[str, dict] = {}
                if (
                    norm_filter in ("profit_only", "loss_only")
                    and mt5_client
                    and hasattr(mt5_client, "get_current_price")
                ):
                    for sym in {p.symbol for p in open_positions if getattr(p, "symbol", None)}:
                        try:
                            q = await mt5_client.get_current_price(sym)
                            if q:
                                live_quotes[sym] = q
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")

                def _resolve_pos_pnl(pos_obj: Any) -> Optional[float]:
                    raw_pnl = getattr(pos_obj, "pnl", None)
                    if raw_pnl is not None:
                        return float(raw_pnl)
                    q = live_quotes.get(getattr(pos_obj, "symbol", ""))
                    entry = getattr(pos_obj, "entry_price", None)
                    if q and entry:
                        is_buy = str(getattr(pos_obj, "direction", "") or "").lower() == "buy"
                        px = q.get("bid" if is_buy else "ask")
                        if px is not None:
                            return (float(px) - float(entry)) if is_buy else (float(entry) - float(px))
                    return None

                if norm_filter == "profit_only":
                    open_positions = [
                        p
                        for p in open_positions
                        if (_resolve_pos_pnl(p) or 0.0) > 0.0 and _resolve_pos_pnl(p) is not None
                    ]
                elif norm_filter == "loss_only":
                    open_positions = [
                        p
                        for p in open_positions
                        if (_resolve_pos_pnl(p) or 0.0) < 0.0 and _resolve_pos_pnl(p) is not None
                    ]
                for p in open_positions:
                    if p.mt5_ticket is not None:
                        target_tickets.append(p.mt5_ticket)

        if not target_tickets:
            return 400, {"status": "error", "message": "No matching open positions found for batch close."}

        eff_emergency = emergency or exec_svc
        if eff_emergency and hasattr(eff_emergency, "close_positions_batch"):
            res = await eff_emergency.close_positions_batch(
                tickets=target_tickets,
                requested_by="dashboard_batch_close",
                reason=reason or "Batch close via Dashboard",
            )
        else:
            async with factory() as session:
                res = await TradingService.close_positions_batch(
                    session=session,
                    tickets=target_tickets,
                    reason=reason or "Batch close via Dashboard",
                    actor="dashboard",
                    broker_adapter=mt5_client,
                )
        return 200, {"tickets": target_tickets, "result": res}

    @staticmethod
    async def modify_position(
        *,
        ticket: int,
        sl: Optional[float],
        tp: Optional[float],
        exec_svc: Any = None,
        mt5_client: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> tuple[int, Dict[str, Any]]:
        from monika.application.services.trading_service import TradingService

        if exec_svc and hasattr(exec_svc, "modify_position_sl_tp"):
            res = await exec_svc.modify_position_sl_tp(ticket=ticket, sl=sl, tp=tp, requested_by="dashboard")
            if not isinstance(res, dict) or not res.get("success", False):
                err_msg = (
                    res.get("error") if isinstance(res, dict) else None
                ) or f"Modification rejected for #{ticket}"
                return (404 if "not found" in err_msg.lower() else 400), {"status": "error", "message": err_msg}
            return 200, res

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            ok = await TradingService.modify_position(
                session=session, ticket=ticket, sl=sl, tp=tp, actor="dashboard", broker_adapter=mt5_client
            )
            if not ok:
                return 400, {
                    "status": "error",
                    "message": f"Modification rejected for position #{ticket} (not found or monotonic SL guard).",
                }
        return 200, {"success": True, "ticket": ticket, "note": "Updated via TradingService"}

    @staticmethod
    async def get_orders(
        *,
        limit: int = 30,
        action: Optional[str] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.application.services.portfolio_service import PortfolioService

        factory = session_factory or _default_session_factory()
        async with factory() as session:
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

    @staticmethod
    async def preview_manual_order(
        *,
        symbol: str,
        direction: str,
        volume: float,
        entry_price: float,
        sl: Optional[float],
        tp: Optional[float],
        is_paper: bool,
        mt5_client: Any = None,
        risk_gate: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.application.services.trading_service import TradingService

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            preview = await TradingService.preview_manual_order(
                session=session,
                symbol=symbol,
                action=direction,
                volume=volume,
                entry_price=entry_price,
                stop_loss=sl,
                take_profit=tp,
                is_paper=is_paper,
                broker_adapter=mt5_client,
                risk_gate=risk_gate,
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

    @staticmethod
    async def submit_manual_order(
        *,
        symbol: str,
        direction: str,
        volume: float,
        entry_price: float,
        sl: float,
        tp: Optional[float],
        is_paper: bool,
        preview_token: str,
        token_expires_at: Optional[float],
        mt5_client: Any = None,
        risk_gate: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Any:
        from monika.application.services.trading_service import TradingService

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            return await TradingService.submit_order(
                session=session,
                symbol=symbol,
                action=direction,
                volume=volume,
                entry_price=entry_price,
                stop_loss=sl,
                take_profit=tp,
                is_paper=is_paper,
                preview_token=preview_token,
                token_expires_at=token_expires_at,
                actor="operator:dashboard",
                broker_adapter=mt5_client,
                risk_gate=risk_gate,
                require_preview_token=True,
            )

    @staticmethod
    async def get_risk(
        *,
        mt5_client: Any = None,
        settings: Optional[Dict[str, Any]] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.domain.risk.position_math import compute_proposal_risk_metrics
        from monika.domain.risk.position_sizing import get_instrument_spec
        from monika.infrastructure.database.models import PaperTradeRecord, RiskState
        from monika.infrastructure.database.repositories import PositionRepository

        cfg = settings if isinstance(settings, dict) else {}
        trading_risk = cfg.get("trading", {}).get("risk", {})
        max_risk_pct = float(trading_risk.get("risk_percent_per_trade", 1.0))
        max_daily_dd = float(trading_risk.get("max_daily_drawdown_percent", 4.0))
        max_positions = int(trading_risk.get("max_concurrent_positions", 5))
        trading_cfg = cfg.get("trading", {})
        pt_cfg = trading_cfg.get("paper_trading") or cfg.get("paper_trading") or {}
        is_paper = bool(pt_cfg.get("enabled", True)) if isinstance(pt_cfg, dict) else True
        strategy_profile = str(trading_cfg.get("strategy_profile") or "ai_only")
        now_utc = datetime.now(timezone.utc)
        is_weekend = now_utc.weekday() >= 5

        account_info = None
        if mt5_client and hasattr(mt5_client, "get_account_info"):
            try:
                account_info = await mt5_client.get_account_info()
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            today_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
            risk = (
                await session.execute(
                    select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
                )
            ).scalar_one_or_none()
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
                if row.exit_reason == "sl_hit" or (row.pnl_pct or 0.0) < 0:
                    consecutive_losses += 1
                else:
                    break
            open_positions = list(await PositionRepository(session).get_open_positions())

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

    @staticmethod
    async def get_risk_scorecard(
        *,
        symbol: str,
        settings: Optional[Dict[str, Any]] = None,
        risk_gate: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.application.bootstrap import resolve_shared_risk_gate
        from monika.core.config.settings import load_settings

        eff_settings = settings or load_settings()
        eff_gate = risk_gate or resolve_shared_risk_gate(settings=eff_settings)
        factory = session_factory or _default_session_factory()
        async with factory() as session:
            return dict(await eff_gate.get_current_scorecard(session=session, symbol=symbol.upper()))

    @staticmethod
    async def get_risk_correlation_matrix(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.application.services.portfolio_service import PortfolioService
        from monika.domain.risk.correlation_matrix import DynamicCorrelationMatrix

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            open_positions = await PortfolioService.get_open_positions(session)
            pos_list = [
                {"symbol": p.symbol, "direction": p.direction, "volume": float(p.volume or 0.01)}
                for p in open_positions
            ]
            active_symbols = list({p.symbol.upper() for p in open_positions if p.symbol})
            for s in ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD"):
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

    @staticmethod
    async def record_tactical_directive(
        *,
        title: str,
        summary: str,
        target_cycle: str,
        affected_symbols: str,
        activity_category: Optional[str] = None,
        activity_description: Optional[str] = None,
        activity_actor: str = "operator",
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> datetime:
        from monika.infrastructure.database.models import ActivityLog, UserMarketIntel, _utcnow

        now = _utcnow()
        factory = session_factory or _default_session_factory()
        async with factory() as session:
            session.add(
                UserMarketIntel(
                    telegram_user_id="operator_dashboard",
                    intel_type="tactical_directive",
                    title=title,
                    summary=summary,
                    directive="neutral",
                    target_cycle=target_cycle,
                    affected_symbols=affected_symbols,
                    is_active=True,
                    created_at=now,
                )
            )
            if activity_category and activity_description:
                session.add(
                    ActivityLog(category=activity_category, description=activity_description, actor=activity_actor)
                )
            await session.commit()
        return now

    @staticmethod
    async def unsuspend_symbols(
        *,
        symbol: Optional[str] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[str]:
        from monika.application.analytics.paper_tracker import PaperTracker

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            tracker = PaperTracker()
            if not symbol or str(symbol).upper() == "ALL":
                return list(await tracker.unsuspend_all(session))
            sym_upper = str(symbol).strip().upper()
            ok = await tracker.unsuspend_symbol(session, sym_upper)
            return [sym_upper] if ok else []

    @staticmethod
    async def approve_trade(
        *,
        trade_id: int,
        exec_svc: Any = None,
        risk_gate: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> tuple[int, Dict[str, Any]]:
        from monika.infrastructure.database.models import ActivityLog, AssetAnalysis, TradeTrigger

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            trigger = (
                await session.execute(select(TradeTrigger).where(TradeTrigger.id == trade_id))
            ).scalar_one_or_none()
            if trigger:
                if getattr(trigger, "status", None) not in (None, "pending", "pending_approval"):
                    return 409, {
                        "status": "rejected",
                        "message": f"TradeTrigger #{trade_id} is already in state '{trigger.status}'.",
                    }
                if risk_gate and hasattr(risk_gate, "is_trading_paused") and await risk_gate.is_trading_paused(session):
                    return 400, {"status": "rejected", "message": "Trading is paused by RiskGate."}
                exec_res_info: Dict[str, Any] = {}
                analysis_id_raw = getattr(trigger, "asset_analysis_id", None)
                if exec_svc and hasattr(exec_svc, "execute_by_analysis_id") and analysis_id_raw is not None:
                    exec_res = await exec_svc.execute_by_analysis_id(int(analysis_id_raw))
                    if not getattr(exec_res, "executed", False):
                        reasons = "; ".join(getattr(exec_res, "risk_rejection_reasons", []) or []) or getattr(
                            exec_res, "mt5_error", "Rejected by RiskGate"
                        )
                        return 400, {"status": "rejected", "message": f"TradeTrigger #{trade_id} blocked: {reasons}"}
                    trigger.status = "fired"
                    exec_res_info = {"executed": True, "ticket": getattr(exec_res, "mt5_ticket", None)}
                else:
                    trigger.status = "approved"
                trigger.fired_at = datetime.now(timezone.utc)
                session.add(
                    ActivityLog(
                        category="trading",
                        description=f"TradeTrigger #{trade_id} {trigger.status} via Dashboard",
                        actor="dashboard",
                        related_id=trade_id,
                    )
                )
                await session.commit()
                return 200, {
                    "type": "TradeTrigger",
                    "event_payload": {"trade_id": trade_id, "type": "TradeTrigger", "status": trigger.status},
                    "body": {
                        "status": "success",
                        "type": "TradeTrigger",
                        "id": trade_id,
                        "message": f"TradeTrigger #{trade_id} {trigger.status}.",
                        **exec_res_info,
                    },
                }

            analysis = (
                await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == trade_id))
            ).scalar_one_or_none()

        if not analysis:
            return 404, {"status": "error", "message": f"No pending trade or trigger found with ID {trade_id}."}
        if analysis.decision not in ("buy", "sell"):
            return 400, {
                "status": "rejected",
                "message": f"AssetAnalysis #{trade_id} has non-tradeable decision '{analysis.decision}'.",
            }

        async with factory() as session:
            analysis_db = (
                await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == trade_id))
            ).scalar_one_or_none()
            if exec_svc and analysis_db:
                exec_result = await exec_svc.execute_analysis(session, analysis_db)
                await session.commit()
                res_dict = {
                    "executed": exec_result.executed,
                    "ticket": exec_result.mt5_ticket,
                    "price": exec_result.executed_price,
                    "lots": exec_result.executed_lots,
                    "error": exec_result.mt5_error,
                }
            elif analysis_db:
                analysis_db.execution_status = "approved_manual"
                await session.commit()
                res_dict = {"executed": False, "note": "Marked approved_manual (standalone mode)"}
            else:
                return 404, {"status": "error", "message": f"AssetAnalysis #{trade_id} missing."}

        return 200, {
            "type": "AssetAnalysis",
            "event_payload": {"trade_id": trade_id, "type": "AssetAnalysis", "result": res_dict},
            "body": {"status": "success", "type": "AssetAnalysis", "id": trade_id, "execution": res_dict},
        }
