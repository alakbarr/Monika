"""2-Layer Factorized UMRE Regime Engine, Conservative Fail-Closed Prior & Stale-Feed Guard.

Layer 1: Asset-level 6-state causal UMRE (with Schmitt hysteresis).
Layer 2: Macro stress 3-state (CALM / ELEVATED / CRISIS) + DEGRADED_DEFENSIVE on stale/NaN feed.
Overlay: Tail-only normalized TimesFM ``vol_ratio`` shock filter.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Literal

AssetRegime = Literal[
    "TREND_BULL",
    "TREND_BEAR",
    "RANGE_NEUTRAL",
    "VOL_COMPRESSION",
    "VOL_SHOCK",
    "CRISIS_LIQUIDATION",
]
MacroStressState = Literal["CALM", "ELEVATED", "CRISIS", "DEGRADED_DEFENSIVE"]


@dataclass(frozen=True, slots=True)
class UmreSnapshot:
    """Immutable 2-layer regime classification snapshot."""

    asset_regime: AssetRegime
    macro_stress: MacroStressState
    vol_ratio: float
    adx: float
    trend_slope: float
    degraded: bool
    reason: str


def _to_finite_float(val: float | int | None) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    f_val = float(val)
    return f_val if math.isfinite(f_val) else None


def classify_macro_stress(
    vix: float | None,
    vix_term_ratio: float | None = 0.95,
    *,
    stale_feed: bool = False,
) -> MacroStressState:
    """Classify macro stress state with fail-closed DEGRADED_DEFENSIVE on stale or invalid feed."""
    vix_f = _to_finite_float(vix)
    term_f = _to_finite_float(vix_term_ratio)
    if stale_feed or vix_f is None or term_f is None or vix_f <= 0.0 or term_f <= 0.0:
        return "DEGRADED_DEFENSIVE"
    if vix_f >= 30.0 or (vix_f >= 25.0 and term_f >= 1.05):
        return "CRISIS"
    if vix_f >= 20.0 or term_f >= 1.00:
        return "ELEVATED"
    return "CALM"


def classify_asset_umre(
    *,
    adx: float | None,
    trend_slope: float | None,
    vol_ratio: float | None,
    drawdown_pct: float = 0.0,
    prev_regime: AssetRegime | None = None,
    stale_feed: bool = False,
) -> AssetRegime:
    """Classify asset-level causal UMRE state with Schmitt hysteresis and fail-closed VOL_SHOCK."""
    adx_f = _to_finite_float(adx)
    slope_f = _to_finite_float(trend_slope)
    vr_f = _to_finite_float(vol_ratio)
    dd_f = _to_finite_float(drawdown_pct)
    if stale_feed or adx_f is None or slope_f is None or vr_f is None or dd_f is None or vr_f <= 0.0 or adx_f < 0.0:
        return "VOL_SHOCK"

    if vr_f >= 2.35 and slope_f < 0.0 and dd_f >= 8.0:
        return "CRISIS_LIQUIDATION"
    shock_cut = 1.65 if prev_regime == "VOL_SHOCK" else 1.85
    if vr_f >= shock_cut:
        return "VOL_SHOCK"
    comp_cut = 0.80 if prev_regime == "VOL_COMPRESSION" else 0.72
    if vr_f <= comp_cut:
        return "VOL_COMPRESSION"
    trend_cut = 20.0 if prev_regime in ("TREND_BULL", "TREND_BEAR") else 24.0
    if adx_f >= trend_cut:
        return "TREND_BULL" if slope_f >= 0.0 else "TREND_BEAR"
    return "RANGE_NEUTRAL"


def build_umre_snapshot(
    *,
    adx: float | None,
    trend_slope: float | None,
    vol_ratio: float | None,
    vix: float | None,
    vix_term_ratio: float | None = 0.95,
    drawdown_pct: float = 0.0,
    prev_regime: AssetRegime | None = None,
    stale_feed: bool = False,
) -> UmreSnapshot:
    """Build combined 2-layer UMRE snapshot with fail-closed degraded detection."""
    macro = classify_macro_stress(vix, vix_term_ratio, stale_feed=stale_feed)
    asset = classify_asset_umre(
        adx=adx,
        trend_slope=trend_slope,
        vol_ratio=vol_ratio,
        drawdown_pct=drawdown_pct,
        prev_regime=prev_regime,
        stale_feed=stale_feed,
    )
    vr_f = _to_finite_float(vol_ratio)
    adx_f = _to_finite_float(adx)
    slope_f = _to_finite_float(trend_slope)
    degraded = macro == "DEGRADED_DEFENSIVE" or stale_feed or vr_f is None
    reason = "stale_or_invalid_feed_fail_closed" if degraded else f"{asset}@{macro}"
    return UmreSnapshot(
        asset_regime=asset,
        macro_stress=macro,
        vol_ratio=vr_f if vr_f is not None else 0.0,
        adx=adx_f if adx_f is not None else 0.0,
        trend_slope=slope_f if slope_f is not None else 0.0,
        degraded=degraded,
        reason=reason,
    )


def compute_2layer_regime_weight(
    *,
    asset_regime: AssetRegime,
    macro_stress: MacroStressState,
    cell_n: int,
    cell_raw_weight: float,
    global_weight: float = 1.0,
    crisis_hedge: bool = False,
    timesfm_vol_ratio: float = 1.0,
) -> tuple[float, str]:
    """Compute Conservative Fail-Closed Prior × Macro Stress × Tail-Only TimesFM Vol-Shock weight."""
    if macro_stress == "DEGRADED_DEFENSIVE":
        return (0.50, "degraded_defensive_crisis_hedge") if crisis_hedge else (0.0, "degraded_defensive_block")

    tfm_vr = _to_finite_float(timesfm_vol_ratio)
    if tfm_vr is None or tfm_vr <= 0.0:
        return (0.50, "timesfm_vol_invalid_crisis_hedge") if crisis_hedge else (0.0, "timesfm_vol_invalid_fail_closed")

    n_safe = max(0, int(cell_n))
    raw_f = _to_finite_float(cell_raw_weight)
    glob_f = _to_finite_float(global_weight)
    raw_w = max(0.0, min(1.50, raw_f)) if raw_f is not None else 0.0
    glob_w = max(0.0, min(1.35, glob_f)) if glob_f is not None else 0.55

    # Layer 1: Conservative Fail-Closed Prior on untested/sparse cells
    if asset_regime in ("VOL_SHOCK", "CRISIS_LIQUIDATION") and not crisis_hedge and n_safe < 5:
        return 0.0, f"untested_toxic_{asset_regime.lower()}"

    if n_safe == 0:
        l1 = 0.90 if (crisis_hedge and asset_regime in ("TREND_BEAR", "VOL_SHOCK", "CRISIS_LIQUIDATION")) else 0.55
    elif n_safe < 5:
        l1 = (n_safe * raw_w + (5 - n_safe) * 0.65) / 5.0
    else:
        l1 = (n_safe * raw_w + 10.0 * glob_w) / float(n_safe + 10)

    # Layer 2: Macro Stress multiplier
    if macro_stress == "CRISIS":
        l2 = 1.25 if crisis_hedge else 0.50
    elif macro_stress == "ELEVATED":
        l2 = 1.10 if crisis_hedge else 0.85
    else:
        l2 = 1.00

    # Tail-Only TimesFM vol_ratio overlay (dimensionless normalized ratio)
    if tfm_vr >= 2.00:
        if not crisis_hedge:
            return 0.0, f"timesfm_vol_shock_veto(vr={tfm_vr:.2f})"
        l3 = 1.15
    elif tfm_vr >= 1.35:
        l3 = 1.05 if crisis_hedge else 0.50
    else:
        l3 = 1.00

    final_w = round(max(0.0, min(1.50, l1 * l2 * l3)), 4)
    return final_w, f"ok(l1={l1:.2f},l2={l2:.2f},l3={l3:.2f})"
