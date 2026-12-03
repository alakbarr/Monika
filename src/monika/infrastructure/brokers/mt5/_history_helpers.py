"""Pure MT5 deal/order dict normalizers and server-time offset conversion helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

_DEAL_REASON_LABELS: dict[int, str] = {
    0: "client",
    1: "mobile",
    2: "web",
    3: "expert",
    4: "sl",
    5: "tp",
    6: "so",
    7: "rollover",
    8: "vmargin",
    9: "split",
}

_DEAL_ENTRY_LABELS: dict[int, str] = {
    0: "in",
    1: "out",
    2: "inout",
    3: "out_by",
}


def _to_mt5_server_dt(dt: Optional[datetime], offset_s: int) -> datetime:
    """Shift a UTC (or naive-treated-as-UTC) datetime into naive broker-server wall time."""
    base = dt if dt is not None else datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    else:
        base = base.astimezone(timezone.utc)
    shifted = base + timedelta(seconds=offset_s)
    return shifted.replace(tzinfo=None)


def _normalize_mt5_deal_dict(d: Any, offset_s: int) -> dict[str, Any]:
    """Normalize an MT5 TradeDeal tuple/struct into a plain UTC-timestamped dictionary."""
    if isinstance(d, dict):
        return dict(d)
    raw_time = getattr(d, "time", 0) or 0
    reason_code = getattr(d, "reason", None)
    entry_code = getattr(d, "entry", None)
    deal_type = getattr(d, "type", None)
    try:
        r_int = int(reason_code) if reason_code is not None and not isinstance(reason_code, bool) else -1
    except TypeError, ValueError:
        r_int = -1
    try:
        e_int = int(entry_code) if entry_code is not None and not isinstance(entry_code, bool) else -1
    except TypeError, ValueError:
        e_int = -1
    return {
        "ticket": getattr(d, "ticket", None),
        "order": getattr(d, "order", None),
        "position_id": getattr(d, "position_id", None),
        "symbol": getattr(d, "symbol", ""),
        "type": deal_type,
        "type_label": "buy"
        if deal_type == 0
        else ("sell" if deal_type == 1 else ("balance" if deal_type == 2 else str(deal_type))),
        "entry": entry_code,
        "entry_label": _DEAL_ENTRY_LABELS.get(e_int, str(entry_code)),
        "volume": getattr(d, "volume", 0.0),
        "price": getattr(d, "price", 0.0),
        "profit": getattr(d, "profit", 0.0),
        "commission": getattr(d, "commission", 0.0),
        "swap": getattr(d, "swap", 0.0),
        "fee": getattr(d, "fee", 0.0),
        "reason": reason_code,
        "reason_label": _DEAL_REASON_LABELS.get(r_int, str(reason_code)),
        "magic": getattr(d, "magic", 0),
        "comment": getattr(d, "comment", ""),
        "time": datetime.fromtimestamp(float(raw_time) - offset_s, tz=timezone.utc).isoformat() if raw_time else None,
    }


def _normalize_mt5_order_dict(o: Any, offset_s: int) -> dict[str, Any]:
    """Normalize an MT5 Order struct into a plain UTC-timestamped dictionary."""
    if isinstance(o, dict):
        return dict(o)
    raw_setup = getattr(o, "time_setup", 0) or 0
    raw_done = getattr(o, "time_done", 0) or 0
    return {
        "ticket": getattr(o, "ticket", None),
        "position_id": getattr(o, "position_id", None),
        "symbol": getattr(o, "symbol", ""),
        "type": getattr(o, "type", None),
        "state": getattr(o, "state", None),
        "volume_initial": getattr(o, "volume_initial", 0.0),
        "volume_current": getattr(o, "volume_current", 0.0),
        "price_open": getattr(o, "price_open", 0.0),
        "price_current": getattr(o, "price_current", 0.0),
        "sl": getattr(o, "sl", None),
        "tp": getattr(o, "tp", None),
        "magic": getattr(o, "magic", 0),
        "comment": getattr(o, "comment", ""),
        "time_setup": datetime.fromtimestamp(float(raw_setup) - offset_s, tz=timezone.utc).isoformat()
        if raw_setup
        else None,
        "time_done": datetime.fromtimestamp(float(raw_done) - offset_s, tz=timezone.utc).isoformat()
        if raw_done
        else None,
    }
