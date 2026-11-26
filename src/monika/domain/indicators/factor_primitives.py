# ==============================================================================
# File: indicators/factor_primitives.py
# Facade Re-Exporting Modular Factor Primitives
# ==============================================================================

"""
Factor Primitives Facade.

Delegates all safe arithmetic, strictly cross-sectional (no axis=0 look-ahead),
and causal rolling time-series primitives to ``monika.domain.indicators.primitives``.
"""

from __future__ import annotations

from monika.domain.indicators.primitives import (
    HAS_BOTTLENECK,
    CrossSectionRequiredError,
    Market,
    _as_float,
    _calc_resi_rsqr,
    bn,
    cross_sectional_zscore,
    decay_linear,
    delta,
    industry_neutralize,
    observed_over,
    rank,
    safe_div,
    scale,
    signed_power,
    ts_argmax,
    ts_argmin,
    ts_corr,
    ts_cov,
    ts_max,
    ts_mean,
    ts_min,
    ts_prod,
    ts_rank,
    ts_scale,
    ts_std,
    ts_sum,
    ts_zscore,
    vwap,
    zscore,
)

__all__ = [
    "CrossSectionRequiredError",
    "HAS_BOTTLENECK",
    "Market",
    "_as_float",
    "_calc_resi_rsqr",
    "bn",
    "cross_sectional_zscore",
    "decay_linear",
    "delta",
    "industry_neutralize",
    "observed_over",
    "rank",
    "safe_div",
    "scale",
    "signed_power",
    "ts_argmax",
    "ts_argmin",
    "ts_corr",
    "ts_cov",
    "ts_max",
    "ts_mean",
    "ts_min",
    "ts_prod",
    "ts_rank",
    "ts_scale",
    "ts_std",
    "ts_sum",
    "ts_zscore",
    "vwap",
    "zscore",
]
