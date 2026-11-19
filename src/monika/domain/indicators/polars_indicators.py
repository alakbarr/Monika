# ==============================================================================
# File: domain/indicators/polars_indicators.py
# Monika High-Throughput Polars Native Technical Indicator Engine
# ==============================================================================

"""
High-Performance Polars-Native Indicator Calculations (SSOT Numerical Fallbacks).

Guarantees:
- 100% numerical parity with compiled Rust C-ABI kernels (`monika_core_rs`).
- Canonical TradingView / TA-Lib SMA-seeded EMA, Wilder SMA-seeded RSI (flat=50.0),
  Wilder ATR & ADX with strict NaN warmup (never 0.0 during warmup), and Yang-Zhang
  with strict NaN propagation.
- Zero silent coercion of NaN/missing bars to 0.0 or 100.0.
"""

from __future__ import annotations

import logging
from typing import Optional, Union

import numpy as np
import polars as pl

from monika.core.native.rust_bridge import (
    adx_f64,
    atr_f64,
    bollinger_bands_f64,
    ema_f64,
    macd_f64,
    rsi_f64,
    sma_f64,
    stochastic_f64,
    yang_zhang_f64,
)

logger = logging.getLogger("TradingAgent.Indicators.Polars")


def _to_f64_numpy(series: Union[pl.Series, np.ndarray]) -> np.ndarray:
    """Obtain a contiguous float64 numpy view without copying if already float64."""
    arr = series.to_numpy() if isinstance(series, pl.Series) else np.asarray(series)
    if arr.dtype != np.float64:
        return arr.astype(np.float64)
    return np.ascontiguousarray(arr)


def _sma_seeded_ema_np(arr: np.ndarray, period: int) -> np.ndarray:
    """Canonical SMA-seeded EMA with strict NaN warmup [0..period-2] and NaN propagation."""
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if period < 1 or n < period:
        return out

    alpha = 2.0 / (float(period) + 1.0)
    seed = arr[:period]
    if not np.all(np.isfinite(seed)):
        curr = np.nan
    else:
        curr = float(np.mean(seed))
    out[period - 1] = curr

    for t in range(period, n):
        v = float(arr[t])
        if not np.isfinite(v) or not np.isfinite(curr):
            curr = np.nan
        else:
            curr = alpha * v + (1.0 - alpha) * curr
        out[t] = curr
    return out


# ------------------------------------------------------------------------------
# 1. Moving Averages (SMA & EMA)
# ------------------------------------------------------------------------------


def compute_sma_polars(close: pl.Series, period: int = 20) -> pl.Series:
    """Computes Simple Moving Average (SMA) via native Rust C-ABI with Polars fallback."""
    if len(close) < period or period < 1:
        return pl.Series(close.name, [None] * len(close), dtype=pl.Float64)

    arr = _to_f64_numpy(close)
    res = sma_f64(arr, period)
    if res is not None:
        return pl.Series(close.name, res, dtype=pl.Float64)

    return close.rolling_mean(window_size=period, min_samples=period)


def compute_ema_polars(close: pl.Series, period: int = 20) -> pl.Series:
    """Computes canonical SMA-seeded EMA via native Rust C-ABI with exact fallback."""
    if len(close) < period or period < 1:
        return pl.Series(close.name, [None] * len(close), dtype=pl.Float64)

    arr = _to_f64_numpy(close)
    res = ema_f64(arr, period)
    if res is not None:
        return pl.Series(close.name, res, dtype=pl.Float64)

    return pl.Series(close.name, _sma_seeded_ema_np(arr, period), dtype=pl.Float64)


# ------------------------------------------------------------------------------
# 2. Momentum Oscillators (RSI & Stochastic)
# ------------------------------------------------------------------------------


def _rsi_from_avgs(avg_up: float, avg_dn: float) -> float:
    if not np.isfinite(avg_up) or not np.isfinite(avg_dn):
        return float("nan")
    if avg_up == 0.0 and avg_dn == 0.0:
        return 50.0
    if avg_dn == 0.0:
        return 100.0
    if avg_up == 0.0:
        return 0.0
    rs = avg_up / avg_dn
    return 100.0 - (100.0 / (1.0 + rs))


