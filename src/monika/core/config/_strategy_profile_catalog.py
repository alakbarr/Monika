"""Pure catalog specs, universes, and build_settings_patch helpers for strategy profiles."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Literal

from monika.core.config.risk_defaults import (
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
    DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
    DEFAULT_MIN_RR_RATIO,
)

DecisionMode = Literal["ai_only", "hybrid", "quant_profile"]
AIEngineMode = Literal["classic_confluence", "macro_regime_council"]
DEFAULT_AI_ENGINE: AIEngineMode = "macro_regime_council"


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
    ai_engine: AIEngineMode = DEFAULT_AI_ENGINE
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

PENTA_MULTI_ASSET_UNIVERSE: list[str] = [
    "US100",
    "US500",
    "US30",
    "XAUUSD",
    "XAGUSD",
    "XAUEUR",
    "XAUGBP",
    "XAGEUR",
    "BTCUSD",
    "ETHUSD",
    "SOLUSD",
]
HYPER_FORTRESS_9_UNIVERSE: list[str] = [
    *PENTA_MULTI_ASSET_UNIVERSE,
    "USDJPY",
    "EURJPY",
    "GBPJPY",
    "AUDJPY",
    "CADJPY",
    "CHFJPY",
    "NZDJPY",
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
    "quant_max_concurrent",
    "quant_daily_new_entry_heat_pct",
    "ai_daily_new_entry_heat_pct",
    "quant_max_daily_trades",
    "ai_max_daily_trades",
    "max_single_trade_risk_pct",
    "max_spread_to_tp_ratio",
    "group_position_limits",
    "index_overlap_policy",
    "sleeve_vol_parity_multipliers",
    "group_slot_decay_weights",
    "metals_trend_max_concurrent",
    "crypto_max_concurrent",
    "cppi_governor",
    "selective_vix_shield",
    "max_usd_exposure",
    "max_jpy_exposure",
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
    "crypto_asymmetric_trend",
    "crypto_donchian_h4",
    "cta_d1_trend",
    "donchian_breakout",
    "equity_gap_fade_bear_short",
    "equity_intraday_gap_fade",
    "fx_yield_carry_jpy",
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
        "crypto_asymmetric_trend",
        "equity_intraday_gap_fade",
        "equity_gap_fade_bear_short",
        "fx_yield_carry_jpy",
    }
)


STRATEGY_PROFILES: dict[str, StrategyProfileSpec] = {
    "penta_multi_asset": StrategyProfileSpec(
        profile_id="penta_multi_asset",
        label="Monika Multi-Asset Core — Adaptive 5-Strategy Portfolio",
        short_name="Multi-Asset Core",
        description=(
            "Adaptive 5-Strategy Multi-Asset Portfolio with CPPI Drawdown Governor (1.40x/0.30x/14% floor, "
            "Friday <=1.0x cap): S1 Connors RSI(2) D1 + S5 Intraday Gap Fade (303 US Stocks, S1>S5 priority, "
            "09:30-15:55 ET 0 swap), S2 Index IBS (US100/US500/US30), S3 Metals Donchian H4 (5 metals, "
            "D1 52w>=0.96 + Soft DXY), and S6 Regime-Gated London Gold Breakout (XAUUSD exclusive, D1 ATR/close>=1.35%, "
            "14h + Friday 20:30 UTC cutoff), backed by Tri-AI Calibration and Zero-Exception 1.50 R:R RiskGate."
        ),
        decision_mode="quant_profile",
        expected_trades_per_year="~385 (~7.4/wk OOS)",
        expected_win_rate_pct="~61.5%",
        expected_cagr_pct="Adaptive CPPI (verify via 30-60d paper gate)",
        expected_max_dd_pct="<=14.0% MTM (4% daily / 10% weekly guard)",
        risk={
            "risk_percent_per_trade": 1.0,
            "dynamic_risk_scaling": False,
            "dynamic_risk_max_pct": 1.0,
            "max_risk_amount_usd": None,
            "max_daily_drawdown_percent": DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
            "daily_drawdown_limit": DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
            "max_weekly_drawdown_percent": 10.0,
            "max_portfolio_heat_pct": 20.0,
            "max_daily_new_entry_heat_pct": 6.5,
            "min_margin_level_pct": 200.0,
            "min_rr_ratio": DEFAULT_MIN_RR_RATIO,
            "vix_risk_adjustment": False,
            "max_concurrent_positions": 20,
            "us_equity_max_concurrent": 14,
            "index_ibs_max_concurrent": 3,
            "metals_max_concurrent": 3,
            "metals_trend_max_concurrent": 3,
            "crypto_max_concurrent": 2,
            "metals_risk_multiplier": 1.15,
            "ai_risk_multiplier": 1.0,
            "max_daily_trades": 35,
            "max_daily_sl_hits": 10,
            "correlation_limit": 20,
            "index_overlap_policy": "quant_priority_exclusive",
            "cppi_governor": {
                "enabled": True,
                "dd_floor_pct": 14.0,
                "min_multiplier": 0.30,
                "max_boost_multiplier": 1.40,
                "friday_cap_all_day": True,
                "friday_max_multiplier": 1.00,
                "stale_mtm_fallback_multiplier": 0.50,
            },
            "group_position_limits": {
                "US_EQUITIES": 14,
                "INDICES": 3,
                "METALS": 3,
                "CRYPTO": 2,
            },
            "sleeve_vol_parity_multipliers": {
                "connors_rsi2_equity": 2.50,
                "index_ibs_pullback": 2.00,
                "metals_donchian_trend": 1.15,
                "london_gold_breakout": 1.15,
                "crypto_donchian_h4": 1.00,
                "equity_intraday_gap_fade": 0.90,
            },
            "group_slot_decay_weights": {
                "US_EQUITIES": [1.0, 0.88, 0.78, 0.68, 0.60, 0.54, 0.48, 0.44, 0.40, 0.36, 0.34, 0.32, 0.30, 0.28],
                "INDICES": [1.0, 0.88, 0.78],
                "METALS": [1.0, 0.65, 0.45],
                "CRYPTO": [1.0, 0.88],
            },
            "slot_decay_weights": [1.0, 0.88, 0.78, 0.68, 0.60, 0.54, 0.48, 0.44, 0.40, 0.36, 0.34, 0.32, 0.30, 0.28],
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
                "min_open_gap_atr": -1.8,
                "max_open_gap_atr": -0.20,
                "spx_max_open_gap_atr": 0.15,
                "spx_rsi2_max": 35.0,
                "vix_max": 33.0,
                "profit_lock_atr_mult": 2.0,
                "ranking_mode": "atr_pct",
            },
            "index_ibs_pullback": {
                "enabled": True,
                "applicable_symbols": ["US100", "US500", "US30"],
                "ibs_max": 0.20,
                "rsi2_max": 20.0,
                "max_open_gap_atr": 0.50,
                "vix_max": 33.0,
                "sl_atr_mult": 3.0,
                "tp_rr_mult": 1.5,
                "max_hold_trading_days": 7,
            },
            "metals_donchian_trend": {
                "enabled": True,
                "applicable_symbols": ["XAUUSD", "XAGUSD", "XAUEUR", "XAUGBP", "XAGEUR"],
                "donchian_period": 20,
                "prox_52w_min": 0.96,
                "dxy_sma50_ratio_max": 1.015,
                "skip_utc_hours": [20, 21, 22, 23],
                "trail_trigger_r": 1.2,
                "max_hold_hours": 192.0,
            },
            "crypto_donchian_h4": {
                "enabled": False,
                "applicable_symbols": ["BTCUSD", "ETHUSD", "SOLUSD"],
                "donchian_period": 20,
                "atr_sl_mult": 1.5,
                "atr_tp_mult": 7.5,
                "vix_max": 28.0,
                "trail_trigger_r": 1.2,
                "max_hold_hours": 192.0,
            },
            "equity_intraday_gap_fade": {
                "enabled": True,
                "min_price_usd": 10.0,
                "min_atr_pct": 0.025,
                "min_open_gap_atr": -2.20,
                "max_open_gap_atr": -0.80,
                "spx_max_open_gap_atr": 0.15,
                "vix_max": 33.0,
                "min_rvol": 1.0,
                "atr_sl_mult": 1.5,
                "atr_tp_mult": 2.25,
                "nyse_entry_window_minutes": 10,
            },
            "asia_brk_metals": {"enabled": False},
            "cta_d1_trend": {"enabled": False},
            "london_gold_breakout": {
                "enabled": True,
                "min_d1_atr_pct": 0.0135,
                "max_hold_hours": 14.0,
            },
        },
        asset_universe=list(PENTA_MULTI_ASSET_UNIVERSE),
        quant_universe_file=US_EQUITIES_303_UNIVERSE_FILE,
        aliases=("default", "penta", "multi_asset", "core", "recommended", "adaptive_core"),
        auto_execute_min_confluence=DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
        ai_engine="macro_regime_council",
    ),
    "hyper_fortress_9": StrategyProfileSpec(
        profile_id="hyper_fortress_9",
        label="Monika Hyper-Fortress 9 — Mode 1 Safe (9-Sleeve Orthogonal Portfolio)",
        short_name="Hyper-Fortress 9",
        description=(
            "9-sleeve orthogonal portfolio inheriting Multi-Asset Core base risk with Mode 1 Safe CPPI "
            "(20% floor / 1.45x peak / 0.15x trough, 24/7 crypto Friday-cap exempt), selective VIX/VIX3M "
            "term-structure shield on US equity/index mean-reversion sleeves, portfolio-wide net-USD (3) "
            "and net-JPY (2) caps, plus E8 bear gap-fade short (mandatory Track 1 squeeze veto), "
            "E5 JPY yield-carry D1 trend, and E3 crypto asymmetric D1 trend."
        ),
        decision_mode="quant_profile",
        expected_trades_per_year="~620 (~12/wk causal OOS)",
        expected_win_rate_pct="~58.0%",
        expected_cagr_pct="Mode 1 Safe (verify via 60d paper gate)",
        expected_max_dd_pct="<=20.0% MTM (4% daily / 10% weekly guard)",
        risk={
            "risk_percent_per_trade": 1.0,
            "dynamic_risk_scaling": False,
            "dynamic_risk_max_pct": 1.0,
            "max_risk_amount_usd": None,
            "max_daily_drawdown_percent": 4.0,
            "daily_drawdown_limit": 4.0,
            "max_weekly_drawdown_percent": 10.0,
            "max_portfolio_heat_pct": 22.0,
            "max_daily_new_entry_heat_pct": 8.5,
            "min_margin_level_pct": 200.0,
            "min_rr_ratio": DEFAULT_MIN_RR_RATIO,
            "vix_risk_adjustment": False,
            "max_concurrent_positions": 28,
            "quant_max_concurrent": 24,
            "ai_council_max_concurrent": 4,
            "quant_daily_new_entry_heat_pct": 6.5,
            "ai_daily_new_entry_heat_pct": 2.0,
            "quant_max_daily_trades": 30,
            "ai_max_daily_trades": 5,
            "max_single_trade_risk_pct": 1.85,
            "ai_council_risk_percent_per_trade": 0.90,
            "us_equity_max_concurrent": 16,
            "index_ibs_max_concurrent": 3,
            "metals_max_concurrent": 3,
            "metals_trend_max_concurrent": 3,
            "crypto_max_concurrent": 3,
            "max_usd_exposure": 3,
            "max_jpy_exposure": 2,
            "metals_risk_multiplier": 1.15,
            "ai_risk_multiplier": 1.0,
            "max_daily_trades": 35,
            "max_daily_sl_hits": 10,
            "correlation_limit": 20,
            "index_overlap_policy": "quant_priority_exclusive",
            "cppi_governor": {
                "enabled": True,
                "dd_floor_pct": 20.0,
                "min_multiplier": 0.15,
                "max_boost_multiplier": 1.45,
                "friday_cap_all_day": True,
                "friday_max_multiplier": 1.00,
                "stale_mtm_fallback_multiplier": 0.50,
            },
            "selective_vix_shield": {
                "enabled": True,
                "mild_ratio": 1.02,
                "mild_mult": 0.75,
                "severe_ratio": 1.12,
                "severe_mult": 0.45,
                "max_trading_days_stale": 4,
                "stale_fallback_mult": 0.75,
                "shielded_strategies": [
                    "connors_rsi2_equity",
                    "index_ibs_pullback",
                    "equity_intraday_gap_fade",
                ],
            },
            "group_position_limits": {
                "US_EQUITIES": 16,
                "INDICES": 3,
                "METALS": 3,
                "CRYPTO": 3,
                "FX_CROSSES": 4,
                "USD_MAJORS": 3,
            },
            "sleeve_vol_parity_multipliers": {
                "connors_rsi2_equity": 2.50,
                "index_ibs_pullback": 2.15,
                "metals_donchian_trend": 1.35,
                "london_gold_breakout": 1.35,
                "equity_intraday_gap_fade": 1.05,
                "equity_gap_fade_bear_short": 1.00,
                "fx_yield_carry_jpy": 1.25,
                "crypto_asymmetric_trend": 1.25,
            },
            "group_slot_decay_weights": {
                "US_EQUITIES": [
                    1.0,
                    0.88,
                    0.78,
                    0.68,
                    0.60,
                    0.54,
                    0.48,
                    0.44,
                    0.40,
                    0.36,
                    0.34,
                    0.32,
                    0.30,
                    0.28,
                    0.26,
                    0.25,
                ],
                "INDICES": [1.0, 0.88, 0.78],
                "METALS": [1.0, 0.65, 0.45],
                "CRYPTO": [1.0, 0.88, 0.75],
                "FX_CROSSES": [1.0, 0.88, 0.78, 0.70],
                "USD_MAJORS": [1.0, 0.88, 0.78],
            },
            "slot_decay_weights": [
                1.0,
                0.88,
                0.78,
                0.68,
                0.60,
                0.54,
                0.48,
                0.44,
                0.40,
                0.36,
                0.34,
                0.32,
                0.30,
                0.28,
                0.26,
                0.25,
            ],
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
                "min_open_gap_atr": -1.8,
                "max_open_gap_atr": -0.20,
                "spx_max_open_gap_atr": 0.15,
                "spx_rsi2_max": 35.0,
                "vix_max": 33.0,
                "profit_lock_atr_mult": 2.0,
                "ranking_mode": "atr_pct",
            },
            "index_ibs_pullback": {
                "enabled": True,
                "applicable_symbols": ["US100", "US500", "US30"],
                "ibs_max": 0.20,
                "rsi2_max": 20.0,
                "max_open_gap_atr": 0.50,
                "vix_max": 33.0,
                "sl_atr_mult": 3.0,
                "tp_rr_mult": 1.5,
                "max_hold_trading_days": 7,
            },
            "metals_donchian_trend": {
                "enabled": True,
                "applicable_symbols": ["XAUUSD", "XAGUSD", "XAUEUR", "XAUGBP", "XAGEUR"],
                "donchian_period": 20,
                "prox_52w_min": 0.96,
                "dxy_sma50_ratio_max": 1.015,
                "skip_utc_hours": [20, 21, 22, 23],
                "trail_trigger_r": 1.2,
                "max_hold_hours": 192.0,
            },
            "crypto_donchian_h4": {
                "enabled": False,
                "applicable_symbols": ["BTCUSD", "ETHUSD", "SOLUSD"],
                "donchian_period": 20,
                "atr_sl_mult": 1.5,
                "atr_tp_mult": 7.5,
                "vix_max": 28.0,
                "trail_trigger_r": 1.2,
                "max_hold_hours": 192.0,
            },
            "equity_intraday_gap_fade": {
                "enabled": True,
                "min_price_usd": 10.0,
                "min_atr_pct": 0.025,
                "min_open_gap_atr": -1.35,
                "max_open_gap_atr": -0.65,
                "spx_max_open_gap_atr": 0.15,
                "vix_max": 33.0,
                "min_rvol": 1.0,
                "max_vol_shock": 1.60,
                "require_close_above_sma50": True,
                "atr_sl_mult": 1.6,
                "atr_tp_mult": 2.4,
                "nyse_entry_window_minutes": 10,
            },
            "asia_brk_metals": {"enabled": False},
            "cta_d1_trend": {"enabled": False},
            "london_gold_breakout": {
                "enabled": True,
                "min_d1_atr_pct": 0.0135,
                "max_hold_hours": 14.0,
            },
            "equity_gap_fade_bear_short": {
                "enabled": True,
                "min_price_usd": 10.0,
                "min_atr_pct": 0.025,
                "min_open_gap_atr": 0.80,
                "max_open_gap_atr": 1.75,
                "max_spread_bps": 18.0,
                "max_vol_shock": 1.50,
                "require_spx_below_sma200": True,
                "exit_style": "equity_intraday_eod",
                "atr_sl_mult": 1.6,
                "atr_tp_mult": 2.4,
                "max_hold_trading_days": 1,
                "nyse_entry_window_minutes": 8,
            },
            "fx_yield_carry_jpy": {
                "enabled": True,
                "applicable_symbols": ["USDJPY", "EURJPY", "GBPJPY", "AUDJPY", "CADJPY", "CHFJPY", "NZDJPY"],
                "atr_sl_mult": 2.0,
                "atr_tp_mult": 4.5,
                "trail_mult": 2.4,
                "trail_trigger_r": 1.6,
                "max_hold_trading_days": 30,
            },
            "crypto_asymmetric_trend": {
                "enabled": True,
                "applicable_symbols": ["BTCUSD", "ETHUSD"],
                "min_forecast": 0.25,
                "max_friction_sl_ratio": 0.12,
                "atr_sl_mult": 2.2,
                "atr_tp_mult": 5.5,
                "trail_mult": 2.5,
                "trail_trigger_r": 1.8,
                "max_hold_calendar_days": 45,
            },
        },
        asset_universe=list(HYPER_FORTRESS_9_UNIVERSE),
        quant_universe_file=US_EQUITIES_303_UNIVERSE_FILE,
        aliases=("hyper_fortress", "fortress9", "cagr100"),
        auto_execute_min_confluence=DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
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


class StrategyProfileCatalogBase:
    """Pure read-and-patch operations for built-in and custom strategy profiles."""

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


__all__ = [
    "AIEngineMode",
    "CLASSIC_ASSET_UNIVERSE",
    "DEFAULT_AI_ENGINE",
    "DEFAULT_QUANT_SLOT_DECAY_10",
    "DEFAULT_QUANT_SLOT_DECAY_12",
    "DETERMINISTIC_QUANT_PROFILE_STRATEGIES",
    "DecisionMode",
    "KNOWN_BUILTIN_STRATEGY_IDS",
    "MACRO_COUNCIL_35_UNIVERSE",
    "PENTA_MULTI_ASSET_UNIVERSE",
    "QUANT_ASSET_UNIVERSE",
    "STRATEGY_PROFILES",
    "StrategyProfileCatalogBase",
    "StrategyProfileSpec",
    "US_EQUITIES_303_UNIVERSE_FILE",
    "_ALIAS_TO_PROFILE_ID",
    "_COUNCIL_RESET_RISK_KEYS",
    "_UNSET",
    "_UnsetSentinel",
    "_build_alias_lookup",
]
