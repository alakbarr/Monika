# ==============================================================================
# File: application/backtest/indicator_catalog.py
# ==============================================================================

"""Indicator specification catalog and canonical series key resolution (Fase 5)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class IndicatorSpec:
    id: str
    label: str
    category: str
    params: dict[str, dict[str, Any]]
    default_key: str
    description: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "category": self.category,
            "params": self.params,
            "default_key": self.default_key,
            "description": self.description,
        }


INDICATOR_CATALOG: tuple[IndicatorSpec, ...] = (
    IndicatorSpec("close", "Close Price", "Price & Volume", {}, "close", "Bar close price"),
    IndicatorSpec("open", "Open Price", "Price & Volume", {}, "open", "Bar open price"),
    IndicatorSpec("high", "High Price", "Price & Volume", {}, "high", "Bar high price"),
    IndicatorSpec("low", "Low Price", "Price & Volume", {}, "low", "Bar low price"),
    IndicatorSpec("volume", "Volume", "Price & Volume", {}, "volume", "Bar tick/exchange volume"),
    IndicatorSpec(
        "sma",
        "Simple Moving Average (SMA)",
        "Trend",
        {"period": {"type": "int", "default": 20, "min": 2, "max": 300}},
        "sma_20",
        "Causal Simple Moving Average (Rust C-ABI accelerated)",
    ),
    IndicatorSpec(
        "ema",
        "Exponential Moving Average (EMA)",
        "Trend",
        {"period": {"type": "int", "default": 21, "min": 2, "max": 300}},
        "ema_21",
        "Causal SMA-seeded EMA (Rust C-ABI accelerated)",
    ),
    IndicatorSpec(
        "supertrend_dir",
        "SuperTrend Direction (+1 Bull / -1 Bear)",
        "Trend",
        {
            "period": {"type": "int", "default": 10, "min": 2, "max": 100},
            "multiplier": {"type": "float", "default": 3.0, "min": 0.5, "max": 10.0},
        },
        "supertrend_dir_10_3.0",
        "SuperTrend discrete regime signal (1=bullish, -1=bearish)",
    ),
    IndicatorSpec(
        "supertrend",
        "SuperTrend Level",
        "Trend",
        {
            "period": {"type": "int", "default": 10, "min": 2, "max": 100},
            "multiplier": {"type": "float", "default": 3.0, "min": 0.5, "max": 10.0},
        },
        "supertrend_10_3.0",
        "SuperTrend dynamic trailing band price level",
    ),
    IndicatorSpec(
        "ichimoku_tenkan",
        "Ichimoku Tenkan-sen",
        "Trend",
        {"tenkan": {"type": "int", "default": 9, "min": 2, "max": 100}},
        "ichimoku_tenkan",
        "Conversion line (9-period midpoint)",
    ),
    IndicatorSpec(
        "ichimoku_kijun",
        "Ichimoku Kijun-sen",
        "Trend",
        {"kijun": {"type": "int", "default": 26, "min": 5, "max": 150}},
        "ichimoku_kijun",
        "Base line (26-period midpoint)",
    ),
    IndicatorSpec(
        "rsi",
        "Relative Strength Index (RSI)",
        "Momentum",
        {"period": {"type": "int", "default": 14, "min": 2, "max": 100}},
        "rsi_14",
        "Wilder RSI oscillator (0-100)",
    ),
    IndicatorSpec(
        "macd",
        "MACD Line",
        "Momentum",
        {
            "fast": {"type": "int", "default": 12, "min": 2, "max": 100},
            "slow": {"type": "int", "default": 26, "min": 4, "max": 200},
            "signal": {"type": "int", "default": 9, "min": 2, "max": 50},
        },
        "macd_12_26_9",
        "MACD fast minus slow EMA line",
    ),
    IndicatorSpec(
        "macd_signal",
        "MACD Signal Line",
        "Momentum",
        {
            "fast": {"type": "int", "default": 12, "min": 2, "max": 100},
            "slow": {"type": "int", "default": 26, "min": 4, "max": 200},
            "signal": {"type": "int", "default": 9, "min": 2, "max": 50},
        },
        "macd_signal_12_26_9",
        "MACD EMA signal line",
    ),
    IndicatorSpec(
        "macd_hist",
        "MACD Histogram",
        "Momentum",
        {
            "fast": {"type": "int", "default": 12, "min": 2, "max": 100},
            "slow": {"type": "int", "default": 26, "min": 4, "max": 200},
            "signal": {"type": "int", "default": 9, "min": 2, "max": 50},
        },
        "macd_hist_12_26_9",
        "MACD line minus signal line histogram",
    ),
    IndicatorSpec(
        "stoch_k",
        "Stochastic %K",
        "Momentum",
        {
            "k_period": {"type": "int", "default": 14, "min": 2, "max": 100},
            "d_period": {"type": "int", "default": 3, "min": 2, "max": 30},
        },
        "stoch_k_14_3",
        "Stochastic %K oscillator (0-100)",
    ),
    IndicatorSpec(
        "stoch_d",
        "Stochastic %D",
        "Momentum",
        {
            "k_period": {"type": "int", "default": 14, "min": 2, "max": 100},
            "d_period": {"type": "int", "default": 3, "min": 2, "max": 30},
        },
        "stoch_d_14_3",
        "Stochastic %D smoothed signal (0-100)",
    ),
    IndicatorSpec(
        "adx",
        "Average Directional Index (ADX)",
        "Momentum",
        {"period": {"type": "int", "default": 14, "min": 2, "max": 100}},
        "adx_14",
        "Trend strength index (0-100)",
    ),
    IndicatorSpec(
        "plus_di",
        "+DI (Positive Directional)",
        "Momentum",
        {"period": {"type": "int", "default": 14, "min": 2, "max": 100}},
        "plus_di_14",
        "Bullish directional movement indicator",
    ),
    IndicatorSpec(
        "minus_di",
        "-DI (Negative Directional)",
        "Momentum",
        {"period": {"type": "int", "default": 14, "min": 2, "max": 100}},
        "minus_di_14",
        "Bearish directional movement indicator",
    ),
    IndicatorSpec(
        "atr",
        "Average True Range (ATR)",
        "Volatility & Bands",
        {"period": {"type": "int", "default": 14, "min": 2, "max": 100}},
        "atr_14",
        "Wilder ATR volatility in price units",
    ),
    IndicatorSpec(
        "bb_upper",
        "Bollinger Upper Band",
        "Volatility & Bands",
        {
            "period": {"type": "int", "default": 20, "min": 5, "max": 200},
            "std_dev": {"type": "float", "default": 2.0, "min": 0.5, "max": 5.0},
        },
        "bb_upper_20_2.0",
        "Upper Bollinger volatility band",
    ),
    IndicatorSpec(
        "bb_middle",
        "Bollinger Middle Band",
        "Volatility & Bands",
        {
            "period": {"type": "int", "default": 20, "min": 5, "max": 200},
            "std_dev": {"type": "float", "default": 2.0, "min": 0.5, "max": 5.0},
        },
        "bb_middle_20_2.0",
        "Middle Bollinger moving average",
    ),
    IndicatorSpec(
        "bb_lower",
        "Bollinger Lower Band",
        "Volatility & Bands",
        {
            "period": {"type": "int", "default": 20, "min": 5, "max": 200},
            "std_dev": {"type": "float", "default": 2.0, "min": 0.5, "max": 5.0},
        },
        "bb_lower_20_2.0",
        "Lower Bollinger volatility band",
    ),
    IndicatorSpec(
        "bb_pct_b",
        "Bollinger %B",
        "Volatility & Bands",
        {
            "period": {"type": "int", "default": 20, "min": 5, "max": 200},
            "std_dev": {"type": "float", "default": 2.0, "min": 0.5, "max": 5.0},
        },
        "bb_pct_b_20_2.0",
        "Normalized price position within Bollinger Bands (0..1)",
    ),
    IndicatorSpec(
        "donchian_upper",
        "Donchian Channel High",
        "Volatility & Bands",
        {"window": {"type": "int", "default": 20, "min": 2, "max": 250}},
        "donchian_upper_20",
        "Rolling breakout upper channel",
    ),
    IndicatorSpec(
        "donchian_lower",
        "Donchian Channel Low",
        "Volatility & Bands",
        {"window": {"type": "int", "default": 20, "min": 2, "max": 250}},
        "donchian_lower_20",
        "Rolling breakout lower channel",
    ),
    IndicatorSpec(
        "keltner_upper",
        "Keltner Upper Channel",
        "Volatility & Bands",
        {
            "window": {"type": "int", "default": 20, "min": 5, "max": 200},
            "multiplier": {"type": "float", "default": 2.0, "min": 0.5, "max": 6.0},
        },
        "keltner_upper_20_2.0",
        "EMA + ATR upper envelope",
    ),
    IndicatorSpec(
        "keltner_lower",
        "Keltner Lower Channel",
        "Volatility & Bands",
        {
            "window": {"type": "int", "default": 20, "min": 5, "max": 200},
            "multiplier": {"type": "float", "default": 2.0, "min": 0.5, "max": 6.0},
        },
        "keltner_lower_20_2.0",
        "EMA - ATR lower envelope",
    ),
    IndicatorSpec("vwap", "Session VWAP", "Volume Flow", {}, "vwap", "Volume-Weighted Average Price"),
    IndicatorSpec("obv", "On-Balance Volume (OBV)", "Volume Flow", {}, "obv", "Cumulative volume flow"),
    IndicatorSpec(
        "smc_bullish_fvg",
        "SMC Bullish FVG Active (0/1)",
        "Smart Money Concepts (SMC)",
        {},
        "smc_bullish_fvg",
        "Active unmitigated causal bullish FVG",
    ),
    IndicatorSpec(
        "smc_bearish_fvg",
        "SMC Bearish FVG Active (0/1)",
        "Smart Money Concepts (SMC)",
        {},
        "smc_bearish_fvg",
        "Active unmitigated causal bearish FVG",
    ),
    IndicatorSpec(
        "smc_bullish_ob",
        "SMC Bullish Order Block Active (0/1)",
        "Smart Money Concepts (SMC)",
        {},
        "smc_bullish_ob",
        "Active confirmed bullish Order Block",
    ),
    IndicatorSpec(
        "smc_bearish_ob",
        "SMC Bearish Order Block Active (0/1)",
        "Smart Money Concepts (SMC)",
        {},
        "smc_bearish_ob",
        "Active confirmed bearish Order Block",
    ),
    IndicatorSpec(
        "smc_bullish_bos",
        "SMC Bullish BOS Recent (0/1)",
        "Smart Money Concepts (SMC)",
        {},
        "smc_bullish_bos",
        "Confirmed bullish Break of Structure within last 5 bars",
    ),
    IndicatorSpec(
        "smc_bearish_bos",
        "SMC Bearish BOS Recent (0/1)",
        "Smart Money Concepts (SMC)",
        {},
        "smc_bearish_bos",
        "Confirmed bearish Break of Structure within last 5 bars",
    ),
    IndicatorSpec(
        "smc_bullish_choch",
        "SMC Bullish CHoCH Recent (0/1)",
        "Smart Money Concepts (SMC)",
        {},
        "smc_bullish_choch",
        "Confirmed bullish Change of Character within last 5 bars",
    ),
    IndicatorSpec(
        "smc_bearish_choch",
        "SMC Bearish CHoCH Recent (0/1)",
        "Smart Money Concepts (SMC)",
        {},
        "smc_bearish_choch",
        "Confirmed bearish Change of Character within last 5 bars",
    ),
    IndicatorSpec(
        "htf_ema_50",
        "Higher-Timeframe EMA (50)",
        "Higher-Timeframe Context",
        {},
        "htf_ema_50",
        "Strictly causal higher-timeframe 50-period EMA",
    ),
    IndicatorSpec(
        "htf_ema_200",
        "Higher-Timeframe EMA (200)",
        "Higher-Timeframe Context",
        {},
        "htf_ema_200",
        "Strictly causal higher-timeframe 200-period EMA",
    ),
    IndicatorSpec(
        "htf_adx_14",
        "Higher-Timeframe ADX (14)",
        "Higher-Timeframe Context",
        {},
        "htf_adx_14",
        "Strictly causal higher-timeframe 14-period ADX",
    ),
    IndicatorSpec(
        "htf_atr_14",
        "Higher-Timeframe ATR (14)",
        "Higher-Timeframe Context",
        {},
        "htf_atr_14",
        "Strictly causal higher-timeframe 14-period ATR",
    ),
)

CATALOG_BY_ID: dict[str, IndicatorSpec] = {spec.id: spec for spec in INDICATOR_CATALOG}


def list_indicator_catalog() -> list[dict[str, Any]]:
    """Return all supported indicators and SMC primitives for Visual Strategy Builder."""
    return [spec.to_dict() for spec in INDICATOR_CATALOG]


def resolve_indicator_series_key(indicator_id: str, params: Mapping[str, Any] | None = None) -> str:
    """Resolve canonical series dictionary key for an indicator + parameter dict."""
    ind = str(indicator_id or "").strip().lower()
    p = params or {}
    if ind in ("close", "open", "high", "low", "volume", "vwap", "obv"):
        return ind
    if ind in (
        "smc_bullish_fvg",
        "smc_bearish_fvg",
        "smc_bullish_ob",
        "smc_bearish_ob",
        "smc_bullish_bos",
        "smc_bearish_bos",
        "smc_bullish_choch",
        "smc_bearish_choch",
    ):
        return ind
    if ind in ("sma", "ema", "rsi", "atr", "adx", "plus_di", "minus_di"):
        period = int(
            p.get("period", 14 if ind in ("rsi", "atr", "adx", "plus_di", "minus_di") else (20 if ind == "sma" else 21))
        )
        return f"{ind}_{period}"
    if ind in ("supertrend", "supertrend_dir"):
        period = int(p.get("period", 10))
        mult = round(float(p.get("multiplier", 3.0)), 1)
        return f"{ind}_{period}_{mult}"
    if ind in ("macd", "macd_signal", "macd_hist"):
        fast = int(p.get("fast", 12))
        slow = int(p.get("slow", 26))
        sig = int(p.get("signal", 9))
        return f"{ind}_{fast}_{slow}_{sig}"
    if ind in ("stoch_k", "stoch_d"):
        kp = int(p.get("k_period", 14))
        dp = int(p.get("d_period", 3))
        return f"{ind}_{kp}_{dp}"
    if ind in ("bb_upper", "bb_middle", "bb_lower", "bb_pct_b"):
        period = int(p.get("period", 20))
        sd = round(float(p.get("std_dev", 2.0)), 1)
        return f"{ind}_{period}_{sd}"
    if ind in ("donchian_upper", "donchian_lower"):
        win = int(p.get("window", 20))
        return f"{ind}_{win}"
    if ind in ("keltner_upper", "keltner_lower"):
        win = int(p.get("window", 20))
        mult = round(float(p.get("multiplier", 2.0)), 1)
        return f"{ind}_{win}_{mult}"
    if ind in ("ichimoku_tenkan", "ichimoku_kijun", "htf_ema_50", "htf_ema_200", "htf_adx_14", "htf_atr_14"):
        return ind
    raise ValueError(f"Unsupported indicator '{indicator_id}'")


__all__ = [
    "CATALOG_BY_ID",
    "INDICATOR_CATALOG",
    "IndicatorSpec",
    "list_indicator_catalog",
    "resolve_indicator_series_key",
]
