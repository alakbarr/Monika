"""
Core Pure Mathematical and Statistical Indicator Functions.
Extracted as a pure leaf under ``monika.domain.indicators.classic`` so
``_classic_extended`` and the ``classic`` facade form a strict DAG.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

import numpy as np
import pandas as pd

from monika.core.native.rust_bridge import (
    adx_f64,
    atr_f64,
    bollinger_bands_f64,
    ema_f64,
    macd_f64,
    rolling_corr_f64,
    rsi_f64,
    sma_f64,
    stochastic_f64,
    yang_zhang_f64,
)

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Pure Statistical & Volatility Functions
# ------------------------------------------------------------------


def compute_yang_zhang_volatility(df: pd.DataFrame, window: int = 20) -> pd.Series:
    """
    Yang-Zhang (2000) historical volatility estimator.
    Handles overnight jump risk and open-to-close drift with strict NaN warmup.
    """
    if df is None or len(df) < window + 1:
        return pd.Series(index=df.index if df is not None else [], dtype=float)

    n = max(2, window)
    o_raw = df["open"].to_numpy(dtype=np.float64, copy=False)
    h_raw = df["high"].to_numpy(dtype=np.float64, copy=False)
    l_raw = df["low"].to_numpy(dtype=np.float64, copy=False)
    c_raw = df["close"].to_numpy(dtype=np.float64, copy=False)
    open_p = np.maximum(o_raw, 1e-6)
    high_p = np.maximum(h_raw, open_p)
    low_p = np.maximum(l_raw, 1e-6)
    close_p = c_raw

    yz_arr = yang_zhang_f64(open_p, high_p, low_p, close_p, n)
    if yz_arr is not None:
        return pd.Series(yz_arr, index=df.index, dtype=float)

    import polars as pl
    from monika.domain.indicators.polars_indicators import compute_yang_zhang_polars

    pl_df = pl.DataFrame(
        {
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
        }
    )
    yz_pl = compute_yang_zhang_polars(pl_df, window=n)
    return pd.Series(yz_pl.to_numpy(), index=df.index, dtype=float)


def compute_lag1_autocorrelation(close: pd.Series, window: int = 20) -> pd.Series:
    """
    Lag-1 return autocorrelation rolling window.
    AC1 > 0 signals trending persistence; AC1 < 0 signals mean reversion.
    """
    if close is None or len(close) < window + 2:
        return pd.Series(index=close.index if close is not None else [], dtype=float)

    returns = close.astype(float).pct_change(fill_method=None)
    r_lag = returns.shift(1)
    fast = rolling_corr_f64(returns.to_numpy(dtype=np.float64), r_lag.to_numpy(dtype=np.float64), window)
    if fast is not None:
        return pd.Series(fast, index=close.index, dtype=float)
    ac1 = returns.rolling(window).corr(r_lag).clip(-1.0, 1.0)
    return pd.Series(ac1, index=close.index, dtype=float)


# ------------------------------------------------------------------
# Pure Indicator Computation Functions
# ------------------------------------------------------------------


def compute_moving_averages(
    close: pd.Series,
    sma_periods: tuple[int, ...] = (20, 50, 200),
    ema_periods: tuple[int, ...] = (9, 21, 50, 200),
) -> dict[str, pd.Series]:
    """Computes SMAs and canonical SMA-seeded EMAs via Rust C-ABI with Polars fallback."""
    result: dict[str, pd.Series] = {}
    close_vals = close.to_numpy(dtype=float) if isinstance(close, pd.Series) else np.asarray(close, dtype=float)
    idx = close.index if isinstance(close, pd.Series) else None

    for p in sma_periods:
        s_arr = sma_f64(close_vals, p)
        if s_arr is not None:
            result[f"SMA_{p}"] = pd.Series(s_arr, index=idx)
        else:
            import polars as pl
            from monika.domain.indicators.polars_indicators import compute_sma_polars

            s_pl = compute_sma_polars(pl.Series("close", close_vals), period=p)
            result[f"SMA_{p}"] = pd.Series(s_pl.to_numpy(), index=idx)

    for p in ema_periods:
        e_arr = ema_f64(close_vals, p)
        if e_arr is not None:
            result[f"EMA_{p}"] = pd.Series(e_arr, index=idx)
        else:
            import polars as pl
            from monika.domain.indicators.polars_indicators import compute_ema_polars

            e_pl = compute_ema_polars(pl.Series("close", close_vals), period=p)
            result[f"EMA_{p}"] = pd.Series(e_pl.to_numpy(), index=idx)

    return result


def compute_rsi(close: pd.Series | Any, period: int = 14, *, method: Literal["wilder", "sma"] = "wilder") -> pd.Series:
    """Computes canonical Wilder SMA-seeded RSI (or causal trailing SMA RSI when `method='sma'`)."""
    if method not in ("wilder", "sma"):
        raise ValueError(f"Unsupported RSI method: {method!r}")
    close_vals = close.to_numpy(dtype=float) if isinstance(close, pd.Series) else np.asarray(close, dtype=float)
    idx = close.index if isinstance(close, pd.Series) else None

    if method == "sma":
        n = len(close_vals)
        out = np.full(n, np.nan, dtype=float)
        if period >= 1 and n >= period + 1:
            deltas = np.diff(close_vals)
            gains = np.where(~np.isfinite(deltas), np.nan, np.where(deltas > 0.0, deltas, 0.0))
            losses = np.where(~np.isfinite(deltas), np.nan, np.where(deltas < 0.0, -deltas, 0.0))
            for i in range(period, n):
                avg_gain = float(np.mean(gains[i - period : i]))
                avg_loss = float(np.mean(losses[i - period : i]))
                if not np.isfinite(avg_gain) or not np.isfinite(avg_loss):
                    out[i] = np.nan
                elif avg_loss == 0.0:
                    out[i] = 100.0
                else:
                    rs = avg_gain / avg_loss
                    out[i] = 100.0 - (100.0 / (1.0 + rs))
        return pd.Series(out, index=idx)

    r_arr = rsi_f64(close_vals, period)
    if r_arr is not None:
        return pd.Series(r_arr, index=idx)

    import polars as pl
    from monika.domain.indicators.polars_indicators import compute_rsi_polars

    r_pl = compute_rsi_polars(pl.Series("close", close_vals), period=period)
    return pd.Series(r_pl.to_numpy(), index=idx)


def compute_stochastic(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    k_period: int = 14,
    d_period: int = 3,
) -> tuple[pd.Series, pd.Series]:
    """Computes Stochastic %K and %D with Rust acceleration and Polars fallback."""
    high_vals = high.to_numpy(dtype=float) if isinstance(high, pd.Series) else np.asarray(high, dtype=float)
    low_vals = low.to_numpy(dtype=float) if isinstance(low, pd.Series) else np.asarray(low, dtype=float)
    close_vals = close.to_numpy(dtype=float) if isinstance(close, pd.Series) else np.asarray(close, dtype=float)
    idx = close.index if isinstance(close, pd.Series) else None

    stoch_res = stochastic_f64(high_vals, low_vals, close_vals, k_period, d_period)
    if stoch_res is not None:
        out_k, out_d = stoch_res
        return pd.Series(out_k, index=idx), pd.Series(out_d, index=idx)

    import polars as pl
    from monika.domain.indicators.polars_indicators import compute_stochastic_polars

    pl_df = pl.DataFrame({"high": high_vals, "low": low_vals, "close": close_vals})
    stoch_df = compute_stochastic_polars(pl_df, k_period=k_period, d_period=d_period)
    return pd.Series(stoch_df["stoch_k"].to_numpy(), index=idx), pd.Series(stoch_df["stoch_d"].to_numpy(), index=idx)


def compute_macd(
    close: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Computes MACD line, signal line, and histogram with Rust acceleration and Polars fallback."""
    close_vals = close.to_numpy(dtype=float) if isinstance(close, pd.Series) else np.asarray(close, dtype=float)
    idx = close.index if isinstance(close, pd.Series) else None

    macd_res = macd_f64(close_vals, fast, slow, signal)
    if macd_res is not None:
        m_line, s_line, h_diff = macd_res
        return pd.Series(m_line, index=idx), pd.Series(s_line, index=idx), pd.Series(h_diff, index=idx)

    import polars as pl
    from monika.domain.indicators.polars_indicators import compute_macd_polars

    m_df = compute_macd_polars(pl.Series("close", close_vals), fast=fast, slow=slow, signal=signal)
    return (
        pd.Series(m_df["macd"].to_numpy(), index=idx),
        pd.Series(m_df["macd_signal"].to_numpy(), index=idx),
        pd.Series(m_df["macd_diff"].to_numpy(), index=idx),
    )