def compute_rsi_polars(close: pl.Series, period: int = 14) -> pl.Series:
    """
    Computes canonical Wilder SMA-seeded Relative Strength Index (RSI).
    Warmup [0..period-1] is NaN; perfectly flat market returns 50.0 (neutral).
    """
    if len(close) < period + 1 or period < 1:
        return pl.Series(close.name, [None] * len(close), dtype=pl.Float64)

    arr = _to_f64_numpy(close)
    res = rsi_f64(arr, period)
    if res is not None:
        return pl.Series(close.name, res, dtype=pl.Float64)

    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    p_f = float(period)

    if np.all(np.isfinite(arr[: period + 1])):
        diffs_seed = np.diff(arr[: period + 1])
        curr_up = float(np.sum(np.where(diffs_seed > 0.0, diffs_seed, 0.0))) / p_f
        curr_dn = float(np.sum(np.where(diffs_seed < 0.0, -diffs_seed, 0.0))) / p_f
    else:
        curr_up = float("nan")
        curr_dn = float("nan")

    out[period] = _rsi_from_avgs(curr_up, curr_dn)

    for t in range(period + 1, n):
        if (
            not np.isfinite(arr[t])
            or not np.isfinite(arr[t - 1])
            or not np.isfinite(curr_up)
            or not np.isfinite(curr_dn)
        ):
            curr_up = float("nan")
            curr_dn = float("nan")
            out[t] = float("nan")
            continue
        diff = float(arr[t] - arr[t - 1])
        up = diff if diff > 0.0 else 0.0
        dn = -diff if diff < 0.0 else 0.0
        curr_up = (curr_up * (p_f - 1.0) + up) / p_f
        curr_dn = (curr_dn * (p_f - 1.0) + dn) / p_f
        out[t] = _rsi_from_avgs(curr_up, curr_dn)

    return pl.Series(close.name, out, dtype=pl.Float64)


def compute_stochastic_polars(
    high: Union[pl.DataFrame, pl.Series],
    low: Optional[Union[pl.Series, np.ndarray]] = None,
    close: Optional[Union[pl.Series, np.ndarray]] = None,
    k_period: int = 14,
    d_period: int = 3,
) -> pl.DataFrame:
    """Computes Stochastic Oscillator %K and %D with flat-range 50.0 parity."""
    if isinstance(high, pl.DataFrame):
        df = high
        h_s = df["high"]
        l_s = df["low"]
        c_s = df["close"]
    else:
        if low is None or close is None:
            raise ValueError("low and close must be provided when high is a Series")
        h_s = high
        l_s = low
        c_s = close

    if len(c_s) < k_period or k_period < 1:
        empty = pl.Series([None] * len(c_s), dtype=pl.Float64)
        return pl.DataFrame({"stoch_k": empty, "stoch_d": empty})

    h_arr = _to_f64_numpy(h_s)
    l_arr = _to_f64_numpy(l_s)
    c_arr = _to_f64_numpy(c_s)

    res = stochastic_f64(h_arr, l_arr, c_arr, k_period, d_period)
    if res is not None:
        k_out, d_out = res
        return pl.DataFrame({"stoch_k": k_out, "stoch_d": d_out})

    l_series = l_s if isinstance(l_s, pl.Series) else pl.Series("low", l_s)
    h_series = h_s if isinstance(h_s, pl.Series) else pl.Series("high", h_s)
    c_series = c_s if isinstance(c_s, pl.Series) else pl.Series("close", c_s)

    lowest_l = l_series.rolling_min(window_size=k_period, min_samples=k_period)
    highest_h = h_series.rolling_max(window_size=k_period, min_samples=k_period)
    denom = highest_h - lowest_l
    safe_denom = pl.when(pl.col("denom").abs() > 1e-12).then(pl.col("denom")).otherwise(1.0)
    k = (
        pl.DataFrame({"c": c_series, "l": lowest_l, "denom": denom})
        .select(
            pl.when(pl.col("denom").is_null() | pl.col("c").is_null())
            .then(None)
            .when(pl.col("denom").abs() <= 1e-12)
            .then(50.0)
            .otherwise(((pl.col("c") - pl.col("l")) / safe_denom) * 100.0)
        )
        .to_series()
        .alias("stoch_k")
    )
    d = k.rolling_mean(window_size=d_period, min_samples=d_period).alias("stoch_d")

    return pl.DataFrame({"stoch_k": k, "stoch_d": d})


