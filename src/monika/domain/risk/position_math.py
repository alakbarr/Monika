"""Pure position-math helpers shared by risk checks, sizing, and paper accounting.

Phase 0/2 contract (fail closed): a stop loss that is missing, non-finite,
non-positive, or on the wrong side of the entry price is not a risk anchor.
Callers must treat ``None`` as "risk unknown" and refuse to size, gate, or
account with it instead of falling back to a permissive default.
"""

from __future__ import annotations

import math
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal

from monika.domain.market.direction import try_normalize_direction


def round_lots_down(raw: float, step: float) -> float:
    """Round volume DOWN cleanly to broker step increment (never rounds up)."""
    if (
        raw is None
        or step is None
        or not isinstance(raw, (int, float))
        or not isinstance(step, (int, float))
        or math.isnan(raw)
        or math.isinf(raw)
        or math.isnan(step)
        or math.isinf(step)
        or step <= 0
        or raw <= 0
    ):
        return 0.0

    try:
        from monika.core.native.rust_bridge import risk_round_lot_down_f64

        return risk_round_lot_down_f64(float(raw), float(step))
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")

    d_raw = Decimal(str(raw))
    d_step = Decimal(str(step))
    d_steps = (d_raw / d_step).to_integral_value(rounding=ROUND_FLOOR)
    if d_steps <= 0:
        return 0.0

    step_exp = d_step.as_tuple().exponent
    decimals = abs(int(step_exp)) if isinstance(step_exp, int) and step_exp < 0 else 0
    rounded = (d_steps * d_step).quantize(Decimal(10) ** -decimals, rounding=ROUND_FLOOR)
    return float(rounded)


def validated_stop_distance(
    direction: str,
    entry_price: float | None,
    stop_loss: float | None,
) -> float | None:
    """Return the entry-to-stop distance on the loss side, or ``None`` when invalid.

    BUY  requires ``stop_loss < entry_price``.
    SELL requires ``stop_loss > entry_price``.
    """
    if entry_price is None or stop_loss is None:
        return None
    try:
        entry = float(entry_price)
        stop = float(stop_loss)
    except TypeError, ValueError:
        return None
    if not math.isfinite(entry) or not math.isfinite(stop) or entry <= 0.0 or stop <= 0.0:
        return None

    normalized = try_normalize_direction(direction)
    if normalized == "buy":
        distance = entry - stop
    elif normalized == "sell":
        distance = stop - entry
    else:
        return None

    if not math.isfinite(distance) or distance <= 0.0:
        return None
    return distance


def compute_proposal_risk_metrics(
    *,
    direction: str,
    entry_price: float,
    stop_loss: float,
    lot_size: float,
    account_equity: float,
    pip_size: float,
    pip_value_per_lot: float,
    digits: int = 5,
) -> tuple[float, float, float, float] | None:
    """Deterministically compute (sl_dist_price, sl_pips, risk_amount_usd, risk_pct) using Decimal."""
    sl_dist = validated_stop_distance(direction, entry_price, stop_loss)
    if sl_dist is None:
        return None
    if not all(math.isfinite(v) and v > 0 for v in (lot_size, account_equity, pip_size, pip_value_per_lot)):
        return None

    d_entry = Decimal(str(entry_price))
    d_sl = Decimal(str(stop_loss))
    d_pip_size = Decimal(str(pip_size))
    d_pip_val = Decimal(str(pip_value_per_lot))
    d_lots = Decimal(str(lot_size))
    d_equity = Decimal(str(account_equity))
    d_digits = Decimal(10) ** -max(0, int(digits))

    d_sl_dist = abs(d_entry - d_sl).quantize(d_digits, rounding=ROUND_HALF_UP)
    if d_sl_dist <= 0:
        d_sl_dist = Decimal(str(sl_dist))
    d_sl_pips = d_sl_dist / d_pip_size
    d_risk_usd = d_lots * d_sl_pips * d_pip_val
    d_risk_pct = (d_risk_usd / d_equity) * Decimal("100")
    return float(d_sl_dist), float(d_sl_pips), float(d_risk_usd), float(d_risk_pct)