def compute_bollinger_bands(
    close: pd.Series,
    period: int = 20,
    std_dev: float = 2.0,
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series, pd.Series]:
    """Computes Bollinger Bands: upper, middle, lower, pct_b, bandwidth."""
    close_vals = close.to_numpy(dtype=float) if isinstance(close, pd.Series) else np.asarray(close, dtype=float)
    idx = close.index if isinstance(close, pd.Series) else None

    bb_arrs = bollinger_bands_f64(close_vals, period, std_dev)
    if bb_arrs is not None:
        mavg, upper, lower = bb_arrs
        diff = upper - lower
        with np.errstate(divide="ignore", invalid="ignore"):
            pct_b = np.where(~np.isfinite(diff), np.nan, np.where(diff != 0.0, (close_vals - lower) / diff, 0.0))
            wband = np.where(~np.isfinite(mavg), np.nan, np.where(mavg != 0.0, (diff / mavg) * 100.0, 0.0))
        return (
            pd.Series(upper, index=idx),
            pd.Series(mavg, index=idx),
            pd.Series(lower, index=idx),
            pd.Series(pct_b, index=idx),
            pd.Series(wband, index=idx),
        )

    import polars as pl
    from monika.domain.indicators.polars_indicators import compute_bollinger_bands_polars

    bb_df = compute_bollinger_bands_polars(pl.Series("close", close_vals), period=period, num_std=std_dev)
    return (
        pd.Series(bb_df["upper"].to_numpy(), index=idx),
        pd.Series(bb_df["middle"].to_numpy(), index=idx),
        pd.Series(bb_df["lower"].to_numpy(), index=idx),
        pd.Series(bb_df["pct_b"].to_numpy(), index=idx),
        pd.Series(bb_df["bandwidth"].to_numpy(), index=idx),
    )