# ------------------------------------------------------------------------------
# 3. Volatility Indicators (ATR, Bollinger Bands, Yang-Zhang)
# ------------------------------------------------------------------------------


def compute_atr_polars(
    high: Union[pl.DataFrame, pl.Series],
    low: Optional[Union[pl.Series, np.ndarray]] = None,
    close: Optional[Union[pl.Series, np.ndarray]] = None,
    period: int = 14,
) -> pl.Series:
    """
    Computes canonical Average True Range (ATR) with Wilder smoothing and NaN warmup.
    Fast-path: Compiled native Rust C-ABI kernel (monika_core_rs).
    """
    if isinstance(high, pl.DataFrame):
        df = high
        h_s = df["high"]
        l_s = df["low"]
        c_s = df["close"]
    else:
        if low is None or close is None:
            raise ValueError("low and close must be provided when high is a Series")
        h_s = high
        l_s = low
        c_s = close

    if len(c_s) < period or period < 1:
        return pl.Series("atr", [None] * len(c_s), dtype=pl.Float64)

    h_arr = _to_f64_numpy(h_s)
    l_arr = _to_f64_numpy(l_s)
    c_arr = _to_f64_numpy(c_s)

    res = atr_f64(h_arr, l_arr, c_arr, period)
    if res is not None:
        return pl.Series("atr", res, dtype=pl.Float64)

    n = len(c_arr)
    atr_py = np.full(n, np.nan, dtype=np.float64)
    tr_sum = 0.0
    seed_valid = True
    prev_atr = float("nan")
    p_f = float(period)

    for i in range(n):
        h = float(h_arr[i])
        l = float(l_arr[i])
        bar_valid = np.isfinite(h) and np.isfinite(l) and (i == 0 or np.isfinite(c_arr[i - 1]))
        if not bar_valid:
            tr = float("nan")
        elif i == 0:
            tr = h - l
        else:
            cp = float(c_arr[i - 1])
            tr = max(h - l, abs(h - cp), abs(l - cp))

        if i < period:
            if not np.isfinite(tr):
                seed_valid = False
            else:
                tr_sum += tr
            if i == period - 1:
                prev_atr = (tr_sum / p_f) if seed_valid else float("nan")
                atr_py[i] = prev_atr
        else:
            if not np.isfinite(tr) or not np.isfinite(prev_atr):
                prev_atr = float("nan")
            else:
                prev_atr = (prev_atr * (p_f - 1.0) + tr) / p_f
            atr_py[i] = prev_atr

    return pl.Series("atr", atr_py, dtype=pl.Float64)


def compute_bollinger_bands_polars(
    close: pl.Series,
    period: int = 20,
    num_std: float = 2.0,
) -> pl.DataFrame:
    """Computes Bollinger Bands: middle, upper, lower, pct_b, and bandwidth."""
    if len(close) < period or period < 1:
        empty = pl.Series([None] * len(close), dtype=pl.Float64)
        return pl.DataFrame({"upper": empty, "middle": empty, "lower": empty, "pct_b": empty, "bandwidth": empty})

    c_arr = _to_f64_numpy(close)
    res = bollinger_bands_f64(c_arr, period, num_std)
    if res is not None:
        mavg, upper, lower = res
    else:
        s = close if isinstance(close, pl.Series) else pl.Series("close", close)
        mavg = s.rolling_mean(window_size=period, min_samples=period).to_numpy()
        std_pl = s.rolling_std(window_size=period, min_samples=period, ddof=0).to_numpy()
        upper = mavg + num_std * std_pl
        lower = mavg - num_std * std_pl

    diff = upper - lower
    with np.errstate(divide="ignore", invalid="ignore"):
        pct_b = np.where(~np.isfinite(diff), np.nan, np.where(diff != 0.0, (c_arr - lower) / diff, 0.0))
        bandwidth = np.where(~np.isfinite(mavg), np.nan, np.where(mavg != 0.0, (diff / mavg) * 100.0, 0.0))

    return pl.DataFrame(
        {
            "upper": upper,
            "middle": mavg,
            "lower": lower,
            "pct_b": pct_b,
            "bandwidth": bandwidth,
        }
    )


