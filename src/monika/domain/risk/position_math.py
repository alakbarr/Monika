"""Pure position-math helpers shared by risk checks, sizing, and paper accounting.

Phase 0/2 contract (fail closed): a stop loss that is missing, non-finite,
non-positive, or on the wrong side of the entry price is not a risk anchor.
Callers must treat ``None`` as "risk unknown" and refuse to size, gate, or
account with it instead of falling back to a permissive default.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, DecimalException, localcontext
from typing import Any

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

    d_raw = Decimal(str(raw))
    d_step = Decimal(str(step))
    if d_raw < d_step:
        return 0.0

    step_exp = d_step.as_tuple().exponent
    decimals = abs(int(step_exp)) if isinstance(step_exp, int) and step_exp < 0 else 0
    needed_prec = (d_raw.adjusted() - d_step.adjusted()) + decimals + 20

    with localcontext() if needed_prec > 28 else nullcontext() as ctx:
        if ctx is not None:
            ctx.prec = needed_prec
        d_steps = (d_raw / d_step).to_integral_value(rounding=ROUND_FLOOR)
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


def map_mt5_deal_reason(reason_code: Any) -> str:
    """Map MT5 ENUM_DEAL_REASON numeric code to canonical PaperTradeRecord/Position exit reason string."""
    if isinstance(reason_code, str):
        clean = reason_code.strip().lower()
        if clean in ("sl_hit", "tp_hit", "ea_close", "broker_close"):
            return clean
    mapping = {
        3: "ea_close",
        4: "sl_hit",
        5: "tp_hit",
    }
    try:
        code = int(reason_code) if reason_code is not None and not isinstance(reason_code, bool) else -1
    except TypeError, ValueError:
        code = -1
    return mapping.get(code, "broker_close")


def summarize_mt5_close_deals(deals: Any) -> tuple[float | None, float | None, Any]:
    """Extract `(total_profit_usd, exit_price, close_reason_code)` from MT5 deals safely."""
    if not deals:
        return None, None, None
    profit_total = Decimal("0")
    has_profit = False
    exit_price: float | None = None
    reason_code: Any = None
    for deal in deals:
        raw_profit = deal.get("profit") if isinstance(deal, dict) else getattr(deal, "profit", None)
        if raw_profit is not None and not isinstance(raw_profit, bool):
            try:
                f_prof = float(raw_profit)
                if math.isfinite(f_prof):
                    profit_total += Decimal(str(f_prof))
                    has_profit = True
            except (TypeError, ValueError, DecimalException) as exc:
                logging.getLogger(__name__).debug("Skipping non-finite deal profit %r: %s", raw_profit, exc)
        raw_price = deal.get("price") if isinstance(deal, dict) else getattr(deal, "price", None)
        entry_flag = deal.get("entry") if isinstance(deal, dict) else getattr(deal, "entry", None)
        if raw_price is not None and not isinstance(raw_price, bool):
            try:
                f_px = float(raw_price)
                if math.isfinite(f_px) and f_px > 0.0 and (exit_price is None or entry_flag == 1):
                    exit_price = f_px
            except (TypeError, ValueError) as exc:
                logging.getLogger(__name__).debug("Skipping non-finite deal price %r: %s", raw_price, exc)
        raw_reason = deal.get("reason") if isinstance(deal, dict) else getattr(deal, "reason", None)
        if raw_reason is not None and (reason_code is None or entry_flag == 1):
            reason_code = raw_reason
    rounded_profit: float | None = None
    if has_profit:
        f_sum = float(profit_total)
        if math.isfinite(f_sum):
            rounded_profit = round(f_sum, 2)
    return rounded_profit, exit_price, reason_code


def extract_mt5_close_deal_utc(
    deals: Sequence[Any] | None,
    broker_offset_seconds: int = 0,
    now_utc: datetime | None = None,
) -> datetime | None:
    """Extract the latest closing deal timestamp normalized to UTC and clamped <= now_utc."""
    if not deals:
        return None
    ref_now = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    else:
        ref_now = ref_now.astimezone(timezone.utc)
    out_times: list[datetime] = []
    any_times: list[datetime] = []
    offset_sec = int(broker_offset_seconds or 0)
    for deal in deals:
        entry_flag = deal.get("entry") if isinstance(deal, dict) else getattr(deal, "entry", None)
        raw_t = deal.get("time") if isinstance(deal, dict) else getattr(deal, "time", None)
        dt: datetime | None = None
        if isinstance(raw_t, datetime):
            dt = raw_t.astimezone(timezone.utc) if raw_t.tzinfo is not None else raw_t.replace(tzinfo=timezone.utc)
        elif (
            isinstance(raw_t, (int, float))
            and not isinstance(raw_t, bool)
            and math.isfinite(float(raw_t))
            and float(raw_t) > 0.0
        ):
            dt = datetime.fromtimestamp(float(raw_t) - offset_sec, tz=timezone.utc)
        if dt is None:
            continue
        if dt > ref_now:
            dt = ref_now
        any_times.append(dt)
        if entry_flag in (1, 3):  # DEAL_ENTRY_OUT / DEAL_ENTRY_OUT_BY
            out_times.append(dt)
    chosen = out_times or any_times
    return max(chosen) if chosen else None


def compute_paper_position_pnl_usd(
    *,
    direction: str,
    entry_price: float | None,
    exit_price: float | None,
    volume: float | None,
    pip_size: float | None = None,
    pip_value_per_lot: float | None = None,
    pnl_pct: float | None = None,
    initial_balance: float | None = None,
) -> float | None:
    """Compute paper trade USD PnL deterministically via Decimal (fail closed -> None)."""
    if (
        pnl_pct is not None
        and initial_balance is not None
        and not isinstance(pnl_pct, bool)
        and not isinstance(initial_balance, bool)
    ):
        try:
            f_pct = float(pnl_pct)
            f_bal = float(initial_balance)
            if math.isfinite(f_pct) and math.isfinite(f_bal) and f_bal > 0.0:
                usd = (Decimal(str(f_bal)) * Decimal(str(f_pct))) / Decimal("100")
                f_usd = float(usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                if math.isfinite(f_usd):
                    return f_usd
        except (TypeError, ValueError, DecimalException) as exc:
            logging.getLogger(__name__).debug("Skipping non-finite paper pnl_pct %r: %s", pnl_pct, exc)

    if any(v is None or isinstance(v, bool) for v in (entry_price, exit_price, volume, pip_size, pip_value_per_lot)):
        return None
    normalized = try_normalize_direction(direction)
    if normalized not in ("buy", "sell"):
        return None
    try:
        assert entry_price is not None and exit_price is not None and volume is not None
        assert pip_size is not None and pip_value_per_lot is not None
        en = float(entry_price)
        ex = float(exit_price)
        vol = float(volume)
        ps = float(pip_size)
        pv = float(pip_value_per_lot)
    except TypeError, ValueError:
        return None
    if not all(math.isfinite(v) and v > 0.0 for v in (en, ex, vol, ps, pv)):
        return None
    try:
        d_move = Decimal(str(ex)) - Decimal(str(en))
        if normalized == "sell":
            d_move = -d_move
        d_pips = d_move / Decimal(str(ps))
        d_usd = d_pips * Decimal(str(vol)) * Decimal(str(pv))
        f_out = float(d_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        return f_out if math.isfinite(f_out) else None
    except ValueError, DecimalException:
        return None
