"""Vol-Parity and Group-Slot-Decay multiplier resolution for S1-S5 quantitative sleeves."""

from __future__ import annotations

import math
from typing import Any

_QUANT_SLEEVE_GROUP_MAP: dict[str, str] = {
    "connors_rsi2_equity": "US_EQUITIES",
    "equity_intraday_gap_fade": "US_EQUITIES",
    "equity_gap_fade_bear_short": "US_EQUITIES",
    "index_ibs_pullback": "INDICES",
    "metals_donchian_trend": "METALS",
    "london_gold_breakout": "METALS",
    "crypto_donchian_h4": "CRYPTO",
    "crypto_asymmetric_trend": "CRYPTO",
    "fx_yield_carry_jpy": "FX_CROSSES",
}


def resolve_quant_sleeve_multiplier(
    risk_cfg: dict[str, Any] | None,
    *,
    strategy_id: str | None,
    open_group_count: int = 0,
) -> float | None:
    """Resolve deterministic Vol-Parity x Group-Slot-Decay multiplier for S1-S5 sleeves."""
    if not isinstance(risk_cfg, dict) or not strategy_id:
        return None
    sid = str(strategy_id).strip().lower()
    grp = _QUANT_SLEEVE_GROUP_MAP.get(sid)
    if grp is None:
        return None
    vp_raw = risk_cfg.get("sleeve_vol_parity_multipliers")
    decays_raw = risk_cfg.get("group_slot_decay_weights")
    vp_map: dict[str, Any] = vp_raw if isinstance(vp_raw, dict) else {}
    decays_map: dict[str, Any] = decays_raw if isinstance(decays_raw, dict) else {}
    if sid not in vp_map and grp not in decays_map:
        if sid == "metals_donchian_trend" and risk_cfg.get("metals_risk_multiplier") is not None:
            return float(risk_cfg["metals_risk_multiplier"])
        return None
    vp_mult = (
        float(vp_map[sid])
        if sid in vp_map
        else (float(risk_cfg.get("metals_risk_multiplier") or 1.0) if grp == "METALS" else 1.0)
    )
    raw_weights = (
        decays_map.get(grp)
        if grp in decays_map
        else (risk_cfg.get("slot_decay_weights") if sid == "connors_rsi2_equity" else None)
    )
    weights = [
        float(w) for w in (raw_weights or []) if isinstance(w, (int, float)) and not isinstance(w, bool) and w > 0
    ]
    decay_w = weights[min(max(0, open_group_count), len(weights) - 1)] if weights else 1.0
    return round(vp_mult * decay_w, 6)


def clamp_single_trade_risk_cap(
    risk_pct: float,
    risk_ceiling: float | None,
    risk_cfg: dict[str, Any] | None,
) -> tuple[float, float | None]:
    """Clamp sized risk_pct and ceiling to configured max_single_trade_risk_pct (defense-in-depth with RiskGate)."""
    if not isinstance(risk_cfg, dict):
        return risk_pct, risk_ceiling
    raw_cap = risk_cfg.get("max_single_trade_risk_pct")
    if raw_cap is None or isinstance(raw_cap, bool):
        return risk_pct, risk_ceiling
    try:
        cap = float(raw_cap)
    except TypeError, ValueError:
        return risk_pct, risk_ceiling
    if not math.isfinite(cap) or cap <= 0.0:
        return risk_pct, risk_ceiling
    capped_pct = min(risk_pct, cap) if math.isfinite(risk_pct) else risk_pct
    capped_ceil = min(risk_ceiling, cap) if (risk_ceiling is not None and math.isfinite(risk_ceiling)) else risk_ceiling
    return capped_pct, capped_ceil