def compute_yang_zhang_polars(
    df: pl.DataFrame,
    window: int = 20,
) -> pl.Series:
    """
    Computes Yang-Zhang historical volatility estimator.
    Warmup [0..window-1] and corrupted windows preserve NaN (fail-closed).
    """
    if len(df) < window + 1 or window < 2:
        return pl.Series("yang_zhang", [None] * len(df), dtype=pl.Float64)

    o_arr = _to_f64_numpy(df["open"])
    h_arr = _to_f64_numpy(df["high"])
    l_arr = _to_f64_numpy(df["low"])
    c_arr = _to_f64_numpy(df["close"])

    res = yang_zhang_f64(o_arr, h_arr, l_arr, c_arr, window)
    if res is not None:
        return pl.Series("yang_zhang", res, dtype=pl.Float64)

    # Strict Polars fallback preserving NaN warmup and corrupted bars
    open_p = df["open"].clip(lower_bound=1e-6)
    close_p = df["close"].clip(lower_bound=1e-6)
    high_p = df["high"].clip(lower_bound=1e-6)
    low_p = df["low"].clip(lower_bound=1e-6)

    log_oc = (close_p / open_p).log()
    log_co_prev = (open_p / close_p.shift(1)).log()
    log_ho = (high_p / open_p).log()
    log_lo = (low_p / open_p).log()
    log_hc = (high_p / close_p).log()
    log_lc = (low_p / close_p).log()

    rs = (log_ho * log_hc + log_lo * log_lc).rolling_mean(window_size=window, min_samples=window)
    overnight_var = log_co_prev.rolling_var(window_size=window, min_samples=window)
    oc_var = log_oc.rolling_var(window_size=window, min_samples=window)

    k = 0.34 / (1.34 + (window + 1) / (window - 1))
    sigma2 = overnight_var + k * oc_var + (1.0 - k) * rs
    return sigma2.clip(lower_bound=0.0).sqrt().alias("yang_zhang")


# ------------------------------------------------------------------------------
# 4. Trend Indicators (MACD)
# ------------------------------------------------------------------------------


