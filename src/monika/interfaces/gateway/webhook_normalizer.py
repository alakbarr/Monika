"""
TradingView Webhook Payload Normalizer (Fail-Closed Numeric & Direction Extraction).
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, Optional, Union


def normalize_tradingview_payload(raw_data: Union[dict, str, bytes]) -> Dict[str, Any]:
    """
    Normalizes a TradingView Pine Script webhook alert payload into Monika's standard trade_signal structure.
    Fail-closed on missing symbol, unknown action, or non-positive/invalid volume.
    """
    data: dict[str, Any] = {}
    if isinstance(raw_data, bytes):
        raw_str = raw_data.decode("utf-8", errors="replace").strip()
    elif isinstance(raw_data, str):
        raw_str = raw_data.strip()
    elif isinstance(raw_data, dict):
        raw_str = ""
        data = dict(raw_data)
    else:
        raw_str = str(raw_data)

    if raw_str:
        try:
            parsed = json.loads(raw_str)
            data = parsed if isinstance(parsed, dict) else {"message": str(parsed)}
        except Exception:
            data = {}
            for line in raw_str.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    k, v = line.split("=", 1)
                    data[k.strip().lower()] = v.strip()
                elif ":" in line:
                    k, v = line.split(":", 1)
                    data[k.strip().lower()] = v.strip()
                else:
                    data.setdefault("comment_lines", []).append(line)
            if "comment_lines" in data:
                data["comment"] = " ".join(data.pop("comment_lines"))

    def _get_val(*keys: str, default: Any = None) -> Any:
        for k in keys:
            for dk, dv in data.items():
                if dk.lower() == k.lower() and dv is not None:
                    return dv
        return default

    raw_symbol = str(_get_val("ticker", "symbol", "pair", "instrument", default="")).strip()
    if not raw_symbol:
        raise ValueError("Missing ticker/symbol in webhook alert payload.")
    if ":" in raw_symbol:
        raw_symbol = raw_symbol.split(":", 1)[1]
    symbol = raw_symbol.upper()

    raw_dir = str(_get_val("action", "order", "side", "signal", "direction", default="")).strip().lower()
    if any(c in raw_dir for c in ["close", "exit", "flat"]):
        direction = "CLOSE"
        event_type = "close_signal"
    elif any(b in raw_dir for b in ["buy", "long"]):
        direction = "BUY"
        event_type = "trade_signal"
    elif any(s in raw_dir for s in ["sell", "short"]):
        direction = "SELL"
        event_type = "trade_signal"
    else:
        raise ValueError(
            f"Unknown alert action '{raw_dir}'. Rejecting unverified action under Mechanical Fortress Principle."
        )

    raw_vol = _get_val("volume", "contracts", "lots", "qty", "amount", "order_contracts", default=None)
    if raw_vol is not None:
        try:
            volume: Optional[float] = float(raw_vol)
        except (ValueError, TypeError) as val_err:
            raise ValueError(f"Invalid volume in alert payload: {raw_vol}") from val_err
        if volume <= 0:
            raise ValueError("Volume order harus berupa angka positif.")
    else:
        volume = None

    raw_price = _get_val("price", "entry_price", "close", default=None)
    price = None
    if raw_price is not None:
        try:
            price = float(raw_price)
        except ValueError, TypeError:
            price = None

    raw_sl = _get_val("sl", "stop_loss", "stop", default=None)
    sl = None
    if raw_sl is not None:
        try:
            sl = float(raw_sl)
        except ValueError, TypeError:
            sl = None

    raw_tp = _get_val("tp", "take_profit", "target", default=None)
    tp = None
    if raw_tp is not None:
        try:
            tp = float(raw_tp)
        except ValueError, TypeError:
            tp = None

    strategy = str(_get_val("strategy", "strat", default="TradingView Alert")).strip()
    comment = str(_get_val("comment", "message", "msg", default=f"TV:{strategy}")).strip()
    passphrase = str(_get_val("passphrase", "secret", "token", "key", default="")).strip()

    now = time.time()
    return {
        "event_type": event_type,
        "event_id": f"tv_{symbol.lower()}_{int(now)}",
        "source": "tradingview",
        "symbol": symbol,
        "direction": direction,
        "volume": volume,
        "price": price,
        "sl": sl,
        "tp": tp,
        "strategy": strategy,
        "comment": comment,
        "passphrase": passphrase,
        "timestamp": now,
        "raw_payload": data,
    }
