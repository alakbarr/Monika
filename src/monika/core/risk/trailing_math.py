"""Shared R-multiple trailing and breakeven stop math across live, paper, and backtest paths."""

from __future__ import annotations

import json
import math
from typing import Any

AI_R_RATCHET_MODE = "ai_r_ratchet"
FIXED_HORIZON_MODE = "macro_council_fixed_horizon"
LONDON_GOLD_INTRADAY_MODE = "london_gold_intraday"

AI_R_RATCHET_OVERRIDE: dict[str, Any] = {
    "mode": AI_R_RATCHET_MODE,
    "be_trigger_r": 1.35,
    "be_lock_r": 0.25,
    "ratchet_trigger_r": 1.75,
    "ratchet_lock_r": 1.00,
    "skip_trade_plan": True,
}


def build_macro_council_exit_override(asset_class: str | None = None) -> dict[str, Any]:
    """Return canonical deterministic fixed-horizon exit contract for Macro-Regime Council."""
    ac_low = str(asset_class or "").strip().lower()
    max_hold_hours = 72 if ac_low == "crypto" else 120
    return {
        "mode": FIXED_HORIZON_MODE,
        "max_hold_hours": max_hold_hours,
        "disabled": True,
        "exempt_llm_exit_review": True,
        "exempt_friday_close": True,
        "exempt_news_close": True,
        "skip_trade_plan": True,
    }


# Canonical (be_trigger_r, be_lock_r, ratchet_trigger_r, ratchet_lock_r) presets by mode.
_MODE_R_PRESETS: dict[str, tuple[float, float, float | None, float | None]] = {
    "metals_m15_be65": (0.65, 0.15, None, None),
    AI_R_RATCHET_MODE: (1.35, 0.25, 1.75, 1.00),
}

R_TRAILING_MODES: frozenset[str] = frozenset(_MODE_R_PRESETS.keys())


