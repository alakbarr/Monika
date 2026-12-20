# ==============================================================================
# File: infrastructure/ml/timesfm/quantiles.py
# ==============================================================================

"""TimesFM quantile analytics and explicit opt-in statistical GARCH synthesis."""

import math
from typing import Any, Dict, List, Mapping, Optional

import numpy as np
import pandas as pd

from monika.domain.risk.timesfm_math import QUANTILE_KEYS


def extract_quantile_series(raw_q: Mapping[str, Any]) -> Dict[str, List[float]]:
    """Extract strictly q10..q90 float lists, ignoring sibling metadata keys such as '_sota_meta'."""
    out: Dict[str, List[float]] = {}
    for key in QUANTILE_KEYS:
        vals = raw_q.get(key)
        if isinstance(vals, list):
            out[key] = [float(v) for v in vals]
    return out


def compute_metrics_from_quantiles(
    quantiles: Dict[str, Any],
    baseline_atr: float,
    current_price: float,
) -> Dict[str, Any]:
    """Compute expected range, quantile skew, volatility expansion ratio, and reachability envelope."""
    q_clean = extract_quantile_series(quantiles)
    q10_last = q_clean["q10"][-1]
    q50_last = q_clean["q50"][-1]
    q90_last = q_clean["q90"][-1]

    raw_spread = q90_last - q10_last
    min_spread = max(1e-4, baseline_atr * 0.2 if baseline_atr > 0 else current_price * 0.001)
    expected_range = max(min_spread, raw_spread)

    upside_diff = q90_last - q50_last
    downside_diff = q50_last - q10_last
    quantile_skew = round((upside_diff - downside_diff) / max(1e-6, expected_range), 4)

    horizon_len = len(q_clean["q50"])
    expected_horizon_range = (
        baseline_atr * math.sqrt(max(1, horizon_len)) * 2.05 if baseline_atr > 0 else (current_price * 0.01)
    )
    vol_expansion_raw = expected_range / max(1e-6, expected_horizon_range)
    vol_expansion = round(max(0.10, min(5.00, vol_expansion_raw)), 3)
    envelope = []
    for i in range(horizon_len):
        envelope.append(
            {
                "step": i + 1,
                "q10": round(q_clean["q10"][i], 5),
                "q30": round(q_clean["q30"][i], 5),
                "q50": round(q_clean["q50"][i], 5),
                "q70": round(q_clean["q70"][i], 5),
                "q90": round(q_clean["q90"][i], 5),
            }
        )

    return {
        "expected_range": round(expected_range, 5),
        "quantile_skew": quantile_skew,
        "volatility_expansion_ratio": vol_expansion,
        "reachability_envelope": envelope,
    }


def generate_statistical_quantiles(
    target_df: pd.DataFrame,
    covariates: Optional[Dict[str, pd.Series]],
    horizon_steps: int,
    symbol: Optional[str] = None,
) -> Dict[str, List[float]]:
    """
    Multivariate statistical quantile generator (Empirical GARCH/Jump-Diffusion).
    Used strictly when allow_statistical_fallback=True is opted into.
    """
    close_series = target_df["close"].astype(float)
    current_price: float = float(close_series.iloc[-1])
    close_vals: np.ndarray = np.asarray(close_series.to_numpy(dtype=float), dtype=float)
    if len(close_vals) < 2 or (close_vals <= 0).any():
        returns = np.array([0.0])
    else:
        returns = np.diff(np.log(close_vals))

    vol: float = (
        float(np.std(returns[-48:])) if len(returns) >= 48 else (float(np.std(returns)) if len(returns) > 5 else 0.005)
    )
    macro_bias_drift: float = 0.0
    if covariates is not None and len(covariates) > 0:
        for cov_name, s in covariates.items():
            cov_s = s.dropna().astype(float)
            if len(cov_s) >= 20:
                cov_vals: np.ndarray = cov_s.to_numpy(dtype=float)
                cov_ret = np.diff(np.log(cov_vals[-20:]))
                cov_trend: float = float(np.mean(cov_ret))
                if "DXY" in cov_name:
                    is_usd_base = False
                    is_usd_quote = False
                    if symbol:
                        try:
                            from monika.domain.market.instrument_identity import resolve_instrument_identity

                            ident = resolve_instrument_identity(symbol)
                            is_usd_base = ident.base_currency == "USD"
                            is_usd_quote = ident.quote_currency == "USD"
                        except Exception as exc:
                            import logging as _logging

                            _logging.getLogger(__name__).debug("Symbol quote currency resolution fallback: %s", exc)
                    if is_usd_base:
                        macro_bias_drift += cov_trend * 0.3
                    elif is_usd_quote:
                        macro_bias_drift -= cov_trend * 0.3
                    else:
                        macro_bias_drift -= cov_trend * 0.3
                else:
                    macro_bias_drift += cov_trend * 0.1

    z_scores: Dict[str, float] = {
        "q10": -1.282,
        "q20": -0.842,
        "q30": -0.524,
        "q40": -0.253,
        "q50": 0.0,
        "q60": 0.253,
        "q70": 0.524,
        "q80": 0.842,
        "q90": 1.282,
    }

    quantiles: Dict[str, List[float]] = {k: [] for k in z_scores}
    recent_returns = returns[-20:] if len(returns) >= 20 else returns
    smoothed_return = float(np.mean(recent_returns)) if len(recent_returns) > 0 else 0.0
    drift_rate: float = float(smoothed_return * 0.15 + macro_bias_drift * 0.2)

    for step in range(1, horizon_steps + 1):
        t_factor: float = math.sqrt(step)
        cum_drift: float = drift_rate * step
        for q_name, z in z_scores.items():
            price_q: float = float(current_price * math.exp(cum_drift + z * vol * t_factor))
            quantiles[q_name].append(round(price_q, 5))

    return quantiles


def build_past_only_covariates_matrix(
    covariates: Optional[Mapping[str, Any]],
    context_len: int,
) -> Optional[np.ndarray]:
    """Convert named covariate series into a 2D (num_covariates, context_len) float64 array for TimesFM 3.0."""
    if not covariates or context_len <= 0:
        return None
    rows: List[np.ndarray] = []
    for col, raw in covariates.items():
        if col == "timestamp":
            continue
        arr = np.asarray(raw, dtype=np.float64).ravel()
        arr = arr[np.isfinite(arr)]
        if arr.size == 0:
            continue
        if arr.size > context_len:
            arr = arr[-context_len:]
        elif arr.size < context_len:
            arr = np.pad(arr, (context_len - arr.size, 0), mode="edge")
        rows.append(arr)
    if not rows:
        return None
    return np.stack(rows, axis=0)


__all__ = [
    "build_past_only_covariates_matrix",
    "compute_metrics_from_quantiles",
    "extract_quantile_series",
    "generate_statistical_quantiles",
]
