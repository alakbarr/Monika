"""Shared R-multiple trailing and breakeven stop math across live, paper, and backtest paths."""

from __future__ import annotations

import json
import math
from typing import Any

AI_R_RATCHET_MODE = "ai_r_ratchet"
FIXED_HORIZON_MODE = "macro_council_fixed_horizon"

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


__all__ = [
    "AI_R_RATCHET_MODE",
    "AI_R_RATCHET_OVERRIDE",
    "R_TRAILING_MODES",
    "compute_r_ratchet_stop",
    "parse_trailing_override",
]
