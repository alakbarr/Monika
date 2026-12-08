"""Shared derived-metric builders and fail-closed Decision evaluators for scheduler guards."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Optional

from monika.core.primitives.decision_primitives import (
    parse_noul_bool,
    safe_finite_float as _safe_finite_float,
    score_distribution_stats,
)


def _parse_trailing_meta(position: Any) -> dict[str, Any]:
    """Safely parse trailing_override_json dict when attached to a position."""
    raw = getattr(position, "trailing_override_json", None)
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                return loaded
        except ValueError, TypeError:
            return {}
    return {}


def build_position_derived_metrics(
    position: Any,
    *,
    current_price: Any,
    holding_hours: Optional[float] = None,
    max_intraday_hours: float = 30.0,
    spread_ratio: Any = None,
    vpin: Any = None,
    current_regime: Optional[str] = None,
    recent_news_catalyst: Optional[str] = None,
) -> dict[str, Any]:
    """Compute quantitative trade state metrics so small Decision Models never guess mental math."""
    symbol = str(getattr(position, "symbol", "UNKNOWN") or "UNKNOWN")
    direction = str(getattr(position, "direction", "") or "").strip().lower()
    entry = _safe_finite_float(getattr(position, "entry_price", None))
    cur = _safe_finite_float(current_price)
    sl = _safe_finite_float(getattr(position, "sl", None))
    tp = _safe_finite_float(getattr(position, "tp", None))
    hold_h = _safe_finite_float(holding_hours)

    sl_dist = abs(entry - sl) if (entry is not None and entry > 0 and sl is not None and sl > 0) else 0.0
    unrealized_r: Optional[float] = None
    pct_sl_consumed = 1.0
    is_past_sl = True

    if (
        entry is not None
        and entry > 0
        and cur is not None
        and cur > 0
        and sl is not None
        and sl > 0
        and sl_dist > 1e-12
    ):
        if direction in ("sell", "short"):
            unrealized_r = round((entry - cur) / sl_dist, 4)
            is_past_sl = cur >= sl
        elif direction in ("buy", "long"):
            unrealized_r = round((cur - entry) / sl_dist, 4)
            is_past_sl = cur <= sl

    if unrealized_r is not None:
        pct_sl_consumed = round(min(2.0, max(0.0, -unrealized_r)), 4)

    eff_spread_ratio = _safe_finite_float(
        spread_ratio if spread_ratio is not None else getattr(position, "spread_ratio", None)
    )
    eff_vpin = _safe_finite_float(vpin if vpin is not None else getattr(position, "vpin", None))
    meta = _parse_trailing_meta(position)

    eff_regime = current_regime or getattr(position, "current_regime", None) or meta.get("regime")
    eff_thesis = (
        getattr(position, "original_thesis", None)
        or getattr(position, "thesis", None)
        or meta.get("thesis")
        or meta.get("archetype_id")
    )
    eff_news = (
        recent_news_catalyst or getattr(position, "recent_news_catalyst", None) or meta.get("recent_news_catalyst")
    )

    hold_val = round(hold_h, 2) if hold_h is not None else None
    is_overdue_30h = bool(hold_h is not None and hold_h > 30.0)
    is_overdue_cfg = bool(hold_h is not None and hold_h > float(max_intraday_hours))

    return {
        "symbol": symbol,
        "direction": direction or "unknown",
        "entry_price": entry,
        "current_price": cur,
        "sl": sl,
        "tp": tp,
        "holding_hours": hold_val,
        "unrealized_r": unrealized_r,
        "pct_of_stop_loss_consumed": pct_sl_consumed,
        "is_price_past_sl": is_past_sl,
        "is_intraday_overdue_gt_30h": is_overdue_30h,
        "is_intraday_overdue": is_overdue_cfg,
        "spread_ratio": round(eff_spread_ratio, 3) if eff_spread_ratio is not None else None,
        "vpin": round(eff_vpin, 3) if eff_vpin is not None else None,
        "original_thesis": eff_thesis,
        "current_regime": eff_regime,
        "recent_news_catalyst": eff_news,
    }


def has_deterministic_exit_force(metrics: Mapping[str, Any]) -> tuple[bool, str]:
    """Fail-closed deterministic bailout checks that always require full Stage 2 review."""
    if bool(metrics.get("is_price_past_sl", True)):
        return True, "price_past_or_missing_sl"
    if bool(metrics.get("is_intraday_overdue_gt_30h")):
        return True, "intraday_overdue_gt_30h"
    consumed = _safe_finite_float(metrics.get("pct_of_stop_loss_consumed"))
    if consumed is None or consumed >= 0.70:
        return True, "sl_buffer_consumed_ge_70pct"
    spread_ratio = _safe_finite_float(metrics.get("spread_ratio"))
    if spread_ratio is not None and spread_ratio >= 2.5:
        return True, "spread_toxicity_ge_2_5x"
    vpin = _safe_finite_float(metrics.get("vpin"))
    if vpin is not None and vpin >= 0.80:
        return True, "vpin_toxicity_ge_0_80"
    return False, ""


def should_skip_exit_review_prescreen(
    prescreen_res: Optional[Mapping[str, Any]],
    metrics: Mapping[str, Any],
) -> tuple[bool, str]:
    """Evaluate S2-Hard fail-closed guard deciding if full Stage 2 exit review can be skipped."""
    det_force, det_reason = has_deterministic_exit_force(metrics)
    if det_force:
        return False, det_reason
    if not isinstance(prescreen_res, Mapping) or not prescreen_res:
        return False, "empty_prescreen_response"

    noul_probs = prescreen_res.get("_noul_probs")
    if isinstance(noul_probs, Mapping) and noul_probs:
        p_valid = _safe_finite_float(noul_probs.get("thesis_still_valid"))
        if p_valid is None or p_valid < 0.85:
            return False, f"p_valid_below_threshold:{p_valid}"
        p_adv = _safe_finite_float(noul_probs.get("adverse_catalyst_or_toxicity"))
        if p_adv is None or p_adv > 0.18:
            return False, f"p_adverse_above_threshold:{p_adv}"

        all_probs = prescreen_res.get("_probabilities")
        urg_map = all_probs.get("exit_urgency") if isinstance(all_probs, Mapping) else None
        if isinstance(urg_map, Mapping) and urg_map:
            urg_exp, urg_std, urg_bimodal = score_distribution_stats(urg_map)
        else:
            raw_urg = _safe_finite_float(prescreen_res.get("exit_urgency"))
            score_stds = prescreen_res.get("_score_stds")
            bimodals = prescreen_res.get("_bimodal_questions") or ()
            if raw_urg is None:
                return False, "missing_exit_urgency"
            urg_exp = raw_urg
            raw_std = _safe_finite_float(score_stds.get("exit_urgency")) if isinstance(score_stds, Mapping) else 0.0
            urg_std = raw_std if raw_std is not None else 9.9
            urg_bimodal = "exit_urgency" in bimodals

        if urg_exp > 1.25 or urg_std > 0.85 or urg_bimodal:
            return False, f"urgency_guard_failed:exp={urg_exp:.2f},std={urg_std:.2f},bimodal={urg_bimodal}"
        return True, "s2_hard_verified_intact"

    # Non-probability plain JSON / fallback dict: strict bool + bounded integer urgency
    if not parse_noul_bool(prescreen_res.get("thesis_still_valid"), default=False):
        return False, "thesis_not_valid"
    if "adverse_catalyst_or_toxicity" in prescreen_res and parse_noul_bool(
        prescreen_res.get("adverse_catalyst_or_toxicity"), default=True
    ):
        return False, "adverse_catalyst_flagged"
    raw_urg = _safe_finite_float(prescreen_res.get("exit_urgency"))
    if raw_urg is None or raw_urg > 1.25:
        return False, f"exit_urgency_too_high:{raw_urg}"
    return True, "legacy_prescreen_verified_intact"


def build_trigger_derived_metrics(
    trigger: Any,
    *,
    current_price: Optional[float],
    age_hours: float,
    symbol: str,
    macro_context: Optional[str] = None,
) -> dict[str, Any]:
    """Compute normalized distance and staleness metrics for pending trigger validation."""
    raw_cond = getattr(trigger, "condition_json", None)
    cond: dict[str, Any] = {}
    if isinstance(raw_cond, Mapping):
        cond = dict(raw_cond)
    elif isinstance(raw_cond, str) and raw_cond.strip():
        try:
            loaded = json.loads(raw_cond)
            if isinstance(loaded, dict):
                cond = loaded
        except ValueError, TypeError:
            cond = {}

    cur = _safe_finite_float(current_price)
    target = _safe_finite_float(cond.get("level") if cond.get("level") is not None else cond.get("target_price"))
    dist_abs: Optional[float] = None
    dist_pct: Optional[float] = None
    if cur is not None and cur > 0 and target is not None and target > 0:
        dist_abs = round(abs(target - cur), 6)
        dist_pct = round((abs(target - cur) / cur) * 100.0, 4)

    age_val = _safe_finite_float(age_hours) or 0.0
    return {
        "symbol": symbol,
        "trigger_type": getattr(trigger, "trigger_type", "unknown"),
        "trigger_condition": raw_cond,
        "trigger_side": cond.get("direction"),
        "target_level": target,
        "current_price": cur,
        "distance_to_trigger_abs": dist_abs,
        "distance_to_trigger_pct": dist_pct,
        "age_hours": round(age_val, 2),
        "is_stale_gt_48h": age_val > 48.0,
        "macro_context": (macro_context or "")[:500],
    }


__all__ = [
    "build_position_derived_metrics",
    "build_trigger_derived_metrics",
    "has_deterministic_exit_force",
    "should_skip_exit_review_prescreen",
]
