"""Canonical SleevePolicy SSOT for Dual-Track Hybrid v5.0 (core layer, zero outer deps)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

TrackName = Literal["quant", "ai"]
CognitiveTrackName = Literal["track1_text", "track2_multimodal"]
PromptPackId = Literal["equity_mr", "equity_short", "metals_visual", "fx_carry", "crypto_trend", "none"]
TimesfmTf = Literal["M15", "H1", "H4", "D1"]
NewsExemption = Literal["none", "usd_only", "all"]

DEFAULT_PRIORITY_TIER: int = 5


@dataclass(frozen=True, slots=True)
class SleevePolicy:
    """Single source of truth for sleeve routing, priority tiering, exemptions, and exits."""

    strategy_id: str
    track: TrackName
    engine_leg: str
    priority_tier: int
    cognitive_track: CognitiveTrackName
    prompt_pack_id: PromptPackId
    timesfm_tf: TimesfmTf
    timesfm_expectancy_exempt: bool
    macro_regime_gate_exempt: bool
    news_exemption: NewsExemption
    blackout_currencies: tuple[str, ...]
    base_win_rate: float
    is_isolated_core: bool
    exit_mode: str


_RAW_POLICIES: tuple[SleevePolicy, ...] = (
    SleevePolicy(
        strategy_id="connors_rsi2_equity",
        track="quant",
        engine_leg="us_equity",
        priority_tier=1,
        cognitive_track="track1_text",
        prompt_pack_id="equity_mr",
        timesfm_tf="D1",
        timesfm_expectancy_exempt=True,
        macro_regime_gate_exempt=True,
        news_exemption="usd_only",
        blackout_currencies=("USD",),
        base_win_rate=0.72,
        is_isolated_core=True,
        exit_mode="equity_sma5_d1",
    ),
    SleevePolicy(
        strategy_id="index_ibs_pullback",
        track="quant",
        engine_leg="index_ibs",
        priority_tier=1,
        cognitive_track="track1_text",
        prompt_pack_id="equity_mr",
        timesfm_tf="D1",
        timesfm_expectancy_exempt=True,
        macro_regime_gate_exempt=True,
        news_exemption="usd_only",
        blackout_currencies=("USD",),
        base_win_rate=0.70,
        is_isolated_core=True,
        exit_mode="equity_sma5_d1",
    ),
    SleevePolicy(
        strategy_id="metals_donchian_trend",
        track="quant",
        engine_leg="quant_metals",
        priority_tier=2,
        cognitive_track="track2_multimodal",
        prompt_pack_id="metals_visual",
        timesfm_tf="H4",
        timesfm_expectancy_exempt=True,
        macro_regime_gate_exempt=True,
        news_exemption="all",
        blackout_currencies=("USD",),
        base_win_rate=0.50,
        is_isolated_core=True,
        exit_mode="metals_h4_ema20_trail",
    ),
    SleevePolicy(
        strategy_id="london_gold_breakout",
        track="quant",
        engine_leg="quant_metals",
        priority_tier=2,
        cognitive_track="track2_multimodal",
        prompt_pack_id="metals_visual",
        timesfm_tf="H1",
        timesfm_expectancy_exempt=True,
        macro_regime_gate_exempt=False,
        news_exemption="none",
        blackout_currencies=("USD", "EUR", "GBP"),
        base_win_rate=0.54,
        is_isolated_core=True,
        exit_mode="london_gold_intraday",
    ),
    SleevePolicy(
        strategy_id="fx_yield_carry_jpy",
        track="quant",
        engine_leg="fx_carry",
        priority_tier=2,
        cognitive_track="track1_text",
        prompt_pack_id="fx_carry",
        timesfm_tf="D1",
        timesfm_expectancy_exempt=True,
        macro_regime_gate_exempt=True,
        news_exemption="all",
        blackout_currencies=("USD", "JPY", "EUR", "GBP", "AUD", "CAD", "CHF", "NZD"),
        base_win_rate=0.50,
        is_isolated_core=True,
        exit_mode="d1_atr_trail",
    ),
    SleevePolicy(
        strategy_id="crypto_asymmetric_trend",
        track="quant",
        engine_leg="trend_crypto",
        priority_tier=2,
        cognitive_track="track1_text",
        prompt_pack_id="crypto_trend",
        timesfm_tf="D1",
        timesfm_expectancy_exempt=True,
        macro_regime_gate_exempt=True,
        news_exemption="all",
        blackout_currencies=("USD",),
        base_win_rate=0.43,
        is_isolated_core=True,
        exit_mode="d1_atr_trail",
    ),
    SleevePolicy(
        strategy_id="crypto_donchian_h4",
        track="quant",
        engine_leg="trend_crypto",
        priority_tier=2,
        cognitive_track="track2_multimodal",
        prompt_pack_id="crypto_trend",
        timesfm_tf="H4",
        timesfm_expectancy_exempt=True,
        macro_regime_gate_exempt=True,
        news_exemption="all",
        blackout_currencies=("USD",),
        base_win_rate=0.45,
        is_isolated_core=True,
        exit_mode="crypto_donchian_h4",
    ),
    SleevePolicy(
        strategy_id="equity_intraday_gap_fade",
        track="quant",
        engine_leg="us_equity",
        priority_tier=3,
        cognitive_track="track1_text",
        prompt_pack_id="equity_mr",
        timesfm_tf="D1",
        timesfm_expectancy_exempt=True,
        macro_regime_gate_exempt=True,
        news_exemption="usd_only",
        blackout_currencies=("USD",),
        base_win_rate=0.60,
        is_isolated_core=True,
        exit_mode="equity_intraday_eod",
    ),
    SleevePolicy(
        strategy_id="equity_gap_fade_bear_short",
        track="quant",
        engine_leg="us_equity",
        priority_tier=4,
        cognitive_track="track1_text",
        prompt_pack_id="equity_short",
        timesfm_tf="D1",
        timesfm_expectancy_exempt=False,
        macro_regime_gate_exempt=True,
        news_exemption="usd_only",
        blackout_currencies=("USD",),
        base_win_rate=0.60,
        is_isolated_core=True,
        exit_mode="equity_sma5_d1",
    ),
    SleevePolicy(
        strategy_id="macro_regime_council",
        track="ai",
        engine_leg="ai_council",
        priority_tier=5,
        cognitive_track="track2_multimodal",
        prompt_pack_id="none",
        timesfm_tf="H4",
        timesfm_expectancy_exempt=False,
        macro_regime_gate_exempt=False,
        news_exemption="none",
        blackout_currencies=("USD", "EUR", "GBP", "JPY"),
        base_win_rate=0.62,
        is_isolated_core=False,
        exit_mode="macro_council_fixed_horizon",
    ),
    SleevePolicy(
        strategy_id="ai_confluence",
        track="ai",
        engine_leg="ai_council",
        priority_tier=5,
        cognitive_track="track2_multimodal",
        prompt_pack_id="none",
        timesfm_tf="H4",
        timesfm_expectancy_exempt=False,
        macro_regime_gate_exempt=False,
        news_exemption="none",
        blackout_currencies=("USD", "EUR", "GBP", "JPY"),
        base_win_rate=0.55,
        is_isolated_core=False,
        exit_mode="ai_r_ratchet",
    ),
)

SLEEVE_POLICIES: Mapping[str, SleevePolicy] = MappingProxyType({p.strategy_id: p for p in _RAW_POLICIES})

CORE_QUANT_ISOLATED_STRATEGIES: frozenset[str] = frozenset(p.strategy_id for p in _RAW_POLICIES if p.is_isolated_core)

QUANT_SLEEVE_IDS: frozenset[str] = frozenset(p.strategy_id for p in _RAW_POLICIES if p.track == "quant")


def get_sleeve_policy(strategy_id: str | None) -> SleevePolicy | None:
    """Lookup canonical SleevePolicy by normalized strategy ID, or None if unknown."""
    if not strategy_id:
        return None
    return SLEEVE_POLICIES.get(str(strategy_id).strip().lower())


def get_priority_tier(strategy_id: str | None) -> int:
    """Return cross-sleeve dispatch priority tier (1=highest T1 S1/S2 .. 5=AI/default)."""
    pol = get_sleeve_policy(strategy_id)
    return pol.priority_tier if pol is not None else DEFAULT_PRIORITY_TIER


__all__ = [
    "CORE_QUANT_ISOLATED_STRATEGIES",
    "DEFAULT_PRIORITY_TIER",
    "QUANT_SLEEVE_IDS",
    "SLEEVE_POLICIES",
    "SleevePolicy",
    "get_priority_tier",
    "get_sleeve_policy",
]
