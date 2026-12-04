"""Manual Pending Limit/Stop order placement, RiskGate re-evaluated modify, and cancel flows."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import inspect
import logging
from typing import Any, Mapping, Optional

from monika.application.bootstrap import resolve_port
from monika.application.services.trading_service_preview import (
    TradeExecutionResult,
    validate_pending_geometry,
)
from monika.domain.ports.service_trading_store_port import ServiceTradingStorePort
from monika.domain.ports.terminal_store_port import TerminalStorePort
from monika.domain.risk.trade_proposal import TradeProposal

logger = logging.getLogger("Monika.Application.TradingService.Pending")


def _extract_quote_sync_or_async(broker_adapter: Any) -> Any:
    if broker_adapter is None:
        return None
    return getattr(broker_adapter, "get_current_price", None) or getattr(broker_adapter, "get_tick", None)


async def _fetch_quote_best_effort(broker_adapter: Any, sym: str) -> Optional[dict[str, Any]]:
    quote_fn = _extract_quote_sync_or_async(broker_adapter)
    if not callable(quote_fn):
        return None
    try:
        async with asyncio.timeout(3.0):
            raw_q = quote_fn(sym)
            res = await raw_q if inspect.isawaitable(raw_q) else raw_q
        return dict(res) if isinstance(res, Mapping) else None
    except Exception:
        return None


async def _resolve_account_equity(is_paper: bool, risk_gate: Any, broker_adapter: Any) -> Optional[float]:
    if is_paper:
        pt_cfg = (getattr(risk_gate, "settings", None) or {}).get("paper_trading", {}) or {}
        raw_bal = pt_cfg.get("initial_balance")
        if raw_bal is not None:
            try:
                bal_f = float(raw_bal)
                if bal_f > 0.0:
                    return bal_f
            except TypeError, ValueError:
                return None
        return None
    if broker_adapter is not None and hasattr(broker_adapter, "get_account_info"):
        try:
            async with asyncio.timeout(5.0):
                acc_info = await broker_adapter.get_account_info()
            raw_eq = acc_info.get("equity") if isinstance(acc_info, dict) else getattr(acc_info, "equity", None)
            if raw_eq is not None and float(raw_eq) > 0.0:
                return float(raw_eq)
        except Exception as eq_err:
            logger.warning("[TradingService.Pending] Failed to fetch broker equity (fail-closed): %s", eq_err)
    return None


async def _evaluate_pending_risk_gate(
    *,
    session: Any,
    sym: str,
    act: str,
    trigger_price: float,
    stop_loss: float,
    take_profit: Optional[float],
    volume: float,
    is_paper: bool,
    risk_gate: Any,
    broker_adapter: Any,
    latest_analysis: Any,
    exclude_order_id: Optional[str] = None,
) -> tuple[bool, str]:
    if risk_gate is None:
        from monika.application.bootstrap import resolve_shared_risk_gate
        from monika.core.config.settings import load_settings

        rg = resolve_shared_risk_gate(settings=load_settings(), mt5_client=broker_adapter)
    else:
        rg = risk_gate
    if rg is None:
        return False, "RiskGate unavailable (fail-closed)"

    tp_val = 0.0 if (take_profit is None or take_profit <= 0.0) else float(take_profit)
    meta: dict[str, Any] = {
        "source": "TradingService.Pending",
        "manual_operator": True,
        "manual_pending": True,
        "decision_source": "manual",
    }
    if exclude_order_id:
        meta["exclude_order_id"] = exclude_order_id

    proposal = TradeProposal(
        symbol=sym,
        direction="BUY" if act == "BUY" else "SELL",
        entry_price=float(trigger_price),
        stop_loss=float(stop_loss),
        take_profit=tp_val,
        lot_size=float(volume),
        allow_open_tp=(tp_val == 0.0),
        metadata=meta,
    )
    resolved_eq = await _resolve_account_equity(is_paper=is_paper, risk_gate=rg, broker_adapter=broker_adapter)
    eff_analysis = latest_analysis
    if eff_analysis is None and session is not None and hasattr(session, "execute"):
        eff_analysis = await resolve_port(
            "service_trading_store", ServiceTradingStorePort
        ).get_latest_analysis_for_symbol(sym, tx=session)
    verdict = await rg.evaluate_proposal(
        session,
        proposal,
        account_equity=resolved_eq,
        analysis=eff_analysis,
        is_paper=is_paper,
    )
    if not verdict.approved:
        return False, f"Rejected by RiskGate: {', '.join(verdict.rejection_reasons)}"
    return True, "ok"


async def submit_manual_pending_order(
    *,
    session: Any,
    sym: str,
    act: str,
    norm_otype: str,
    volume: float,
    trigger_price: float,
    stop_loss: Optional[float],
    take_profit: Optional[float],
    expiration_utc: Optional[str],
    is_paper: bool,
    actor: str,
    broker_adapter: Any,
    risk_gate: Any,
    latest_analysis: Any,
    next_ticket_fn: Any,
) -> TradeExecutionResult:
    """Validate, pass RiskGate, dispatch live if not paper, and persist Order without creating Position."""
    live_quote = await _fetch_quote_best_effort(broker_adapter, sym)
    exp_dt, geom_err = validate_pending_geometry(
        order_type=norm_otype,
        direction=act,
        trigger_price=trigger_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        market_quote=live_quote,
        expiration_utc=expiration_utc,
    )
    if geom_err is not None or stop_loss is None:
        return TradeExecutionResult(
            success=False,
            symbol=sym,
            action=act,
            volume=volume,
            is_paper=is_paper,
            error_message=geom_err or "Invalid pending order geometry",
        )

    try:
        gate_ok, gate_err = await _evaluate_pending_risk_gate(
            session=session,
            sym=sym,
            act=act,
            trigger_price=trigger_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            volume=volume,
            is_paper=is_paper,
            risk_gate=risk_gate,
            broker_adapter=broker_adapter,
            latest_analysis=latest_analysis,
        )
    except Exception as gate_ex:
        logger.error("[TradingService.Pending] RiskGate evaluation error: %s", gate_ex, exc_info=True)
        return TradeExecutionResult(
            success=False,
            symbol=sym,
            action=act,
            volume=volume,
            is_paper=is_paper,
            error_message=f"RiskGate evaluation failure: {gate_ex}",
        )
    if not gate_ok:
        return TradeExecutionResult(
            success=False,
            symbol=sym,
            action=act,
            volume=volume,
            is_paper=is_paper,
            error_message=gate_err,
        )

    store = resolve_port("terminal_store", TerminalStorePort)
    now = datetime.now(timezone.utc)

    if is_paper:
        sim_ticket = int(next_ticket_fn())
        created = await store.create_manual_pending_order(
            symbol=sym,
            order_type=norm_otype.upper(),
            direction=act,
            trigger_price=trigger_price,
            volume=volume,
            stop_loss=float(stop_loss),
            take_profit=take_profit,
            expiration_utc=exp_dt,
            ticket=sim_ticket,
            is_paper=True,
            reason=f"Paper pending {norm_otype} accepted by RiskGate",
            tx=session,
        )
        await session.commit()
        return TradeExecutionResult(
            success=True,
            ticket=sim_ticket,
            order_id=str(created.get("id") or ""),
            symbol=sym,
            action=norm_otype.upper(),
            volume=volume,
            price=trigger_price,
            is_paper=True,
            execution_time=now,
        )

    if broker_adapter is None:
        return TradeExecutionResult(
            success=False,
            symbol=sym,
            action=act,
            volume=volume,
            is_paper=False,
            error_message="Live execution refused: broker_adapter is unavailable (fail-closed)",
        )

    try:
        place_fn = getattr(broker_adapter, "place_order", None)
        if callable(place_fn):
            place_kwargs: dict[str, Any] = {
                "symbol": sym,
                "direction": act.lower(),
                "volume": volume,
                "price": trigger_price,
                "sl": stop_loss,
                "tp": take_profit,
                "comment": f"Manual:{actor}",
                "order_type": norm_otype,
            }
            if exp_dt is not None:
                place_kwargs["expiration_utc"] = exp_dt
            raw_res = place_fn(**place_kwargs)
        else:
            raw_res = broker_adapter.submit_order(
                {
                    "symbol": sym,
                    "direction": act.lower(),
                    "order_type": norm_otype.upper(),
                    "requested_volume": volume,
                    "requested_price": trigger_price,
                    "sl": stop_loss,
                    "tp": take_profit,
                    "expiration_utc": exp_dt,
                },
                sl=stop_loss,
                tp=take_profit,
                expiration_utc=exp_dt,
                comment=f"Manual:{actor}",
            )
        live_res = await raw_res if inspect.isawaitable(raw_res) else raw_res
        if not live_res:
            return TradeExecutionResult(
                success=False,
                symbol=sym,
                action=act,
                volume=volume,
                is_paper=False,
                error_message="Broker returned empty pending order response",
            )
        if isinstance(live_res, Mapping):
            retcode = live_res.get("retcode")
            ok_flag = bool(live_res.get("success")) or retcode in (10008, 10009)
            if not ok_flag:
                return TradeExecutionResult(
                    success=False,
                    symbol=sym,
                    action=act,
                    volume=volume,
                    is_paper=False,
                    error_message=str(live_res.get("message") or live_res.get("error") or "Broker order rejected"),
                )
            t_raw = live_res.get("ticket") or live_res.get("order")
        else:
            retcode = getattr(live_res, "retcode", None)
            is_succ = getattr(live_res, "success", None)
            if is_succ is False or (retcode is not None and retcode not in (10008, 10009)):
                return TradeExecutionResult(
                    success=False,
                    symbol=sym,
                    action=act,
                    volume=volume,
                    is_paper=False,
                    error_message=str(getattr(live_res, "comment", None) or "Broker pending order rejected"),
                )
            t_raw = getattr(live_res, "order", None) or getattr(live_res, "ticket", None)

        if not t_raw:
            return TradeExecutionResult(
                success=False,
                symbol=sym,
                action=act,
                volume=volume,
                is_paper=False,
                error_message="Broker pending order rejected: missing ticket identifier",
            )
        live_ticket = int(t_raw)
        created = await store.create_manual_pending_order(
            symbol=sym,
            order_type=norm_otype.upper(),
            direction=act,
            trigger_price=trigger_price,
            volume=volume,
            stop_loss=float(stop_loss),
            take_profit=take_profit,
            expiration_utc=exp_dt,
            ticket=live_ticket,
            is_paper=False,
            reason=f"Live pending {norm_otype} accepted by broker",
            tx=session,
        )
        await session.commit()
        return TradeExecutionResult(
            success=True,
            ticket=live_ticket,
            order_id=str(created.get("id") or ""),
            symbol=sym,
            action=norm_otype.upper(),
            volume=volume,
            price=trigger_price,
            is_paper=False,
            execution_time=now,
        )
    except Exception as exc:
        logger.error("[TradingService.Pending] Live pending execution exception: %s", exc, exc_info=True)
        return TradeExecutionResult(
            success=False,
            symbol=sym,
            action=act,
            volume=volume,
            is_paper=False,
            error_message=f"Live pending execution error: {exc}",
        )


async def modify_pending_order(
    *,
    session: Any,
    ticket_or_id: object,
    trigger_price: Optional[float] = None,
    sl: Optional[float] = None,
    tp: Optional[float] = None,
    expiration_utc: Optional[str] = None,
    clear_expiration: bool = False,
    broker_adapter: Any = None,
    risk_gate: Any = None,
    latest_analysis: Any = None,
) -> tuple[int, dict[str, Any]]:
    """Modify active pending order terms after geometry check, RiskGate re-evaluation, and broker dispatch."""
    store = resolve_port("terminal_store", TerminalStorePort)
    existing = await store.get_pending_order(ticket_or_id, tx=session)
    if existing is None or str(existing.get("status")) in ("filled", "rejected", "expired", "cancelled", "interrupted"):
        return 404, {"status": "error", "message": f"Active pending order {ticket_or_id} not found."}

    sym = str(existing["symbol"])
    act = str(existing["direction"]).upper()
    otype = str(existing["order_type"]).lower()
    raw_trig = existing.get("trigger_price")
    new_price = (
        float(trigger_price)
        if trigger_price is not None
        else (float(raw_trig) if isinstance(raw_trig, (int, float)) else 0.0)
    )
    raw_existing_sl = existing.get("sl")
    new_sl = (
        float(sl) if sl is not None else (float(raw_existing_sl) if isinstance(raw_existing_sl, (int, float)) else None)
    )
    raw_existing_tp = existing.get("tp")
    new_tp = (
        float(tp) if tp is not None else (float(raw_existing_tp) if isinstance(raw_existing_tp, (int, float)) else None)
    )
    raw_existing_exp = existing.get("expiration_utc")
    eff_exp_str = (
        None
        if clear_expiration
        else (expiration_utc if expiration_utc is not None else (str(raw_existing_exp) if raw_existing_exp else None))
    )

    live_quote = await _fetch_quote_best_effort(broker_adapter, sym)
    exp_dt, geom_err = validate_pending_geometry(
        order_type=otype,
        direction=act,
        trigger_price=new_price,
        stop_loss=new_sl,
        take_profit=new_tp,
        market_quote=live_quote,
        expiration_utc=eff_exp_str,
    )
    if geom_err is not None or new_sl is None:
        return 422, {"status": "rejected", "message": geom_err or "Invalid pending order geometry"}

    is_paper = bool(existing.get("is_paper", True))
    raw_vol = existing.get("volume")
    vol = float(raw_vol) if isinstance(raw_vol, (int, float)) else 0.0
    gate_ok, gate_err = await _evaluate_pending_risk_gate(
        session=session,
        sym=sym,
        act=act,
        trigger_price=new_price,
        stop_loss=float(new_sl),
        take_profit=new_tp,
        volume=vol,
        is_paper=is_paper,
        risk_gate=risk_gate,
        broker_adapter=broker_adapter,
        latest_analysis=latest_analysis,
        exclude_order_id=str(existing["id"]),
    )
    if not gate_ok:
        return 400, {"status": "rejected", "message": gate_err}

    if not is_paper:
        if broker_adapter is None or not hasattr(broker_adapter, "modify_pending_order"):
            return 503, {"status": "error", "message": "Live broker adapter unavailable for pending order modify."}
        broker_res = await broker_adapter.modify_pending_order(
            existing.get("ticket") or existing["client_order_id"],
            price=new_price,
            sl=new_sl,
            tp=new_tp,
            expiration_utc=exp_dt,
        )
        if not isinstance(broker_res, Mapping) or not broker_res.get("success", False):
            err_msg = str((broker_res or {}).get("error") or "Broker pending order modify failed")
            return 400, {"status": "rejected", "message": err_msg}

    updated = await store.update_pending_order(
        existing["id"],
        trigger_price=new_price,
        sl=new_sl,
        tp=new_tp,
        expiration_utc=exp_dt,
        clear_expiration=clear_expiration,
        tx=session,
    )
    await session.commit()
    return 200, {"status": "ok", "order": updated}


async def cancel_pending_order(
    *,
    session: Any,
    ticket_or_id: object,
    broker_adapter: Any = None,
    reason: str = "Cancelled by operator",
) -> tuple[int, dict[str, Any]]:
    """Cancel an active pending order on broker (when live) and transition DB state to CANCELLED."""
    store = resolve_port("terminal_store", TerminalStorePort)
    existing = await store.get_pending_order(ticket_or_id, tx=session)
    if existing is None or str(existing.get("status")) in ("filled", "rejected", "expired", "cancelled", "interrupted"):
        return 404, {"status": "error", "message": f"Active pending order {ticket_or_id} not found."}

    is_paper = bool(existing.get("is_paper", True))
    if not is_paper:
        if broker_adapter is None or not hasattr(broker_adapter, "cancel_order"):
            return 503, {"status": "error", "message": "Live broker adapter unavailable for pending order cancel."}
        cancel_target = existing.get("ticket") or existing["client_order_id"]
        ok_broker = await broker_adapter.cancel_order(cancel_target)
        if isinstance(ok_broker, Mapping):
            if not ok_broker.get("success", False):
                return 400, {"status": "rejected", "message": str(ok_broker.get("error") or "Broker cancel failed")}
        elif not ok_broker:
            return 400, {"status": "rejected", "message": "Broker rejected pending order cancellation"}

    cancelled = await store.cancel_pending_order(existing["id"], reason=reason, tx=session)
    await session.commit()
    return 200, {"status": "ok", "order": cancelled}


def neutralize_csv_cell(value: object) -> str:
    """Neutralize leading spreadsheet formula characters (`=`, `+`, `-`, `@`, `\\t`, `\\r`) per OWASP."""
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


__all__ = [
    "cancel_pending_order",
    "modify_pending_order",
    "neutralize_csv_cell",
    "submit_manual_pending_order",
]