def quantize_volume_down(
    raw: float,
    step: float = 0.01,
    min_vol: float = 0.01,
    max_vol: float = 100.0,
) -> float:
    """
    Quantize order volume strictly DOWN to broker step, clamp to max_vol, and fail closed
    (ValueError) on NaN/Inf, non-positive values, or results below min_vol.
    """
    for label, val in (("raw", raw), ("step", step), ("min_vol", min_vol), ("max_vol", max_vol)):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"Non-finite volume parameter {label}={val!r}")
    if step <= 0.0 or min_vol <= 0.0 or max_vol < min_vol:
        raise ValueError(f"Invalid broker volume bounds: step={step}, min={min_vol}, max={max_vol}")
    if raw <= 0.0:
        raise ValueError(f"Order volume must be positive, got {raw}")

    d_raw = Decimal(str(raw))
    d_step = Decimal(str(step)).normalize()
    d_min = Decimal(str(min_vol))
    d_max = Decimal(str(max_vol))

    d_steps = (d_raw / d_step).to_integral_value(rounding=ROUND_FLOOR)
    d_floored = d_steps * d_step
    if d_floored > d_max:
        d_max_steps = (d_max / d_step).to_integral_value(rounding=ROUND_FLOOR)
        d_floored = d_max_steps * d_step

    step_exp = d_step.as_tuple().exponent
    decimals = abs(int(step_exp)) if isinstance(step_exp, int) and step_exp < 0 else 0
    quant = Decimal(10) ** -decimals
    d_quantized = d_floored.quantize(quant, rounding=ROUND_FLOOR)
    if d_quantized <= 0 or d_quantized < d_min:
        raise ValueError(
            f"Quantized volume {float(d_quantized)} below minimum volume {min_vol} (raw={raw}, step={step})"
        )
    return float(d_quantized)


def quantize_price(price: float, tick_size: float = 0.0, digits: int = 5) -> float:
    """Snap a finite positive price to broker tick_size and decimal digits (fail closed)."""
    if (
        isinstance(price, bool)
        or not isinstance(price, (int, float))
        or not math.isfinite(float(price))
        or price <= 0.0
    ):
        raise ValueError(f"Price must be finite and positive, got {price!r}")
    if (
        isinstance(tick_size, bool)
        or not isinstance(tick_size, (int, float))
        or not math.isfinite(float(tick_size))
        or tick_size < 0.0
    ):
        raise ValueError(f"tick_size must be finite and non-negative, got {tick_size!r}")

    eff_digits = max(0, int(digits))
    quant = Decimal(10) ** -eff_digits
    d_price = Decimal(str(price))
    if tick_size > 0.0:
        d_tick = Decimal(str(tick_size))
        snapped = (d_price / d_tick).to_integral_value(rounding=ROUND_HALF_UP) * d_tick
        return float(snapped.quantize(quant, rounding=ROUND_HALF_UP))
    return float(d_price.quantize(quant, rounding=ROUND_HALF_UP))


def compute_risk_anchored_pnl_pct(
    direction: str,
    entry_price: float | None,
    exit_price: float | None,
    initial_stop_loss: float | None,
    initial_risk_pct: float | None,
) -> float | None:
    """Compute realized account PnL% anchored strictly to entry-time stop distance and risk%."""
    sl_dist = validated_stop_distance(direction, entry_price, initial_stop_loss)
    if sl_dist is None or exit_price is None or initial_risk_pct is None or entry_price is None:
        return None
    try:
        ex = float(exit_price)
        en = float(entry_price)
        rp = float(initial_risk_pct)
    except TypeError, ValueError:
        return None
    if not (math.isfinite(ex) and math.isfinite(en) and math.isfinite(rp)) or ex <= 0.0 or rp <= 0.0:
        return None

    normalized = try_normalize_direction(direction)
    if normalized == "buy":
        move = ex - en
    elif normalized == "sell":
        move = en - ex
    else:
        return None
    return round((move / sl_dist) * rp, 4)
