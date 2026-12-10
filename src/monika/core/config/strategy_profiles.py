"""
Single Source of Truth (SSOT) for Monika Multi-Asset Quantitative Strategy Profiles.

Defines verified risk, slot-decay, universe, and strategy activation presets:
- profile_a_conservative: T3 1.85% (~210% CAGR, ~1,034 trades/yr, ~64.7% WR, ~27.6% MTM DD)
- profile_b_optimal: T4 2.00% (~240% CAGR, ~1,035 trades/yr, ~64.6% WR, ~29.4% MTM DD)
- profile_c_low_dd: Tighter 1.50% (~165-185% CAGR, ~66% WR, ~21.7% Core / 24.4% LowDD)
- ai_only: Classic LLM-led pipeline defaults (clean-install baseline)
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from monika.core.config.risk_defaults import (
    DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
    DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT,
    DEFAULT_MIN_RR_RATIO,
)

logger = logging.getLogger("TradingAgent.Config.StrategyProfiles")

DecisionMode = Literal["ai_only", "hybrid", "quant_profile"]
AIEngineMode = Literal["classic_confluence", "macro_regime_council"]


class _UnsetSentinel:
    pass


_UNSET = _UnsetSentinel()


@dataclass(frozen=True)
class StrategyProfileSpec:
    """Immutable specification of a selectable trading strategy profile."""

    profile_id: str
    label: str
    short_name: str
    description: str
    decision_mode: DecisionMode
    expected_trades_per_year: str
    expected_win_rate_pct: str
    expected_cagr_pct: str
    expected_max_dd_pct: str
    risk: dict[str, Any]
    strategies: dict[str, dict[str, Any]]
    asset_universe: list[str]
    quant_universe_file: str | None = None
    aliases: tuple[str, ...] = field(default_factory=tuple)
    auto_execute_min_confluence: int | None = None
    ai_engine: AIEngineMode = "classic_confluence"
    is_custom: bool = False
    custom_strategy_ids: tuple[str, ...] = field(default_factory=tuple)
    custom_profile_certification_hmac: str | None = None


DEFAULT_QUANT_SLOT_DECAY_12: list[float] = [
    1.0,
    0.85,
    0.70,
    0.60,
    0.50,
    0.45,
    0.40,
    0.35,
    0.32,
    0.30,
    0.28,
    0.28,
]

DEFAULT_QUANT_SLOT_DECAY_10: list[float] = [
    1.0,
    0.85,
    0.70,
    0.60,
    0.50,
    0.45,
    0.40,
    0.35,
    0.32,
    0.30,
]

QUANT_ASSET_UNIVERSE: list[str] = ["XAUUSD", "XAGUSD", "US500"]
CLASSIC_ASSET_UNIVERSE: list[str] = [
    "XAUUSD",
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "AUDUSD",
    "XTIUSD",
    "BTCUSD",
    "XBRUSD",
]
MACRO_COUNCIL_35_UNIVERSE: list[str] = [
    "US500",
    "US100",
    "US30",
    "JP225",
    "DE30",
    "UK100",
    "EU50",
    "FR40",
    "AU200",
    "HK50",
    "XAUUSD",
    "XAGUSD",
    "XAUEUR",
    "XAUGBP",
    "XAGEUR",
    "XTIUSD",
    "XBRUSD",
    "BTCUSD",
    "ETHUSD",
    "AUDCAD",
    "AUDCHF",
    "AUDJPY",
    "AUDNZD",
    "CADJPY",
    "CHFJPY",
    "EURAUD",
    "EURCAD",
    "EURJPY",
    "EURNZD",
    "GBPAUD",
    "GBPCAD",
    "GBPCHF",
    "GBPJPY",
    "GBPNZD",
    "NZDJPY",
]
US_EQUITIES_303_UNIVERSE_FILE = "config/universes/us_equities_303.json"

_COUNCIL_RESET_RISK_KEYS: tuple[str, ...] = (
    "index_ibs_max_concurrent",
    "ai_council_max_concurrent",
    "ai_council_risk_percent_per_trade",
    "ai_council_use_judge_tier_sizing",
    "strategy_min_rr_overrides",
    "max_spread_to_tp_ratio",
    "group_position_limits",
    "index_overlap_policy",
    "sleeve_vol_parity_multipliers",
    "group_slot_decay_weights",
)

KNOWN_BUILTIN_STRATEGY_IDS: tuple[str, ...] = (
    "asia_brk_metals",
    "asian_range_fade",
    "bb_volume_profile",
    "bollinger_reversion",
    "btc_donchian_breakout",
    "btc_us_momentum",
    "btcusd_dynamic_donchian",
    "connors_rsi2_equity",
    "crude_london_breakout",
    "crypto_donchian_h4",
    "cta_d1_trend",
    "donchian_breakout",
    "equity_intraday_gap_fade",
    "gap_fade",
    "gbpusd_trend_breakout",
    "index_ibs_pullback",
    "liquidity_sweep",
    "london_gold_breakout",
    "london_trend_breakout",
    "metals_donchian_trend",
    "smc_fvg",
    "smt_divergence",
    "tokyo_open_sweep",
    "tokyo_range_fade",
    "trend_trailing",
    "tri_convergent_alpha",
    "tsm_momentum",
    "usdjpy_atr_exhaustion",
    "vwap_mean_reversion",
    "xau_trend_engine",
    "xauusd_atr_exhaustion",
    "xti_pairs_readiness",
    "xtiusd_atr_exhaustion",
)

DETERMINISTIC_QUANT_PROFILE_STRATEGIES: frozenset[str] = frozenset(
    {
        "connors_rsi2_equity",
        "index_ibs_pullback",
        "asia_brk_metals",
        "metals_donchian_trend",
        "cta_d1_trend",
        "london_gold_breakout",
        "crypto_donchian_h4",
        "equity_intraday_gap_fade",
    }
)


def _quant_strategies_config(rsi_entry_max: float) -> dict[str, dict[str, Any]]:
    return {
        "connors_rsi2_equity": {
            "enabled": True,
            "rsi_entry_max": float(rsi_entry_max),
            "max_hold_trading_days": 8,
            "atr_sl_mult": 2.0,
            "atr_tp_mult": 3.0,
        },
        "asia_brk_metals": {
            "enabled": True,
            "be_trigger_r": 0.65,
            "be_lock_r": 0.15,
            "max_hold_hours": 12.0,
        },
        "metals_donchian_trend": {
            "enabled": True,
            "donchian_period": 20,
            "trail_trigger_r": 1.2,
            "max_hold_hours": 192.0,
        },
    }


STRATEGY_PROFILES: dict[str, StrategyProfileSpec] = {
    "profile_a_conservative": StrategyProfileSpec(
        profile_id="profile_a_conservative",
        label="Profil A — Conservative Quantitative (T3 1.85%)",
        short_name="Profil A (Conservative)",
        description="303 US Equity D1 Connors RSI2<=20 + Gold/Silver Asia Break & Donchian Trend (1.85% base risk).",
        decision_mode="quant_profile",
        expected_trades_per_year="~1,034",
        expected_win_rate_pct="~64.7%",
        expected_cagr_pct="~210.3%",
        expected_max_dd_pct="~27.6% MTM",
        risk={
            "risk_percent_per_trade": 1.85,
            "dynamic_risk_scaling": False,
            "dynamic_risk_max_pct": 1.85,
            "max_risk_amount_usd": None,
            "max_daily_drawdown_percent": 9.5,
            "daily_drawdown_limit": 9.5,
            "max_weekly_drawdown_percent": 16.5,
            "max_portfolio_heat_pct": 20.0,
            "max_concurrent_positions": 14,
            "us_equity_max_concurrent": 12,
            "metals_max_concurrent": 2,
            "metals_risk_multiplier": 1.5,
            "max_daily_trades": 30,
            "min_rr_ratio": DEFAULT_MIN_RR_RATIO,
            "slot_decay_weights": list(DEFAULT_QUANT_SLOT_DECAY_12),
        },
        strategies=_quant_strategies_config(rsi_entry_max=20.0),
        asset_universe=list(QUANT_ASSET_UNIVERSE),
        quant_universe_file=US_EQUITIES_303_UNIVERSE_FILE,
        aliases=("a", "profil_a", "profile_a", "t3", "conservative"),
    ),
    "profile_b_optimal": StrategyProfileSpec(
        profile_id="profile_b_optimal",
        label="Profil B — Optimal Balanced Quantitative (T4 2.00%)",
        short_name="Profil B (Optimal)",
        description="Recommended highest Sharpe/CAGR sweet spot across 303 US Equities + Metals (2.00% base risk).",
        decision_mode="quant_profile",
        expected_trades_per_year="~1,035",
        expected_win_rate_pct="~64.6%",
        expected_cagr_pct="~240.1%",
        expected_max_dd_pct="~29.4% MTM",
        risk={
            "risk_percent_per_trade": 2.0,
            "dynamic_risk_scaling": False,
            "dynamic_risk_max_pct": 2.0,
            "max_risk_amount_usd": None,
            "max_daily_drawdown_percent": 10.5,
            "daily_drawdown_limit": 10.5,
            "max_weekly_drawdown_percent": 18.0,
            "max_portfolio_heat_pct": 21.5,
            "max_concurrent_positions": 14,
            "us_equity_max_concurrent": 12,
            "metals_max_concurrent": 2,
            "metals_risk_multiplier": 1.5,
            "max_daily_trades": 30,
            "min_rr_ratio": DEFAULT_MIN_RR_RATIO,
            "slot_decay_weights": list(DEFAULT_QUANT_SLOT_DECAY_12),
        },
        strategies=_quant_strategies_config(rsi_entry_max=20.0),
        asset_universe=list(QUANT_ASSET_UNIVERSE),
        quant_universe_file=US_EQUITIES_303_UNIVERSE_FILE,
        aliases=("b", "profil_b", "profile_b", "t4", "optimal", "recommended"),
    ),
    "profile_c_low_dd": StrategyProfileSpec(
        profile_id="profile_c_low_dd",
        label="Profil C — Low-DD Tighter Drawdown Guard (1.50%)",
        short_name="Profil C (Low-DD)",
        description="Tighter RSI(2)<=15 equity filter, max 10 equity slots, 1.50% risk for capped ~21-24% drawdown.",
        decision_mode="quant_profile",
        expected_trades_per_year="~850-950",
        expected_win_rate_pct="~66.0%",
        expected_cagr_pct="~165-185%",
        expected_max_dd_pct="~21.7% Core / 24.4% Worst",
        risk={
            "risk_percent_per_trade": 1.5,
            "dynamic_risk_scaling": False,
            "dynamic_risk_max_pct": 1.5,
            "max_risk_amount_usd": None,
            "max_daily_drawdown_percent": 8.0,
            "daily_drawdown_limit": 8.0,
            "max_weekly_drawdown_percent": 15.0,
            "max_portfolio_heat_pct": 16.0,
            "max_concurrent_positions": 12,
            "us_equity_max_concurrent": 10,
            "metals_max_concurrent": 2,
            "metals_risk_multiplier": 1.5,
            "max_daily_trades": 25,
            "min_rr_ratio": DEFAULT_MIN_RR_RATIO,
            "slot_decay_weights": list(DEFAULT_QUANT_SLOT_DECAY_10),
        },
        strategies=_quant_strategies_config(rsi_entry_max=15.0),
        asset_universe=list(QUANT_ASSET_UNIVERSE),
        quant_universe_file=US_EQUITIES_303_UNIVERSE_FILE,
        aliases=("c", "profil_c", "profile_c", "low_dd", "lowdd"),
    ),
    "ai_only": StrategyProfileSpec(
        profile_id="ai_only",
        label="AI Only — Classic Multi-Agent LLM Pipeline",
        short_name="AI Only (Classic)",
        description="Standard LLM-led analysis & debate pipeline across FX, Metals, Oil, and Crypto.",
        decision_mode="ai_only",
        expected_trades_per_year="Selective Discretionary",
        expected_win_rate_pct="N/A",
        expected_cagr_pct="N/A",
        expected_max_dd_pct="15% Weekly Guard",
        risk={
            "risk_percent_per_trade": 1.0,
            "dynamic_risk_scaling": True,
            "dynamic_risk_max_pct": 1.0,
            "max_risk_amount_usd": 1000.0,
            "max_daily_drawdown_percent": DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
            "daily_drawdown_limit": DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
            "max_weekly_drawdown_percent": DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT,
            "max_portfolio_heat_pct": 4.0,
            "max_concurrent_positions": 5,
            "us_equity_max_concurrent": 3,
            "metals_max_concurrent": 2,
            "metals_risk_multiplier": 1.0,
            "max_daily_trades": 8,
            "min_rr_ratio": DEFAULT_MIN_RR_RATIO,
            "slot_decay_weights": None,
        },
        strategies={
            "connors_rsi2_equity": {"enabled": False},
            "asia_brk_metals": {"enabled": False},
            "metals_donchian_trend": {"enabled": False},
            "cta_d1_trend": {"enabled": False},
            "index_ibs_pullback": {"enabled": False},
        },
        asset_universe=list(CLASSIC_ASSET_UNIVERSE),
        quant_universe_file=None,
        aliases=("classic", "default", "ai"),
    ),
    "hybrid_optimal": StrategyProfileSpec(
        profile_id="hybrid_optimal",
        label="Hybrid Optimal — Multi-Asset Fortress + AI Confluence (C13)",
        short_name="Hybrid Fortress (C13)",
        description=(
            "Proven Multi-Asset Fortress (CORE-2): Stage 2 AI Confluence>=12 (0.50x + R-ratchet) paired with "
            "303 US Equities Connors RSI(2) panic-gap high-vol (ATR%>=3%, gap<=-0.20 ATR, US500 RSI2<=35, SL 3.0 ATR) "
            "and US100/US500/US30 Index IBS<=0.20 + RSI(2)<=20 Pullback (SL 3.0 ATR, SMA5 exit)."
        ),
        decision_mode="hybrid",
        expected_trades_per_year="~98",
        expected_win_rate_pct="~73.7%",
        expected_cagr_pct="not claimed (OOS-validated WR/PF/DD only)",
        expected_max_dd_pct="~6.4%",
        risk={
            "risk_percent_per_trade": 1.5,
            "dynamic_risk_scaling": False,
            "dynamic_risk_max_pct": 1.5,
            "max_risk_amount_usd": None,
            "max_daily_drawdown_percent": 5.0,
            "daily_drawdown_limit": 5.0,
            "max_weekly_drawdown_percent": 10.0,
            "max_portfolio_heat_pct": 12.0,
            "max_concurrent_positions": 10,
            "us_equity_max_concurrent": 6,
            "metals_max_concurrent": 3,
            "metals_risk_multiplier": 1.0,
            "ai_risk_multiplier": 0.50,
            "max_daily_trades": 30,
            "min_rr_ratio": DEFAULT_MIN_RR_RATIO,
            "slot_decay_weights": [1.0, 0.80, 0.65, 0.55, 0.45, 0.40],
        },
        strategies={
            "connors_rsi2_equity": {
                "enabled": True,
                "rsi_entry_max": 20.0,
                "max_hold_trading_days": 8,
                "min_price_usd": 10.0,
                "atr_sl_mult": 3.0,
                "atr_tp_mult": 4.5,
                "min_atr_pct": 0.03,
                "max_open_gap_atr": -0.20,
                "spx_rsi2_max": 35.0,
                "ranking_mode": "atr_pct",
            },
            "asia_brk_metals": {"enabled": False},
            "metals_donchian_trend": {"enabled": False},
            "cta_d1_trend": {"enabled": False},
            "index_ibs_pullback": {
                "enabled": True,
                "applicable_symbols": ["US100", "US500", "US30"],
                "ibs_max": 0.20,
                "rsi2_max": 20.0,
                "max_open_gap_atr": 0.50,
                "sl_atr_mult": 3.0,
                "tp_rr_mult": 4.0,
                "max_hold_trading_days": 7,
            },
            "london_gold_breakout": {"enabled": False},
        },
        asset_universe=[*CLASSIC_ASSET_UNIVERSE, "ETHUSD", "SOLUSD", "US100", "US500", "US30"],
        quant_universe_file=US_EQUITIES_303_UNIVERSE_FILE,
        aliases=("hybrid", "c13", "balanced_hybrid", "hybrid_c13", "fortress", "hybrid_fortress"),
        auto_execute_min_confluence=12,
    ),
    "hybrid_macro_council": StrategyProfileSpec(
        profile_id="hybrid_macro_council",
        label="Hybrid Macro Council — Quant CORE-2 + 8-Agent Macro-Regime AI (OPT-A)",
        short_name="Hybrid Macro Council",
        description=(
            "Parallel Hybrid Fortress (OPT-A): OOS-proven Quant CORE-2 (303 US Equities Connors RSI(2) + "
            "US100/US500/US30 Index IBS) paired with 8-Agent Macro-Regime Archetype Council "
            "(35 symbols across 5 non-correlated asset pillars, zero-lookahead H1/H4/D1 archetypes, "
            "pure CAP8 + JudgeTier 0.40% risk, quant_priority_exclusive on US3 indices)."
        ),
        decision_mode="hybrid",
        expected_trades_per_year="~1,100 AI + ~87 Quant (~22.7/wk)",
        expected_win_rate_pct="~81.6% combined (~82.2% AI / ~74.2% Quant)",
        expected_cagr_pct="not claimed (7Y unified OOS + blind WR/PF/MTM-DD verified)",
        expected_max_dd_pct="~10.8% combined MTM (~11.9% at 1.5x stress)",
        risk={
            "risk_percent_per_trade": 1.5,
            "dynamic_risk_scaling": False,
            "dynamic_risk_max_pct": 1.5,
            "max_risk_amount_usd": None,
            "max_daily_drawdown_percent": 5.0,
            "daily_drawdown_limit": 5.0,
            "max_weekly_drawdown_percent": 10.0,
            "max_portfolio_heat_pct": 14.0,
            "max_concurrent_positions": 17,
            "us_equity_max_concurrent": 6,
            "index_ibs_max_concurrent": 3,
            "ai_council_max_concurrent": 8,
            "ai_council_risk_percent_per_trade": 0.40,
            "ai_council_use_judge_tier_sizing": True,
            "metals_max_concurrent": 2,
            "metals_risk_multiplier": 1.0,
            "ai_risk_multiplier": 1.0,
            "max_daily_trades": 30,
            "min_rr_ratio": DEFAULT_MIN_RR_RATIO,
            "strategy_min_rr_overrides": {"macro_regime_council": 0.20},
            "max_spread_to_tp_ratio": 0.06,
            "group_position_limits": {
                "INDICES": 4,
                "METALS": 2,
                "ENERGY": 2,
                "CRYPTO": 2,
                "FX_CROSSES": 3,
                "US_EQUITIES": 6,
                "USD_MAJORS": 3,
            },
            "index_overlap_policy": "quant_priority_exclusive",
            "slot_decay_weights": [1.0, 0.80, 0.65, 0.55, 0.45, 0.40],
        },
        strategies={
            "connors_rsi2_equity": {
                "enabled": True,
                "rsi_entry_max": 20.0,
                "max_hold_trading_days": 8,
                "min_price_usd": 10.0,
                "atr_sl_mult": 3.0,
                "atr_tp_mult": 4.5,
                "min_atr_pct": 0.03,
                "max_open_gap_atr": -0.20,
                "spx_rsi2_max": 35.0,
                "ranking_mode": "atr_pct",
            },
            "asia_brk_metals": {"enabled": False},
            "metals_donchian_trend": {"enabled": False},
            "cta_d1_trend": {"enabled": False},
            "index_ibs_pullback": {
                "enabled": True,
                "applicable_symbols": ["US100", "US500", "US30"],
                "ibs_max": 0.20,
                "rsi2_max": 20.0,
                "max_open_gap_atr": 0.50,
                "sl_atr_mult": 3.0,
                "tp_rr_mult": 4.0,
                "max_hold_trading_days": 7,
            },
            "london_gold_breakout": {"enabled": False},
        },
        asset_universe=list(MACRO_COUNCIL_35_UNIVERSE),
        quant_universe_file=US_EQUITIES_303_UNIVERSE_FILE,
        aliases=("macro_council", "hybrid_council", "council", "council_hybrid"),
        ai_engine="macro_regime_council",
    ),
}


def _build_alias_lookup() -> dict[str, str]:
    lookup: dict[str, str] = {}
    for pid, spec in STRATEGY_PROFILES.items():
        lookup[pid.lower()] = pid
        for alias in spec.aliases:
            lookup[alias.lower()] = pid
    return lookup


_ALIAS_TO_PROFILE_ID: dict[str, str] = _build_alias_lookup()


class StrategyProfileService:
    """Unified Single Source of Truth helper for inspecting and switching active strategy profiles."""

    @staticmethod
    def resolve_profile_id(name: str) -> str:
        """Resolve a user-facing alias or profile ID into a canonical profile key."""
        from monika.core.config._custom_profile_bridge import resolve_profile_id_with_custom

        return resolve_profile_id_with_custom(name, STRATEGY_PROFILES, _ALIAS_TO_PROFILE_ID, StrategyProfileSpec)

    @classmethod
    def get_profile(cls, name: str) -> StrategyProfileSpec:
        """Return StrategyProfileSpec for a profile ID or alias."""
        from monika.core.config._custom_profile_bridge import get_profile_with_custom

        return get_profile_with_custom(name, STRATEGY_PROFILES, _ALIAS_TO_PROFILE_ID, StrategyProfileSpec)

    @staticmethod
    def list_profiles() -> list[StrategyProfileSpec]:
        """Return ordered list of all available strategy profiles."""
        from monika.core.config._custom_profile_bridge import list_profiles_with_custom

        return list_profiles_with_custom(STRATEGY_PROFILES, _ALIAS_TO_PROFILE_ID, StrategyProfileSpec)

    @classmethod
    def build_settings_patch(
        cls,
        profile_name: str,
        *,
        decision_mode_override: DecisionMode | None = None,
        max_risk_amount_usd_override: float | None | _UnsetSentinel = _UNSET,
    ) -> dict[str, Any]:
        """Construct the atomic configuration update dict for a given profile."""
        spec = cls.get_profile(profile_name)
        risk_patch = copy.deepcopy(spec.risk)
        for reset_key in _COUNCIL_RESET_RISK_KEYS:
            risk_patch.setdefault(reset_key, None)
        if not isinstance(max_risk_amount_usd_override, _UnsetSentinel):
            risk_patch["max_risk_amount_usd"] = max_risk_amount_usd_override

        strategies_patch: dict[str, dict[str, Any]] = {sid: {"enabled": False} for sid in KNOWN_BUILTIN_STRATEGY_IDS}
        for sid, scfg in copy.deepcopy(spec.strategies).items():
            strategies_patch[sid] = scfg

        eff_decision_mode: DecisionMode = decision_mode_override or spec.decision_mode
        trading_patch: dict[str, Any] = {
            "strategy_profile": spec.profile_id,
            "decision_mode": eff_decision_mode,
            "ai_engine": spec.ai_engine,
            "allow_hedging": False,
            "asset_universe": list(spec.asset_universe),
            "symbols": list(spec.asset_universe),
            "quant_universe_file": spec.quant_universe_file,
            "risk": risk_patch,
            "edge_strategy": {
                "strategies": strategies_patch,
                "custom_strategy_ids": list(spec.custom_strategy_ids) if spec.is_custom else [],
                "custom_profile_certification_hmac": spec.custom_profile_certification_hmac if spec.is_custom else None,
            },
        }
        if spec.auto_execute_min_confluence is not None:
            trading_patch["auto_execute_min_confluence"] = int(spec.auto_execute_min_confluence)
        return {"trading": trading_patch}

    @classmethod
    def apply_profile(
        cls,
        profile_name: str,
        *,
        decision_mode_override: DecisionMode | None = None,
        max_risk_amount_usd_override: float | None | _UnsetSentinel = _UNSET,
        preserve_paper_trading: bool = True,
        preserve_live_if_graduated: bool = False,
        account_fr53_graduated: bool = False,
        certification_verified: bool = False,
        target_path: str | Path | None = None,
        publish_reload: bool = True,
    ) -> Path:
        """
        Persist selected strategy profile strictly to the active settings.yaml via AtomicConfigWriter.
        Strictly preserves paper_trading.enabled unless preserve_paper_trading=False is requested.
        """
        from monika.core.config._custom_profile_bridge import (
            apply_mode_aware_paper_preservation,
            record_previous_profile_if_changed,
        )
        from monika.core.config.atomic_writer import AtomicConfigWriter
        from monika.core.config.schemas import TradingAgentConfig
        from monika.core.config.settings import resolve_config_path

        spec = cls.get_profile(profile_name)

        resolved_path = Path(target_path) if target_path is not None else Path(resolve_config_path())
        existing: dict[str, Any] = {}
        if resolved_path.exists():
            with open(resolved_path, encoding="utf-8") as f:
                loaded = yaml.safe_load(f)
                if isinstance(loaded, dict):
                    existing = loaded

        patch = cls.build_settings_patch(
            profile_name,
            decision_mode_override=decision_mode_override,
            max_risk_amount_usd_override=max_risk_amount_usd_override,
        )
        existing_edge = (
            existing.get("trading", {}).get("edge_strategy") if isinstance(existing.get("trading"), dict) else None
        )
        existing_strats = existing_edge.get("strategies") if isinstance(existing_edge, dict) else None
        if isinstance(existing_strats, dict):
            patch_strats = patch["trading"]["edge_strategy"]["strategies"]
            for extra_sid in existing_strats:
                if extra_sid not in patch_strats:
                    patch_strats[extra_sid] = {"enabled": False}

        # Merge into copy to validate full schema before writing
        merged = copy.deepcopy(existing)
        merged_trading = merged.setdefault("trading", {})
        if not isinstance(merged_trading, dict):
            merged_trading = {}
            merged["trading"] = merged_trading

        for k, v in patch["trading"].items():
            if k == "risk" and isinstance(merged_trading.get("risk"), dict):
                merged_trading["risk"] = {**merged_trading["risk"], **v}
            elif k == "edge_strategy" and isinstance(merged_trading.get("edge_strategy"), dict):
                merged_edge = {**merged_trading["edge_strategy"]}
                merged_edge["strategies"] = {**merged_edge.get("strategies", {}), **v["strategies"]}
                merged_edge["custom_strategy_ids"] = list(v.get("custom_strategy_ids", []))
                merged_edge["custom_profile_certification_hmac"] = v.get("custom_profile_certification_hmac")
                merged_trading["edge_strategy"] = merged_edge
            else:
                merged_trading[k] = v

        record_previous_profile_if_changed(existing, patch["trading"], merged_trading, spec.profile_id)

        raw_restricted = (
            existing.get("trading", {}).get("restricted_assets") if isinstance(existing.get("trading"), dict) else None
        )
        if isinstance(raw_restricted, list):
            clean_restricted = list(dict.fromkeys(str(s).strip().upper() for s in raw_restricted if str(s).strip()))
            merged_trading["restricted_assets"] = clean_restricted
            patch["trading"]["restricted_assets"] = list(clean_restricted)
            restricted_set = set(clean_restricted)
            if restricted_set:
                for u_key in ("asset_universe", "symbols"):
                    cur_u = merged_trading.get(u_key)
                    if isinstance(cur_u, list):
                        filtered_u = [s for s in cur_u if str(s).strip().upper() not in restricted_set]
                        merged_trading[u_key] = filtered_u
                        if isinstance(patch["trading"].get(u_key), list):
                            patch["trading"][u_key] = list(filtered_u)

        # Fail-closed paper_trading preservation invariant (AGENTS.md §1)
        apply_mode_aware_paper_preservation(
            existing,
            patch,
            merged,
            merged_trading,
            is_custom=spec.is_custom,
            preserve_paper_trading=preserve_paper_trading,
            preserve_live_if_graduated=preserve_live_if_graduated,
            account_fr53_graduated=account_fr53_graduated,
            certification_verified=certification_verified,
        )

        from monika.core.config.migrations import migrate_config

        migrated_merged, _ = migrate_config(merged)
        TradingAgentConfig.model_validate(migrated_merged)
        written = AtomicConfigWriter.update_in_place(resolved_path, patch)

        if publish_reload:
            try:
                from monika.core.config.config_manager import ConfigManager

                cm = ConfigManager.get_instance()
                if str(written) not in [str(Path(p).resolve()) for p in cm.config_paths if p]:
                    cm.config_paths.append(str(written))
                cm.check_for_updates()
            except Exception as err:
                logger.debug(f"ConfigManager reload after profile apply non-fatal: {err}")

        return written

    @classmethod
    def rollback_previous_profile(
        cls,
        *,
        target_path: str | Path | None = None,
        publish_reload: bool = True,
    ) -> tuple[str, Path]:
        """Roll back to trading.previous_strategy_profile recorded before the last profile switch."""
        from monika.core.config._custom_profile_bridge import read_previous_profile_for_rollback
        from monika.core.config.settings import resolve_config_path

        resolved_path = Path(target_path) if target_path is not None else Path(resolve_config_path())
        prev_pid = read_previous_profile_for_rollback(resolved_path)
        written = cls.apply_profile(prev_pid, target_path=resolved_path, publish_reload=publish_reload)
        return prev_pid, written


def get_profile_graduation_strategy_ids(settings: dict[str, Any] | None) -> tuple[str, ...]:
    """Return active strategy IDs scoped for Paper Graduation under the current profile."""
    trading = settings.get("trading", {}) if isinstance(settings, dict) else {}
    if not isinstance(trading, dict):
        return ()
    active_prof = str(trading.get("strategy_profile") or "").strip().lower()
    ai_engine = str(trading.get("ai_engine") or "classic_confluence").strip().lower()
    decision_mode = str(trading.get("decision_mode") or "ai_only").strip().lower()
    ids: list[str] = []
    spec = STRATEGY_PROFILES.get(active_prof)
    if spec is not None and decision_mode != "ai_only":
        for sid, scfg in spec.strategies.items():
            if isinstance(scfg, dict) and scfg.get("enabled", False):
                ids.append(sid)
    elif spec is None:
        from monika.core.config._custom_profile_bridge import get_custom_graduation_strategy_ids

        ids.extend(get_custom_graduation_strategy_ids(active_prof, decision_mode))
    if ai_engine == "macro_regime_council":
        ids.append("macro_regime_council")
    return tuple(dict.fromkeys(ids))


def _trading_mode_flags(settings: Mapping[str, Any] | None) -> tuple[str, str]:
    if not isinstance(settings, Mapping):
        return "classic_confluence", "ai_only"
    trading = settings.get("trading", {})
    if not isinstance(trading, Mapping):
        return "classic_confluence", "ai_only"
    ai_engine = str(trading.get("ai_engine") or "classic_confluence").strip().lower()
    decision_mode = str(trading.get("decision_mode") or "ai_only").strip().lower()
    return ai_engine, decision_mode


def is_macro_regime_council_mode(settings: Mapping[str, Any] | None) -> bool:
    """Return True when `ai_engine` is configured as `macro_regime_council`."""
    ai_engine, _ = _trading_mode_flags(settings)
    return ai_engine == "macro_regime_council"


def is_classic_stage2_disabled(settings: Mapping[str, Any] | None) -> bool:
    """Return True when classic PerAssetStage LLM reanalysis is replaced or disabled."""
    ai_engine, decision_mode = _trading_mode_flags(settings)
    return ai_engine == "macro_regime_council" or decision_mode == "quant_profile"


__all__ = [
    "AIEngineMode",
    "DecisionMode",
    "StrategyProfileSpec",
    "DETERMINISTIC_QUANT_PROFILE_STRATEGIES",
    "KNOWN_BUILTIN_STRATEGY_IDS",
    "MACRO_COUNCIL_35_UNIVERSE",
    "STRATEGY_PROFILES",
    "StrategyProfileService",
    "QUANT_ASSET_UNIVERSE",
    "CLASSIC_ASSET_UNIVERSE",
    "US_EQUITIES_303_UNIVERSE_FILE",
    "get_profile_graduation_strategy_ids",
    "is_classic_stage2_disabled",
    "is_macro_regime_council_mode",
]
