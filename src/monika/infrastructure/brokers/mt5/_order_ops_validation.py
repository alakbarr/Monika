"""Extracted quote, volume, and spread pre-flight validation helpers for MT5 _place_order."""

from __future__ import annotations

import math
from typing import Any, Optional

from monika.domain.market.instrument_identity import canonical_symbol
from monika.domain.risk.position_math import quantize_price, quantize_volume_down
from monika.domain.risk.spread_limits import DEFAULT_SYMBOL_MAX_SPREAD_POINTS


def _positive_num(val: Any, default: float) -> float:
    return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0 else default


def validate_volume_and_symbol_precision(
    info: Any,
    volume: float,
) -> tuple[float | None, float, int, dict[str, Any] | None]:
    """Quantize volume strictly downward and extract tick_size & digits from MT5 symbol_info."""
    step = _positive_num(getattr(info, "volume_step", 0.01), 0.01)
    min_vol = _positive_num(getattr(info, "volume_min", 0.01), 0.01)
    max_vol = _positive_num(getattr(info, "volume_max", 100.0), 100.0)
    try:
        final_volume = quantize_volume_down(float(volume), step=step, min_vol=min_vol, max_vol=max_vol)
    except ValueError as vol_err:
        return (
            None,
            0.0,
            5,
            {
                "success": False,
                "ticket": None,
                "price": None,
                "error": str(vol_err),
                "retcode": -1,
            },
        )
    raw_tick = getattr(info, "trade_tick_size", 0.0) or 0.0
    tick_size = float(raw_tick) if isinstance(raw_tick, (int, float)) and not isinstance(raw_tick, bool) else 0.0
    raw_digits = getattr(info, "digits", 5)
    digits = int(raw_digits) if isinstance(raw_digits, int) and not isinstance(raw_digits, bool) else 5
    return final_volume, tick_size, digits, None


def validate_tick_and_market_spread(
    *,
    tick: Any,
    info: Any,
    symbol: str,
    resolved_symbol: str,
    order_type: str,
    max_spread_points: Optional[float],
    max_spread_multiplier: Optional[float],
) -> dict[str, Any] | None:
    """Validate finite MT5 tick bid/ask quote and enforce market-order spread ceiling."""
    if tick is None:
        return {
            "success": False,
            "ticket": None,
            "price": None,
            "error": f"Cannot get tick for spread check on {resolved_symbol}",
            "retcode": -1,
        }
    bid_q = getattr(tick, "bid", None)
    ask_q = getattr(tick, "ask", None)
    try:
        bid_val = float(bid_q) if bid_q is not None else 0.0
        ask_val = float(ask_q) if ask_q is not None else 0.0
    except TypeError, ValueError:
        bid_val = 0.0
        ask_val = 0.0
    if not (math.isfinite(bid_val) and math.isfinite(ask_val)) or bid_val <= 0.0 or ask_val <= 0.0 or ask_val < bid_val:
        return {
            "success": False,
            "ticket": None,
            "price": None,
            "error": f"Invalid quote for {resolved_symbol}: bid={bid_q!r}, ask={ask_q!r}",
            "retcode": -1,
        }
    order_type_upper = (order_type or "market").upper()
    is_market = order_type_upper not in ("BUY_LIMIT", "LIMIT", "SELL_LIMIT", "BUY_STOP", "STOP", "SELL_STOP")
    if not is_market:
        return None
    raw_point = getattr(info, "point", None)
    sym_canon = canonical_symbol(symbol)
    point = (
        float(raw_point)
        if isinstance(raw_point, (int, float)) and not isinstance(raw_point, bool) and raw_point > 0
        else (0.01 if "JPY" in sym_canon else 0.00001)
    )
    spread_pts = (ask_val - bid_val) / point
    spread_limit = (
        float(max_spread_points)
        if max_spread_points is not None
        else DEFAULT_SYMBOL_MAX_SPREAD_POINTS.get(sym_canon, DEFAULT_SYMBOL_MAX_SPREAD_POINTS.get(symbol, 100.0))
    )
    if max_spread_multiplier is not None and max_spread_multiplier > 0 and max_spread_points is None:
        spread_limit = (
            max(spread_limit, 10.0 * float(max_spread_multiplier))
            if sym_canon not in DEFAULT_SYMBOL_MAX_SPREAD_POINTS
            else spread_limit
        )
    if spread_pts > spread_limit:
        return {
            "success": False,
            "ticket": None,
            "price": None,
            "error": f"Spread spike rejected on {resolved_symbol}: {spread_pts:.1f} pts > limit {spread_limit:.1f} pts",
            "retcode": -1,
        }
    return None


def normalize_order_price(val: float, *, tick_size: float, digits: int) -> float:
    """Normalize MT5 order price/SL/TP to broker tick precision."""
    return quantize_price(float(val), tick_size=tick_size, digits=digits)


__all__ = [
    "normalize_order_price",
    "validate_tick_and_market_spread",
    "validate_volume_and_symbol_precision",
]