def parse_trailing_override(raw: Any) -> dict[str, Any]:
    """Decode dict/JSON trailing override payload into a normalized dict."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError, TypeError:
            return {}
    return {}


def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
    except TypeError, ValueError:
        return None
    return out if math.isfinite(out) else None


def compute_r_ratchet_stop(
    *,
    direction: str,
    entry_price: float,
    initial_sl: float,
    current_sl: float | None,
    favorable_price: float,
    override_cfg: dict[str, Any] | None = None,
) -> tuple[float | None, str]:
    """Return a stricter ``(new_sl, reason)`` if an R-multiple BE or ratchet tier triggered.

    Never loosens an existing valid stop-loss and fails closed on non-finite or
    zero-distance inputs. Used identically across ``ClientOrderEmulator``,
    ``TrailingStopManager``, ``PaperTracker``, and ``OutcomeEvaluator``.
    """
    cfg = override_cfg if isinstance(override_cfg, dict) else {}
    mode = str(cfg.get("mode") or "").strip().lower()
    if mode == FIXED_HORIZON_MODE or cfg.get("disabled") is True:
        return None, ""
    preset = _MODE_R_PRESETS.get(mode)
    if preset is None and "be_trigger_r" not in cfg and "ratchet_trigger_r" not in cfg:
        return None, ""

    def_be_t, def_be_l, def_rat_t, def_rat_l = preset or (0.0, 0.0, None, None)

    entry_f = _opt_float(entry_price)
    init_f = _opt_float(initial_sl)
    fav_f = _opt_float(favorable_price)
    cur_f = _opt_float(current_sl)
    if entry_f is None or init_f is None or fav_f is None or entry_f <= 0.0 or init_f <= 0.0:
        return None, ""

    risk_dist = abs(entry_f - init_f)
    if risk_dist <= 0.0:
        return None, ""

    be_trig = _opt_float(cfg.get("be_trigger_r"))
    be_trig = be_trig if be_trig is not None else def_be_t
    be_lock = _opt_float(cfg.get("be_lock_r"))
    be_lock = be_lock if be_lock is not None else def_be_l
    rat_trig = _opt_float(cfg.get("ratchet_trigger_r"))
    rat_trig = rat_trig if rat_trig is not None else def_rat_t
    rat_lock = _opt_float(cfg.get("ratchet_lock_r"))
    rat_lock = rat_lock if rat_lock is not None else (def_rat_l if def_rat_l is not None else 0.0)

    dir_low = str(direction or "").strip().lower()
    if dir_low == "buy":
        profit_dist = fav_f - entry_f
        sign = 1.0
    elif dir_low == "sell":
        profit_dist = entry_f - fav_f
        sign = -1.0
    else:
        return None, ""

    target_sl: float | None = None
    label = ""
    mode_tag = mode or "r_ratchet"

    if rat_trig is not None and rat_trig > 0.0 and profit_dist >= (rat_trig * risk_dist):
        target_sl = entry_f + sign * (rat_lock * risk_dist)
        label = f"r_ratchet {mode_tag} (+{rat_lock:.2f}R @ +{rat_trig:.2f}R)"
    elif be_trig > 0.0 and profit_dist >= (be_trig * risk_dist):
        target_sl = entry_f + sign * (be_lock * risk_dist)
        label = f"be_triggered {mode_tag} (+{be_lock:.2f}R @ +{be_trig:.2f}R)"

    if target_sl is None or target_sl <= 0.0 or not math.isfinite(target_sl):
        return None, ""

    if cur_f is not None and cur_f > 0.0:
        if dir_low == "buy" and target_sl <= cur_f + 1e-12:
            return None, ""
        if dir_low == "sell" and target_sl >= cur_f - 1e-12:
            return None, ""

    return target_sl, label


def _is_macro_council_id(raw: str | None) -> bool:
    return str(raw or "").strip().lower() == "macro_regime_council"


def compute_equity_profit_lock_sl(
    *,
    direction: str,
    entry_price: float,
    current_sl: float | None,
    favorable_price: float,
    atr_value: float,
    trigger_atr_mult: float = 2.0,
    lock_atr_mult: float = 1.0,
) -> float | None:
    """Lock SL into profit (+lock_atr_mult ATR) once favorable price reaches +trigger_atr_mult ATR."""
    if trigger_atr_mult <= 0.0 or atr_value <= 0.0 or entry_price <= 0.0:
        return None
    if not (math.isfinite(entry_price) and math.isfinite(favorable_price) and math.isfinite(atr_value)):
        return None
    dir_low = direction.strip().lower()
    if dir_low == "buy":
        if (favorable_price - entry_price) < (trigger_atr_mult * atr_value):
            return None
        target = entry_price + (lock_atr_mult * atr_value)
        if target >= favorable_price:
            return None
        if current_sl is not None and target <= float(current_sl) + 1e-12:
            return None
        return round(target, 2)
    if dir_low == "sell":
        if (entry_price - favorable_price) < (trigger_atr_mult * atr_value):
            return None
        target = entry_price - (lock_atr_mult * atr_value)
        if target <= 0.0 or target <= favorable_price:
            return None
        if current_sl is not None and target >= float(current_sl) - 1e-12:
            return None
        return round(target, 2)
    return None


def compute_partial_tp1_plan(
    *,
    direction: str,
    entry_price: float,
    current_price: float,
    current_sl: float | None,
    atr: float,
    total_volume: float,
    volume_min: float = 0.01,
    volume_step: float = 0.01,
    partial_tp_enabled: bool = True,
    partial_tp1_fraction: float = 0.60,
    partial_tp1_atr_multiple: float = 1.00,
    partial_tp1_be_buffer_atr: float = 0.05,
    runner_tp2_atr_multiple: float = 2.25,
    stops_level_distance: float = 0.0,
) -> dict[str, Any]:
    """Compute fail-closed Partial TP1 split, BE stop, and runner target without rounding volume UP."""
    empty_plan: dict[str, Any] = {
        "triggered": False,
        "should_partial_close": False,
        "partial_lots": 0.0,
        "runner_lots": max(0.0, float(total_volume or 0.0)),
        "be_sl": None,
        "runner_tp2_price": None,
        "skip_reason": "disabled_or_untriggered",
    }
    if not partial_tp_enabled:
        return empty_plan

    dir_low = str(direction or "").strip().lower()
    if dir_low not in ("buy", "sell"):
        return empty_plan

    ent = _opt_float(entry_price)
    px = _opt_float(current_price)
    atr_f = _opt_float(atr)
    vol = _opt_float(total_volume)
    vmin = max(1e-6, _opt_float(volume_min) or 0.01)
    vstep = max(1e-6, _opt_float(volume_step) or 0.01)
    if (
        ent is None
        or px is None
        or atr_f is None
        or vol is None
        or ent <= 0.0
        or px <= 0.0
        or atr_f <= 0.0
        or vol <= 0.0
    ):
        return empty_plan

    profit_dist = (px - ent) if dir_low == "buy" else (ent - px)
    if profit_dist < max(0.1, float(partial_tp1_atr_multiple)) * atr_f:
        return empty_plan

    frac = min(0.90, max(0.10, float(partial_tp1_fraction)))
    steps = math.floor((vol * frac) / vstep + 1e-12)
    partial_lots = round(steps * vstep, 8)
    runner_lots = round(vol - partial_lots, 8)

    can_split = partial_lots >= (vmin - 1e-12) and runner_lots >= (vmin - 1e-12)
    cur_sl = _opt_float(current_sl)
    be_buf = max(0.0, float(partial_tp1_be_buffer_atr)) * atr_f
    raw_be = (ent + be_buf) if dir_low == "buy" else (ent - be_buf)
    min_dist = max(max(0.0, float(stops_level_distance or 0.0)), 0.10 * atr_f)

    valid_be: float | None = None
    if dir_low == "buy":
        if (cur_sl is None or cur_sl <= 0.0 or raw_be > cur_sl) and raw_be <= (px - min_dist):
            valid_be = raw_be
        runner_tp2 = ent + (max(1.0, float(runner_tp2_atr_multiple)) * atr_f)
    else:
        if (cur_sl is None or cur_sl <= 0.0 or raw_be < cur_sl) and raw_be >= (px + min_dist):
            valid_be = raw_be
        runner_tp2 = ent - (max(1.0, float(runner_tp2_atr_multiple)) * atr_f)

    return {
        "triggered": True,
        "should_partial_close": can_split,
        "partial_lots": partial_lots if can_split else 0.0,
        "runner_lots": runner_lots if can_split else round(vol, 8),
        "be_sl": valid_be,
        "runner_tp2_price": runner_tp2,
        "skip_reason": None if can_split else "insufficient_volume_for_split",
    }


def is_equity_intraday_eod_due(
    now_utc: Any,
    opened_at: Any,
    *,
    eod_hour: int = 15,
    eod_minute: int = 55,
) -> bool:
    """Return True when NYSE intraday EOD close window (15:55 ET) is reached on or after open session."""
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    if not isinstance(now_utc, datetime) or not isinstance(opened_at, datetime):
        return False
    ny_tz = ZoneInfo("America/New_York")
    cur_utc = now_utc if now_utc.tzinfo is not None else now_utc.replace(tzinfo=UTC)
    open_utc = opened_at if opened_at.tzinfo is not None else opened_at.replace(tzinfo=UTC)
    cur_ny = cur_utc.astimezone(ny_tz)
    open_ny = open_utc.astimezone(ny_tz)
    if cur_ny.date() > open_ny.date():
        return True
    if cur_ny.date() == open_ny.date():
        return (cur_ny.hour > eod_hour) or (cur_ny.hour == eod_hour and cur_ny.minute >= eod_minute)
    return False


def is_exempt_news_sl_modification(
    trailing_override_raw: Any,
    *,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
) -> bool:
    """Return True if breaking-news breakeven tightening must NOT modify this position's stop loss."""
    if _is_macro_council_id(source_strategy_id) or _is_macro_council_id(decision_source):
        return True
    ov = parse_trailing_override(trailing_override_raw)
    if bool(ov.get("exempt_news_close")):
        return True
    mode = str(ov.get("mode") or "").strip().lower()
    return mode in (
        FIXED_HORIZON_MODE,
        "equity_sma5_d1",
        "equity_intraday_eod",
        "d1_atr_trail",
        "metals_h4_ema20_trail",
        "crypto_donchian_h4",
        LONDON_GOLD_INTRADAY_MODE,
    )


