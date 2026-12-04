"""MT5 pending order modification operation (TRADE_ACTION_MODIFY + ORDER_TIME_SPECIFIED)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from monika.domain.risk.position_math import quantize_price
from monika.infrastructure.brokers.mt5._history_helpers import _to_mt5_server_dt
from monika.infrastructure.brokers.mt5.constants import logger
from monika.infrastructure.brokers.mt5.primitives import format_mt5_error


def _modify_pending_order(
    ticket: Any,
    price: Optional[float] = None,
    sl: Optional[float] = None,
    tp: Optional[float] = None,
    expiration_utc: Optional[datetime] = None,
    broker_utc_offset_seconds: int = 0,
) -> dict[str, Any]:
    """Modify trigger price, SL, TP, or expiration on an active pending order via TRADE_ACTION_MODIFY."""
    import MetaTrader5 as _mt5

    mt5: Any = _mt5

    try:
        ticket_id = int(str(ticket).strip())
    except ValueError, TypeError:
        logger.warning(f"Failed to parse pending order ticket: {ticket!r}")
        return {"success": False, "error": f"Invalid ticket: {ticket}", "retcode": -1}

    existing = mt5.orders_get(ticket=ticket_id)
    if not existing:
        return {"success": False, "error": f"Pending order {ticket_id} not found", "retcode": -1}

    current = existing[0]
    info = mt5.symbol_info(current.symbol)
    tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0) if info is not None else 0.0
    digits = int(getattr(info, "digits", 5) or 5) if info is not None else 5

    def _norm(val: Optional[float], fallback: float) -> float:
        raw = float(val) if val is not None else float(fallback)
        return float(quantize_price(raw, tick_size=tick_size, digits=digits)) if raw > 0.0 else 0.0

    new_price = _norm(price, float(getattr(current, "price_open", 0.0) or 0.0))
    new_sl = _norm(sl, float(getattr(current, "sl", 0.0) or 0.0))
    new_tp = _norm(tp, float(getattr(current, "tp", 0.0) or 0.0))

    request: dict[str, Any] = {
        "action": getattr(mt5, "TRADE_ACTION_MODIFY", 7),
        "order": ticket_id,
        "symbol": current.symbol,
        "price": new_price,
        "sl": new_sl,
        "tp": new_tp,
        "magic": int(getattr(current, "magic", 20250101) or 20250101),
    }
    if expiration_utc is not None:
        exp_utc = (
            expiration_utc.astimezone(timezone.utc)
            if expiration_utc.tzinfo is not None
            else expiration_utc.replace(tzinfo=timezone.utc)
        )
        server_dt = _to_mt5_server_dt(exp_utc, int(broker_utc_offset_seconds or 0))
        request["type_time"] = getattr(mt5, "ORDER_TIME_SPECIFIED", 2)
        request["expiration"] = int(server_dt.timestamp())

    result = mt5.order_send(request)
    if result is None:
        return {"success": False, "error": str(mt5.last_error()), "retcode": -1}

    done_code = getattr(mt5, "TRADE_RETCODE_DONE", 10009)
    placed_code = getattr(mt5, "TRADE_RETCODE_PLACED", 10008)
    no_changes_code = getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025)
    res_retcode = getattr(result, "retcode", -1)
    success = res_retcode in (done_code, placed_code, no_changes_code, 10008, 10009, 10025)
    return {
        "success": success,
        "ticket": ticket_id,
        "price": new_price,
        "sl": new_sl,
        "tp": new_tp,
        "error": None if success else format_mt5_error(res_retcode, getattr(result, "comment", "")),
        "retcode": res_retcode,
    }


__all__ = ["_modify_pending_order"]