def compute_atr(
    high: pd.Series | Any,
    low: pd.Series | Any,
    close: pd.Series | Any,
    period: int = 14,
    *,
    method: Literal["wilder", "sma"] = "wilder",
) -> pd.Series:
    """Computes canonical Wilder ATR (or causal trailing SMA ATR when `method='sma'`)."""
    if method not in ("wilder", "sma"):
        raise ValueError(f"Unsupported ATR method: {method!r}")
    h_arr = high.to_numpy(dtype=float) if isinstance(high, pd.Series) else np.asarray(high, dtype=float)
    l_arr = low.to_numpy(dtype=float) if isinstance(low, pd.Series) else np.asarray(low, dtype=float)
    c_arr = close.to_numpy(dtype=float) if isinstance(close, pd.Series) else np.asarray(close, dtype=float)
    idx = close.index if isinstance(close, pd.Series) else None

    if method == "sma":
        n = min(len(h_arr), len(l_arr), len(c_arr))
        out = np.full(len(c_arr), np.nan, dtype=float)
        if period >= 1 and n >= period + 1:
            prev_c = c_arr[: n - 1]
            trs = np.maximum(
                h_arr[1:n] - l_arr[1:n],
                np.maximum(np.abs(h_arr[1:n] - prev_c), np.abs(l_arr[1:n] - prev_c)),
            )
            for i in range(period, n):
                val = float(np.mean(trs[i - period : i]))
                out[i] = val if np.isfinite(val) else np.nan
        return pd.Series(out, index=idx)

    a_arr = atr_f64(h_arr, l_arr, c_arr, period)
    if a_arr is not None:
        return pd.Series(a_arr, index=idx)

    import polars as pl
    from monika.domain.indicators.polars_indicators import compute_atr_polars

    pl_df = pl.DataFrame({"high": h_arr, "low": l_arr, "close": c_arr})
    atr_pl = compute_atr_polars(pl_df, period=period)
    return pd.Series(atr_pl.to_numpy(), index=idx)


