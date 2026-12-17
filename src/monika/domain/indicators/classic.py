# ==============================================================================
# File: domain/indicators/classic.py
# ==============================================================================

"""
Pure Mathematical and Statistical Indicator Functions (Domain SSOT Facade).
Includes moving averages, oscillators, volatility, Ichimoku, pivots, and divergence
detectors backed by Polars vectorization and native Rust C-ABI acceleration.
"""

from __future__ import annotations

from monika.domain.indicators._classic_core import (
    compute_adx as compute_adx,
    compute_atr as compute_atr,
    compute_bollinger_bands as compute_bollinger_bands,
    compute_ichimoku as compute_ichimoku,
    compute_lag1_autocorrelation as compute_lag1_autocorrelation,
    compute_macd as compute_macd,
    compute_moving_averages as compute_moving_averages,
    compute_pivot_points as compute_pivot_points,
    compute_rsi as compute_rsi,
    compute_stochastic as compute_stochastic,
    compute_yang_zhang_volatility as compute_yang_zhang_volatility,
    logger as logger,
)
from monika.domain.indicators._classic_extended import (
    compute_cvd_series as compute_cvd_series,
    compute_donchian_channels as compute_donchian_channels,
    compute_ichimoku_series as compute_ichimoku_series,
    compute_keltner_channels as compute_keltner_channels,
    compute_obv as compute_obv,
    compute_supertrend as compute_supertrend,
    compute_vwap as compute_vwap,
    compute_wma as compute_wma,
    detect_macd_divergence as detect_macd_divergence,
    detect_rsi_divergence as detect_rsi_divergence,
)

__all__ = [
    "compute_adx",
    "compute_atr",
    "compute_bollinger_bands",
    "compute_cvd_series",
    "compute_donchian_channels",
    "compute_ichimoku",
    "compute_ichimoku_series",
    "compute_keltner_channels",
    "compute_lag1_autocorrelation",
    "compute_macd",
    "compute_moving_averages",
    "compute_obv",
    "compute_pivot_points",
    "compute_rsi",
    "compute_stochastic",
    "compute_supertrend",
    "compute_vwap",
    "compute_wma",
    "compute_yang_zhang_volatility",
    "detect_macd_divergence",
    "detect_rsi_divergence",
]