def compute_macd_polars(
    close: pl.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> pl.DataFrame:
    """Computes MACD using canonical SMA-seeded EMAs matching Rust C-ABI."""
    if len(close) < slow or slow < 1 or fast < 1 or slow <= fast or signal < 1:
        empty = pl.Series([None] * len(close), dtype=pl.Float64)
        return pl.DataFrame({"macd": empty, "macd_signal": empty, "macd_diff": empty})

    c_arr = _to_f64_numpy(close)
    res = macd_f64(c_arr, fast, slow, signal)
    if res is not None:
        macd_val, macd_sig, macd_hist = res
        return pl.DataFrame({"macd": macd_val, "macd_signal": macd_sig, "macd_diff": macd_hist})

    fast_ema = _sma_seeded_ema_np(c_arr, fast)
    slow_ema = _sma_seeded_ema_np(c_arr, slow)
    macd_line = np.full(len(c_arr), np.nan, dtype=np.float64)
    t0 = slow - 1
    macd_line[t0:] = fast_ema[t0:] - slow_ema[t0:]

    sig_tail = _sma_seeded_ema_np(macd_line[t0:], signal)
    signal_line = np.full(len(c_arr), np.nan, dtype=np.float64)
    signal_line[t0:] = sig_tail
    hist = macd_line - signal_line

    return pl.DataFrame({"macd": macd_line, "macd_signal": signal_line, "macd_diff": hist})


# ------------------------------------------------------------------------------
# 5. Directional Movement (ADX, +DI, -DI)
# ------------------------------------------------------------------------------


def compute_adx_polars(
    high: Union[pl.DataFrame, pl.Series],
    low: Optional[Union[pl.Series, np.ndarray]] = None,
    close: Optional[Union[pl.Series, np.ndarray]] = None,
    period: int = 14,
) -> pl.DataFrame:
    """
    Computes Average Directional Index (ADX), +DI, and -DI with canonical Wilder
    smoothing, zero off-by-one, and NaN warmup.
    """
    if isinstance(high, pl.DataFrame):
        df = high
        h_s = df["high"]
        l_s = df["low"]
        c_s = df["close"]
    else:
        if low is None or close is None:
            raise ValueError("low and close must be provided when high is a Series")
        h_s = high
        l_s = low
        c_s = close

    n = len(c_s)
    if n < period * 2 or period < 1:
        empty = pl.Series([None] * n, dtype=pl.Float64)
        return pl.DataFrame({"adx": empty, "adx_pos": empty, "adx_neg": empty})

    h = _to_f64_numpy(h_s)
    l = _to_f64_numpy(l_s)
    c = _to_f64_numpy(c_s)

    rust_res = adx_f64(h, l, c, period=period)
    if rust_res is not None:
        r_adx, r_pdi, r_ndi = rust_res
        return pl.DataFrame(
            {
                "adx": pl.Series(r_adx, dtype=pl.Float64),
                "adx_pos": pl.Series(r_pdi, dtype=pl.Float64),
                "adx_neg": pl.Series(r_ndi, dtype=pl.Float64),
            }
        )

    out_adx = np.full(n, np.nan, dtype=np.float64)
    out_pdi = np.full(n, np.nan, dtype=np.float64)
    out_ndi = np.full(n, np.nan, dtype=np.float64)

    if not np.all(np.isfinite(h)) or not np.all(np.isfinite(l)) or not np.all(np.isfinite(c)):
        return pl.DataFrame({"adx": out_adx, "adx_pos": out_pdi, "adx_neg": out_ndi})

    pdm = np.maximum(h[1:], c[:-1])
    pdn = np.minimum(l[1:], c[:-1])
    valid_dm = pdm - pdn

    diff_up = h[1:] - h[:-1]
    diff_down = l[:-1] - l[1:]
    pos = np.where((diff_up > diff_down) & (diff_up > 0.0), diff_up, 0.0)
    neg = np.where((diff_down > diff_up) & (diff_down > 0.0), diff_down, 0.0)

    p_float = float(period)
    m = n - period
    trs = np.zeros(m, dtype=np.float64)
    dip = np.zeros(m, dtype=np.float64)
    din = np.zeros(m, dtype=np.float64)

    trs[0] = float(np.sum(valid_dm[:period]))
    dip[0] = float(np.sum(pos[:period]))
    din[0] = float(np.sum(neg[:period]))

    for i in range(1, m):
        k_idx = period - 1 + i
        trs[i] = trs[i - 1] - (trs[i - 1] / p_float) + valid_dm[k_idx]
        dip[i] = dip[i - 1] - (dip[i - 1] / p_float) + pos[k_idx]
        din[i] = din[i - 1] - (din[i - 1] / p_float) + neg[k_idx]

    dx = np.zeros(m, dtype=np.float64)
    for i in range(m):
        if trs[i] > 0.0:
            pdi = 100.0 * (dip[i] / trs[i])
            ndi = 100.0 * (din[i] / trs[i])
        else:
            pdi = 0.0
            ndi = 0.0
        out_pdi[period + i] = pdi
        out_ndi[period + i] = ndi
        sum_di = pdi + ndi
        dx[i] = (100.0 * abs(pdi - ndi) / sum_di) if sum_di > 0.0 else 0.0

    adx_curr = float(np.mean(dx[:period]))
    out_adx[2 * period - 1] = adx_curr
    for i in range(period, m):
        adx_curr = ((adx_curr * (p_float - 1.0)) + dx[i]) / p_float
        out_adx[period + i] = adx_curr

    return pl.DataFrame({"adx": out_adx, "adx_pos": out_pdi, "adx_neg": out_ndi})


__all__ = [
    "compute_sma_polars",
    "compute_ema_polars",
    "compute_rsi_polars",
    "compute_stochastic_polars",
    "compute_atr_polars",
    "compute_bollinger_bands_polars",
    "compute_yang_zhang_polars",
    "compute_macd_polars",
    "compute_adx_polars",
]