def compute_adx(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Computes ADX, +DI, and -DI using compiled Rust kernel or vectorized Polars engine."""
    h_arr = high.to_numpy(dtype=float) if isinstance(high, pd.Series) else np.asarray(high, dtype=float)
    l_arr = low.to_numpy(dtype=float) if isinstance(low, pd.Series) else np.asarray(low, dtype=float)
    c_arr = close.to_numpy(dtype=float) if isinstance(close, pd.Series) else np.asarray(close, dtype=float)
    idx = close.index if isinstance(close, pd.Series) else None

    rust_res = adx_f64(h_arr, l_arr, c_arr, period=period)
    if rust_res is not None:
        r_adx, r_pdi, r_ndi = rust_res
        return (
            pd.Series(r_adx, index=idx),
            pd.Series(r_pdi, index=idx),
            pd.Series(r_ndi, index=idx),
        )

    import polars as pl
    from monika.domain.indicators.polars_indicators import compute_adx_polars

    pl_df = pl.DataFrame({"high": h_arr, "low": l_arr, "close": c_arr})
    adx_pl, pdi_pl, ndi_pl = compute_adx_polars(pl_df, period=period)
    return (
        pd.Series(adx_pl.to_numpy(), index=idx),
        pd.Series(pdi_pl.to_numpy(), index=idx),
        pd.Series(ndi_pl.to_numpy(), index=idx),
    )


def compute_pivot_points(high: float, low: float, close: float, method: str = "classic") -> dict[str, Any]:
    """Computes Classical / Camarilla / Fibonacci / Woodie Pivot Points from one bar."""
    if method == "fibonacci":
        pp = (high + low + close) / 3.0
        rng = high - low
        return {
            "pivot": round(pp, 5),
            "r1": round(pp + 0.382 * rng, 5),
            "r2": round(pp + 0.618 * rng, 5),
            "r3": round(pp + 1.0 * rng, 5),
            "s1": round(pp - 0.382 * rng, 5),
            "s2": round(pp - 0.618 * rng, 5),
            "s3": round(pp - 1.0 * rng, 5),
        }
    elif method == "camarilla":
        rng = high - low
        return {
            "pivot": round((high + low + close) / 3.0, 5),
            "r4": round(close + rng * 1.1 / 2, 5),
            "r3": round(close + rng * 1.1 / 4, 5),
            "r2": round(close + rng * 1.1 / 6, 5),
            "r1": round(close + rng * 1.1 / 12, 5),
            "s1": round(close - rng * 1.1 / 12, 5),
            "s2": round(close - rng * 1.1 / 6, 5),
            "s3": round(close - rng * 1.1 / 4, 5),
            "s4": round(close - rng * 1.1 / 2, 5),
        }
    elif method == "woodie":
        pp = (high + low + 2.0 * close) / 4.0
        rng = high - low
        return {
            "pivot": round(pp, 5),
            "r1": round(2.0 * pp - low, 5),
            "r2": round(pp + rng, 5),
            "s1": round(2.0 * pp - high, 5),
            "s2": round(pp - rng, 5),
        }
    elif method == "all":
        return {
            "classic": compute_pivot_points(high, low, close, method="classic"),
            "fibonacci": compute_pivot_points(high, low, close, method="fibonacci"),
            "camarilla": compute_pivot_points(high, low, close, method="camarilla"),
            "woodie": compute_pivot_points(high, low, close, method="woodie"),
        }
    else:  # classic
        pp = (high + low + close) / 3.0
        return {
            "pivot": round(pp, 5),
            "r1": round(2 * pp - low, 5),
            "r2": round(pp + (high - low), 5),
            "r3": round(high + 2 * (pp - low), 5),
            "s1": round(2 * pp - high, 5),
            "s2": round(pp - (high - low), 5),
            "s3": round(low - 2 * (high - pp), 5),
        }


def compute_ichimoku(
    df: pd.DataFrame,
    tenkan_period: int = 9,
    kijun_period: int = 26,
    senkou_b_period: int = 52,
) -> dict[str, Any]:
    """
    Computes causal Ichimoku Kinko Hyo components (zero negative-shift look-ahead):
    - Tenkan-sen, Kijun-sen
    - Senkou Span A/B shifted forward (+kijun_period) for the current Kumo cloud
    - Causal Chikou value (close price compared against price kijun_period bars ago)
    """
    if df is None or len(df) < senkou_b_period:
        return {"status": "unavailable"}

    high = df["high"]
    low = df["low"]
    close = df["close"]

    tenkan = (
        pd.Series(high.rolling(tenkan_period).max(), index=df.index)
        + pd.Series(low.rolling(tenkan_period).min(), index=df.index)
    ) / 2.0
    kijun = (
        pd.Series(high.rolling(kijun_period).max(), index=df.index)
        + pd.Series(low.rolling(kijun_period).min(), index=df.index)
    ) / 2.0
    senkou_a = ((tenkan + kijun) / 2.0).shift(kijun_period)
    senkou_b = (
        (
            pd.Series(high.rolling(senkou_b_period).max(), index=df.index)
            + pd.Series(low.rolling(senkou_b_period).min(), index=df.index)
        )
        / 2.0
    ).shift(kijun_period)
    # Causal lag reference: price kijun_period bars back relative to current close (no close.shift(-k))
    chikou_ref_close = close.shift(kijun_period)

    last_close = float(close.iloc[-1])
    tk_val = float(tenkan.iloc[-1]) if pd.notna(tenkan.iloc[-1]) else None
    kj_val = float(kijun.iloc[-1]) if pd.notna(kijun.iloc[-1]) else None
    sa_val = float(senkou_a.iloc[-1]) if pd.notna(senkou_a.iloc[-1]) else None
    sb_val = float(senkou_b.iloc[-1]) if pd.notna(senkou_b.iloc[-1]) else None
    ck_ref = float(chikou_ref_close.iloc[-1]) if pd.notna(chikou_ref_close.iloc[-1]) else None

    cloud_color = "neutral"
    price_vs_cloud = "inside"
    if sa_val is not None and sb_val is not None:
        cloud_color = "bullish" if sa_val > sb_val else "bearish"
        cloud_top = max(sa_val, sb_val)
        cloud_bottom = min(sa_val, sb_val)
        if last_close > cloud_top:
            price_vs_cloud = "above"
        elif last_close < cloud_bottom:
            price_vs_cloud = "below"

    return {
        "status": "success",
        "tenkan_sen": round(tk_val, 5) if tk_val is not None else None,
        "kijun_sen": round(kj_val, 5) if kj_val is not None else None,
        "senkou_span_a": round(sa_val, 5) if sa_val is not None else None,
        "senkou_span_b": round(sb_val, 5) if sb_val is not None else None,
        "chikou_span": round(last_close, 5),
        "chikou_above_historical_price": bool(last_close > ck_ref) if ck_ref is not None else None,
        "cloud_bias": cloud_color,
        "cloud_color": cloud_color,
        "price_vs_cloud": price_vs_cloud,
        "tk_cross": bool(tk_val > kj_val) if (tk_val is not None and kj_val is not None) else None,
    }