def is_mandatory_friday_cutoff_mode(trailing_override_raw: Any) -> bool:
    """Return True for intraday modes whose Friday hard-close must still execute during forex close block."""
    ov = parse_trailing_override(trailing_override_raw)
    mode = str(ov.get("mode") or "").strip().lower()
    return mode in ("metals_m15_be65", LONDON_GOLD_INTRADAY_MODE)


def is_exempt_friday_management(
    trailing_override_raw: Any,
    *,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
) -> bool:
    """Return True if Friday weekend-close / BE maintenance must leave this position untouched."""
    if _is_macro_council_id(source_strategy_id) or _is_macro_council_id(decision_source):
        return True
    ov = parse_trailing_override(trailing_override_raw)
    if bool(ov.get("exempt_friday_close")):
        return True
    mode = str(ov.get("mode") or "").strip().lower()
    return mode in (FIXED_HORIZON_MODE, "equity_sma5_d1", "equity_intraday_eod")


__all__ = [
    "AI_R_RATCHET_MODE",
    "AI_R_RATCHET_OVERRIDE",
    "FIXED_HORIZON_MODE",
    "LONDON_GOLD_INTRADAY_MODE",
    "R_TRAILING_MODES",
    "build_macro_council_exit_override",
    "compute_equity_profit_lock_sl",
    "compute_partial_tp1_plan",
    "compute_r_ratchet_stop",
    "is_equity_intraday_eod_due",
    "is_exempt_friday_management",
    "is_exempt_news_sl_modification",
    "is_mandatory_friday_cutoff_mode",
    "parse_trailing_override",
]
