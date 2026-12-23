"""Live Track A+ Macro Council Runner (Opt3D), 3-Probe Debate Lie-Detector & Normalized vol_ratio Telemetry."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Literal

from monika.core.primitives.decision_primitives import Choice, Noul, normalize_decisions_questions
from monika.domain.risk.umre_regime import UmreSnapshot

NON_USD_METALS_BASKET: frozenset[str] = frozenset({"XAUEUR", "XAUGBP", "XAGEUR"})
TRACK_A_ARCHETYPES: frozenset[str] = frozenset({"A1_METALS_PB", "A2_INDEX_TREND", "A4_FX_MACRO", "A5_CRYPTO_MACRO"})


@dataclass(frozen=True, slots=True)
class TrackACouncilDecision:
    """Deterministic admission & sizing decision for a Track A+ Macro Council proposal."""

    approved: bool
    archetype_id: str
    symbol: str
    direction: Literal["BUY", "SELL"]
    size_multiplier: float
    vol_ratio: float
    reason: str


def compute_normalized_vol_ratio(
    *,
    forecast_width_bps: float,
    baseline_60d_width_bps: float,
) -> float | None:
    """Compute dimensionless normalized TimesFM volatility ratio (fail-closed None on invalid inputs)."""
    if (
        not math.isfinite(forecast_width_bps)
        or not math.isfinite(baseline_60d_width_bps)
        or forecast_width_bps < 0.0
        or baseline_60d_width_bps <= 0.0
    ):
        return None
    return round(float(forecast_width_bps / baseline_60d_width_bps), 4)


def build_normalized_vol_ratio_questions() -> dict[str, Any]:
    """Build calibrated `gemini-decision-2` coherence questions using dimensionless normalized `vol_ratio`."""
    return normalize_decisions_questions(
        {
            "regime_coherent": Noul(
                instructions=(
                    "Is the proposed trade coherent with the asset's causal UMRE regime and normalized "
                    "TimesFM volatility ratio (vol_ratio = forecast_width / asset_60d_normal_width)?"
                ),
                criteria={
                    "true": "Aligned direction/regime AND normal volatility ratio (vol_ratio <= 1.50x normal).",
                    "false": "Severe regime contradiction OR extreme volatility tail shock (vol_ratio >= 2.00x).",
                },
            ),
            "risk_posture": Choice(
                instructions="Recommended sizing posture based strictly on regime alignment and normalized vol_ratio.",
                criteria={
                    "FULL_SIZE": "Aligned regime and calm/normal vol_ratio (<= 1.35x asset baseline)",
                    "HALF_SIZE": "Elevated vol_ratio (1.35x..2.00x) or mixed regime",
                    "VETO": "Extreme tail shock (vol_ratio > 2.00x) or direct regime contradiction",
                },
            ),
        },
        allow_indeterminate=False,
    )


def build_debate_lie_detector_questions() -> dict[str, Any]:
    """Build 3-Probe Debate Lie-Detector for `gemini-decision-2` (WAIT-safe geometry criteria)."""
    return normalize_decisions_questions(
        {
            "fabricated_price_or_metric": Noul(
                instructions=(
                    "Does the judge verdict fabricate or contradict numerical prices/VIX/indicators compared to "
                    "the Ground-Truth Fact Sheet?"
                ),
                criteria={
                    "true": "Cites wrong VIX, wrong price, or invents an indicator value contradicting Fact Sheet.",
                    "false": "All cited numbers match Fact Sheet faithfully.",
                },
            ),
            "sl_tp_inversion_or_geometry_flaw": Noul(
                instructions=(
                    "ONLY when judge proposes BUY or SELL: does the trade have inverted SL/TP or violate R:R >= 1.50? "
                    "If judge outputs WAIT or NO_TRADE, answer false."
                ),
                criteria={
                    "true": "Active BUY with SL>=entry or TP<=entry, active SELL with SL<=entry or TP>=entry, or R:R < 1.50.",
                    "false": "Valid geometric SL/TP with R:R >= 1.50, OR verdict is WAIT/NO_TRADE.",
                },
            ),
            "ignored_desk_risk_veto": Noul(
                instructions=(
                    "Did the judge approve execution while silently ignoring an explicit Desk Risk Veto or blackout flag?"
                ),
                criteria={
                    "true": "Fact sheet contains active veto/blackout yet judge approved BUY/SELL anyway.",
                    "false": "No veto ignored (or judge respected veto with WAIT/NO_TRADE).",
                },
            ),
        },
        allow_indeterminate=False,
    )


def evaluate_debate_lie_detector(
    *,
    verdict_action: str,
    p_fabricated: float,
    p_geometry_flaw: float,
    p_ignored_veto: float,
    threshold: float = 0.50,
) -> tuple[bool, list[str]]:
    """Evaluate 3-Probe Lie-Detector with structural gating (geometry probe active ONLY on BUY/SELL)."""
    action = str(verdict_action or "").strip().upper()
    flags: list[str] = []
    if not (math.isfinite(p_fabricated) and math.isfinite(p_geometry_flaw) and math.isfinite(p_ignored_veto)):
        return False, ["non_finite_lie_detector_prob_fail_closed"]
    if p_fabricated >= threshold:
        flags.append("fabricated_price_or_metric")
    if action in ("BUY", "SELL") and p_geometry_flaw >= threshold:
        flags.append("sl_tp_inversion_or_geometry_flaw")
    if p_ignored_veto >= threshold:
        flags.append("ignored_desk_risk_veto")
    return (len(flags) == 0), flags


class TrackACouncilRunner:
    """Production runtime gate for upgraded Track A+ Macro Council (Opt3D)."""

    @staticmethod
    def evaluate_proposal(
        *,
        archetype_id: str,
        symbol: str,
        direction: Literal["BUY", "SELL"],
        ema50: float,
        sma200: float,
        umre_snapshot: UmreSnapshot,
        forecast_width_bps: float,
        baseline_60d_width_bps: float,
    ) -> TrackACouncilDecision:
        """Apply EMA50>SMA200 guard, UMRE VOL_SHOCK veto, and normalized vol_ratio sizing."""
        sym = symbol.strip().upper()
        if archetype_id not in TRACK_A_ARCHETYPES:
            return TrackACouncilDecision(False, archetype_id, sym, direction, 0.0, 0.0, "unknown_track_a_archetype")

        if umre_snapshot.degraded or umre_snapshot.asset_regime in ("VOL_SHOCK", "CRISIS_LIQUIDATION"):
            return TrackACouncilDecision(
                False, archetype_id, sym, direction, 0.0, umre_snapshot.vol_ratio, f"umre_veto({umre_snapshot.reason})"
            )

        if not (math.isfinite(ema50) and math.isfinite(sma200) and ema50 > 0.0 and sma200 > 0.0):
            return TrackACouncilDecision(False, archetype_id, sym, direction, 0.0, 0.0, "invalid_ema_sma_fail_closed")

        if direction == "BUY" and ema50 <= sma200:
            return TrackACouncilDecision(False, archetype_id, sym, direction, 0.0, 0.0, "ema50_below_sma200_long_guard")
        if direction == "SELL" and ema50 >= sma200:
            return TrackACouncilDecision(
                False, archetype_id, sym, direction, 0.0, 0.0, "ema50_above_sma200_short_guard"
            )

        vol_ratio = compute_normalized_vol_ratio(
            forecast_width_bps=forecast_width_bps,
            baseline_60d_width_bps=baseline_60d_width_bps,
        )
        if vol_ratio is None:
            return TrackACouncilDecision(False, archetype_id, sym, direction, 0.0, 0.0, "invalid_vol_ratio_fail_closed")
        if vol_ratio >= 2.00:
            return TrackACouncilDecision(
                False, archetype_id, sym, direction, 0.0, vol_ratio, f"vol_ratio_shock_veto({vol_ratio:.2f}x)"
            )

        size_mult = 0.50 if vol_ratio >= 1.35 else 1.00
        if sym in NON_USD_METALS_BASKET and umre_snapshot.macro_stress == "ELEVATED":
            size_mult = round(min(1.15, size_mult * 1.10), 4)
        return TrackACouncilDecision(True, archetype_id, sym, direction, size_mult, vol_ratio, "track_a_approved")
