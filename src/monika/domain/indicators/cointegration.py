"""
Cointegration & Mean-Reversion Analysis for Commodity, Equity, and FX Pairs.

Provides:
- Augmented Dickey-Fuller (ADF) stationarity testing with real lagged dy terms.
- Engle-Granger two-step cointegration regression and residual testing.
- Ornstein-Uhlenbeck (OU) continuous parameter estimation:
  * Speed of mean reversion (kappa)
  * Long-term equilibrium level (theta)
  * Half-life of mean reversion (t_half = ln(2) / kappa)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Tuple

import numpy as np

ENGLE_YOO_CRITICAL_VALUES: dict[str, float] = {"1%": -3.90, "5%": -3.34, "10%": -3.04}


def _linear_regression(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """Pure NumPy OLS regression returning (slope, intercept) with constant-series guard."""
    if len(x) < 2 or float(np.std(x)) <= 1e-12:
        return 0.0, float(np.mean(y)) if len(y) > 0 else 0.0
    p = np.polyfit(x, y, 1)
    return float(p[0]), float(p[1])


@dataclass(frozen=True)
class CointegrationResult:
    is_cointegrated: bool
    hedge_ratio_beta: float
    intercept_alpha: float
    adf_statistic: float
    p_value: float
    critical_values: dict[str, float]
    ou_kappa: float
    ou_theta: float
    half_life_bars: float
    spread_zscore_latest: float

    @property
    def hedge_ratio(self) -> float:
        return self.hedge_ratio_beta

    @property
    def ou_half_life_bars(self) -> float:
        return self.half_life_bars

    def __getitem__(self, item: str) -> Any:
        if hasattr(self, item):
            return getattr(self, item)
        raise KeyError(item)

    def __contains__(self, item: str) -> bool:
        return hasattr(self, item)


def adf_test_approx(series: np.ndarray, max_lags: int = 1) -> Tuple[float, float, dict[str, float]]:
    """
    Augmented Dickey-Fuller test with constant drift and `max_lags` lagged dy terms.
    Returns (adf_stat, p_value_approx, crit_values).
    """
    arr = np.asarray(series, dtype=np.float64)
    clean = arr[np.isfinite(arr)]
    n = len(clean)
    crit_values = dict(ENGLE_YOO_CRITICAL_VALUES)
    if n < 20 or float(np.std(clean)) <= 1e-12:
        return 0.0, 1.0, crit_values

    dy = np.diff(clean)
    y_lag = clean[:-1]
    p = max(0, min(int(max_lags), (len(dy) - 5) // 2))

    # Build design matrix: [1, y_{t-1}, dy_{t-1}, ..., dy_{t-p}]
    target_dy = dy[p:]
    cols = [np.ones(len(target_dy), dtype=np.float64), y_lag[p:]]
    for lag in range(1, p + 1):
        cols.append(dy[p - lag : len(dy) - lag])
    x_mat = np.column_stack(cols)

    dof = len(target_dy) - x_mat.shape[1]
    if dof <= 1:
        return 0.0, 1.0, crit_values

    try:
        beta, _, _, _ = np.linalg.lstsq(x_mat, target_dy, rcond=None)
        gamma = float(beta[1])
        residuals = target_dy - x_mat @ beta
        s2 = float(np.sum(residuals**2)) / dof
        inv_xx = np.linalg.inv(x_mat.T @ x_mat)
        var_gamma = s2 * float(inv_xx[1, 1])
        if var_gamma <= 0.0 or not np.isfinite(var_gamma):
            return 0.0, 1.0, crit_values
        se_gamma = float(np.sqrt(var_gamma))
        t_stat = gamma / se_gamma if se_gamma > 1e-12 else 0.0
    except np.linalg.LinAlgError:
        return 0.0, 1.0, crit_values

    if t_stat <= -3.90:
        p_val = 0.01
    elif t_stat <= -3.34:
        p_val = 0.05
    elif t_stat <= -3.04:
        p_val = 0.10
    else:
        p_val = min(1.0, 0.10 + 0.3 * (t_stat - (-3.04)))

    return float(t_stat), float(p_val), crit_values


def fit_ornstein_uhlenbeck(spread: np.ndarray, dt: float = 1.0) -> Tuple[float, float, float]:
    """
    Fits discrete AR(1) specification of continuous Ornstein-Uhlenbeck process:
    spread_{t} = a + b * spread_{t-1} + e_t
    """
    arr = np.asarray(spread, dtype=np.float64)
    clean = arr[np.isfinite(arr)]
    if len(clean) < 15 or float(np.std(clean)) <= 1e-12:
        return 0.0, float(np.mean(clean)) if len(clean) > 0 else 0.0, 999.0

    y = clean[1:]
    x = clean[:-1]
    b, a = _linear_regression(x, y)

    if b <= 0.0 or b >= 1.0:
        return 0.0, float(np.mean(clean)), 999.0

    kappa = -float(np.log(b)) / dt
    theta = a / (1.0 - b)
    half_life = float(np.log(2.0)) / kappa if kappa > 1e-9 else 999.0
    return float(kappa), float(theta), float(half_life)


def analyze_pairs_cointegration(
    series_y: Any,
    series_x: Any,
    max_lags: int = 1,
) -> CointegrationResult:
    """
    Performs Engle-Granger two-step cointegration test between series Y and X:
    Step 1: OLS regression Y = alpha + beta * X
    Step 2: Stationary ADF test on residuals epsilon = Y - (alpha + beta * X)
    Step 3: OU mean-reversion speed and half-life estimation.
    """
    y = np.asarray(series_y, dtype=np.float64)
    x = np.asarray(series_x, dtype=np.float64)

    valid = np.isfinite(y) & np.isfinite(x)
    if int(valid.sum()) < 30:
        return CointegrationResult(
            is_cointegrated=False,
            hedge_ratio_beta=1.0,
            intercept_alpha=0.0,
            adf_statistic=0.0,
            p_value=1.0,
            critical_values=dict(ENGLE_YOO_CRITICAL_VALUES),
            ou_kappa=0.0,
            ou_theta=0.0,
            half_life_bars=999.0,
            spread_zscore_latest=0.0,
        )

    y_clean = y[valid]
    x_clean = x[valid]

    if float(np.std(x_clean)) <= 1e-12 or float(np.std(y_clean)) <= 1e-12:
        return CointegrationResult(
            is_cointegrated=False,
            hedge_ratio_beta=0.0,
            intercept_alpha=float(np.mean(y_clean)),
            adf_statistic=0.0,
            p_value=1.0,
            critical_values=dict(ENGLE_YOO_CRITICAL_VALUES),
            ou_kappa=0.0,
            ou_theta=0.0,
            half_life_bars=999.0,
            spread_zscore_latest=0.0,
        )

    beta, alpha = _linear_regression(x_clean, y_clean)
    spread = y_clean - (alpha + beta * x_clean)

    adf_stat, p_val, crits = adf_test_approx(spread, max_lags=max_lags)
    is_coint = bool(p_val <= 0.05)
    kappa, theta, half_life = fit_ornstein_uhlenbeck(spread)

    spread_std = float(np.std(spread, ddof=1))
    latest_z = float((spread[-1] - theta) / spread_std) if spread_std > 1e-12 else 0.0

    return CointegrationResult(
        is_cointegrated=is_coint,
        hedge_ratio_beta=float(beta),
        intercept_alpha=float(alpha),
        adf_statistic=float(adf_stat),
        p_value=float(p_val),
        critical_values=crits,
        ou_kappa=float(kappa),
        ou_theta=float(theta),
        half_life_bars=float(half_life),
        spread_zscore_latest=float(latest_z),
    )


test_cointegration_ou = analyze_pairs_cointegration
