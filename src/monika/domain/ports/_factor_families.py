"""Built-in strategy-to-factor-family registry constants shared by domain ports."""

from __future__ import annotations

BUILTIN_FACTOR_FAMILIES: dict[str, str] = {
    "connors_rsi2_equity": "mean_reversion_equity",
    "equity_intraday_gap_fade": "mean_reversion_equity",
    "equity_gap_fade_bear_short": "mean_reversion_equity_short",
    "index_ibs_pullback": "mean_reversion_index",
    "asia_brk_metals": "breakout_metals",
    "metals_donchian_trend": "trend_metals",
    "crypto_donchian_h4": "trend_crypto",
    "crypto_asymmetric_trend": "trend_crypto",
    "fx_yield_carry_jpy": "fx_carry_macro",
    "cta_d1_trend": "trend_cta",
    "london_gold_breakout": "trend_metals",
    "ai_confluence": "ai_discretionary",
    "macro_regime_council": "ai_macro_council",
}

__all__ = ["BUILTIN_FACTOR_FAMILIES"]
