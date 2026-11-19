# ==============================================================================
# File: domain/indicators/classic.py
# ==============================================================================

"""
Pure Mathematical and Statistical Indicator Functions (Domain SSOT Facade).
Includes moving averages, oscillators, volatility, Ichimoku, pivots, and divergence
detectors backed by Polars vectorization and native Rust C-ABI acceleration.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import numpy as np
import pandas as pd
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
from monika.domain.indicators.polars_indicators import (
    compute_adx_polars,
    compute_atr_polars,
    compute_bollinger_bands_polars,
    compute_ema_polars,
    compute_macd_polars,
    compute_rsi_polars,
    compute_sma_polars,
    compute_stochastic_polars,
    compute_yang_zhang_polars,
)

logger = logging.getLogger("TradingAgent.Indicators")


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
    open_p = df["open"].astype(float).clip(lower=1e-6)
    high_p = df["high"].astype(float).clip(lower=open_p)
    low_p = df["low"].astype(float).clip(lower=1e-6)
    close_p = df["close"].astype(float)

    yz_arr = yang_zhang_f64(
        open_p.to_numpy(dtype=np.float64),
        high_p.to_numpy(dtype=np.float64),
        low_p.to_numpy(dtype=np.float64),
        close_p.to_numpy(dtype=np.float64),
        n,
    )
    if yz_arr is not None:
        return pd.Series(yz_arr, index=df.index, dtype=float)

    pl_df = pl.DataFrame(
        {
            "open": open_p.to_numpy(dtype=np.float64),
            "high": high_p.to_numpy(dtype=np.float64),
            "low": low_p.to_numpy(dtype=np.float64),
            "close": close_p.to_numpy(dtype=np.float64),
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
    pl_series = pl.Series("close", close_vals)

    for p in sma_periods:
        s_arr = sma_f64(close_vals, p)
        if s_arr is not None:
            result[f"SMA_{p}"] = pd.Series(s_arr, index=idx)
        else:
            s_pl = compute_sma_polars(pl_series, period=p)
            result[f"SMA_{p}"] = pd.Series(s_pl.to_numpy(), index=idx)

    for p in ema_periods:
        e_arr = ema_f64(close_vals, p)
        if e_arr is not None:
            result[f"EMA_{p}"] = pd.Series(e_arr, index=idx)
        else:
            e_pl = compute_ema_polars(pl_series, period=p)
            result[f"EMA_{p}"] = pd.Series(e_pl.to_numpy(), index=idx)

    return result


def compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Computes canonical Wilder SMA-seeded RSI via Rust C-ABI with Polars fallback."""
    close_vals = close.to_numpy(dtype=float) if isinstance(close, pd.Series) else np.asarray(close, dtype=float)
    idx = close.index if isinstance(close, pd.Series) else None

    r_arr = rsi_f64(close_vals, period)
    if r_arr is not None:
        return pd.Series(r_arr, index=idx)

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

    bb_df = compute_bollinger_bands_polars(pl.Series("close", close_vals), period=period, num_std=std_dev)
    return (
        pd.Series(bb_df["upper"].to_numpy(), index=idx),
        pd.Series(bb_df["middle"].to_numpy(), index=idx),
        pd.Series(bb_df["lower"].to_numpy(), index=idx),
        pd.Series(bb_df["pct_b"].to_numpy(), index=idx),
        pd.Series(bb_df["bandwidth"].to_numpy(), index=idx),
    )


def compute_atr(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """Computes canonical Wilder ATR with Rust acceleration and Polars fallback."""
    h_arr = high.to_numpy(dtype=float) if isinstance(high, pd.Series) else np.asarray(high, dtype=float)
    l_arr = low.to_numpy(dtype=float) if isinstance(low, pd.Series) else np.asarray(low, dtype=float)
    c_arr = close.to_numpy(dtype=float) if isinstance(close, pd.Series) else np.asarray(close, dtype=float)
    idx = close.index if isinstance(close, pd.Series) else None

    a_arr = atr_f64(h_arr, l_arr, c_arr, period)
    if a_arr is not None:
        return pd.Series(a_arr, index=idx)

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


def detect_rsi_divergence(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    rsi: Optional[pd.Series] = None,
    lookback: int = 30,
) -> dict[str, Any]:
    """
    Detect regular bullish and bearish RSI divergences:
    - Regular Bullish: Price Lower Low, RSI Higher Low
    - Regular Bearish: Price Higher High, RSI Lower High
    """
    if rsi is None:
        try:
            rsi = compute_rsi(close=close, period=14)
        except (ValueError, TypeError, KeyError) as exc:
            return {"divergence": "none", "strength": 0.0, "details": f"RSI computation failed: {exc}"}

    if len(close) < 20 or len(rsi) < 20:
        return {"divergence": "none", "strength": 0.0, "details": "Insufficient data"}

    sub_low = low.iloc[-lookback:]
    sub_high = high.iloc[-lookback:]
    sub_rsi = rsi.iloc[-lookback:]

    bullish_div = False
    bearish_div = False
    details = []

    low_recent = sub_low.iloc[-10:]
    low_prior = sub_low.iloc[:-10]
    if not low_recent.dropna().empty and not low_prior.dropna().empty:
        min_idx_1 = low_recent.idxmin()
        min_idx_2 = low_prior.idxmin()
        rsi_low_1 = float(sub_rsi.loc[min_idx_1])
        rsi_low_2 = float(sub_rsi.loc[min_idx_2])
        if np.isfinite(rsi_low_1) and np.isfinite(rsi_low_2):
            price_low_1 = float(sub_low.loc[min_idx_1])
            price_low_2 = float(sub_low.loc[min_idx_2])
            if price_low_1 < price_low_2 and rsi_low_1 > rsi_low_2 and rsi_low_1 < 50:
                bullish_div = True
                details.append(
                    f"Bullish Divergence: Price Lower Low ({price_low_2:.5f} -> {price_low_1:.5f}) with RSI Higher Low ({rsi_low_2:.1f} -> {rsi_low_1:.1f})"
                )

    high_recent = sub_high.iloc[-10:]
    high_prior = sub_high.iloc[:-10]
    if not high_recent.dropna().empty and not high_prior.dropna().empty:
        max_idx_1 = high_recent.idxmax()
        max_idx_2 = high_prior.idxmax()
        rsi_high_1 = float(sub_rsi.loc[max_idx_1])
        rsi_high_2 = float(sub_rsi.loc[max_idx_2])
        if np.isfinite(rsi_high_1) and np.isfinite(rsi_high_2):
            price_high_1 = float(sub_high.loc[max_idx_1])
            price_high_2 = float(sub_high.loc[max_idx_2])
            if price_high_1 > price_high_2 and rsi_high_1 < rsi_high_2 and rsi_high_1 > 50:
                bearish_div = True
                details.append(
                    f"Bearish Divergence: Price Higher High ({price_high_2:.5f} -> {price_high_1:.5f}) with RSI Lower High ({rsi_high_2:.1f} -> {rsi_high_1:.1f})"
                )

    if bullish_div and not bearish_div:
        return {"divergence": "bullish", "strength": 0.8, "details": "; ".join(details)}
    elif bearish_div and not bullish_div:
        return {"divergence": "bearish", "strength": 0.8, "details": "; ".join(details)}
    elif bullish_div and bearish_div:
        return {"divergence": "mixed", "strength": 0.5, "details": "; ".join(details)}

    return {"divergence": "none", "strength": 0.0, "details": "No divergence detected across lookback window"}


def detect_macd_divergence(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    macd_line: Optional[pd.Series] = None,
    macd_hist: Optional[pd.Series] = None,
    lookback: int = 30,
) -> dict[str, Any]:
    """Detect regular and hidden MACD divergences (Line and Histogram)."""
    if macd_line is None:
        try:
            m_line, _, m_diff = compute_macd(close=close)
            macd_line = m_line
            if macd_hist is None:
                macd_hist = m_diff
        except (ValueError, TypeError, KeyError) as exc:
            return {"divergence": "none", "type": "none", "strength": 0.0, "details": f"MACD computation failed: {exc}"}

    if len(close) < 20 or len(macd_line) < 20:
        return {"divergence": "none", "type": "none", "strength": 0.0, "details": "Insufficient data"}

    sub_low = low.iloc[-lookback:]
    sub_high = high.iloc[-lookback:]
    sub_macd = macd_line.iloc[-lookback:]

    bullish_div = False
    bearish_div = False
    hidden_bull = False
    hidden_bear = False
    details = []

    low_recent = sub_low.iloc[-10:]
    low_prior = sub_low.iloc[:-10]
    if not low_recent.dropna().empty and not low_prior.dropna().empty:
        min_idx_1 = low_recent.idxmin()
        min_idx_2 = low_prior.idxmin()
        macd_low_1 = float(sub_macd.loc[min_idx_1])
        macd_low_2 = float(sub_macd.loc[min_idx_2])
        if np.isfinite(macd_low_1) and np.isfinite(macd_low_2):
            price_low_1 = float(sub_low.loc[min_idx_1])
            price_low_2 = float(sub_low.loc[min_idx_2])
            if price_low_1 < price_low_2 and macd_low_1 > macd_low_2:
                bullish_div = True
                details.append(
                    f"Regular Bullish MACD Divergence: Price Lower Low ({price_low_2:.5f} -> {price_low_1:.5f}) with MACD Higher Low ({macd_low_2:.5f} -> {macd_low_1:.5f})"
                )
            elif price_low_1 > price_low_2 and macd_low_1 < macd_low_2:
                hidden_bull = True
                details.append(
                    f"Hidden Bullish MACD Divergence: Price Higher Low ({price_low_2:.5f} -> {price_low_1:.5f}) with MACD Lower Low ({macd_low_2:.5f} -> {macd_low_1:.5f})"
                )

    high_recent = sub_high.iloc[-10:]
    high_prior = sub_high.iloc[:-10]
    if not high_recent.dropna().empty and not high_prior.dropna().empty:
        max_idx_1 = high_recent.idxmax()
        max_idx_2 = high_prior.idxmax()
        macd_high_1 = float(sub_macd.loc[max_idx_1])
        macd_high_2 = float(sub_macd.loc[max_idx_2])
        if np.isfinite(macd_high_1) and np.isfinite(macd_high_2):
            price_high_1 = float(sub_high.loc[max_idx_1])
            price_high_2 = float(sub_high.loc[max_idx_2])
            if price_high_1 > price_high_2 and macd_high_1 < macd_high_2:
                bearish_div = True
                details.append(
                    f"Regular Bearish MACD Divergence: Price Higher High ({price_high_2:.5f} -> {price_high_1:.5f}) with MACD Lower High ({macd_high_2:.5f} -> {macd_high_1:.5f})"
                )
            elif price_high_1 < price_high_2 and macd_high_1 > macd_high_2:
                hidden_bear = True
                details.append(
                    f"Hidden Bearish MACD Divergence: Price Lower High ({price_high_2:.5f} -> {price_high_1:.5f}) with MACD Higher High ({macd_high_2:.5f} -> {macd_high_1:.5f})"
                )

    if bullish_div:
        return {"divergence": "bullish", "type": "regular", "strength": 0.85, "details": "; ".join(details)}
    elif bearish_div:
        return {"divergence": "bearish", "type": "regular", "strength": 0.85, "details": "; ".join(details)}
    elif hidden_bull:
        return {"divergence": "bullish", "type": "hidden", "strength": 0.75, "details": "; ".join(details)}
    elif hidden_bear:
        return {"divergence": "bearish", "type": "hidden", "strength": 0.75, "details": "; ".join(details)}

    return {
        "divergence": "none",
        "type": "none",
        "strength": 0.0,
        "details": "No MACD divergence detected across lookback window",
    }


# ------------------------------------------------------------------
# Extended Vectorized Series Indicators (WMA, VWAP, Supertrend, Channels,
# Ichimoku Series, OBV, CVD)
# ------------------------------------------------------------------


def compute_wma(close: pd.Series, period: int = 20) -> pd.Series:
    """Computes Weighted Moving Average (WMA) for specified period."""
    if close is None or len(close) == 0:
        return pd.Series(dtype=float)
    p = max(2, min(500, int(period)))
    if len(close) < p:
        return pd.Series(np.nan, index=close.index, dtype=float)

    weights = np.arange(1, p + 1, dtype=float)
    w_sum = weights.sum()
    if w_sum <= 0:
        return pd.Series(np.nan, index=close.index, dtype=float)
    w = weights / w_sum

    res = close.astype(float).rolling(p).apply(lambda s: float(np.dot(s, w)), raw=True)
    return pd.Series(res, index=close.index, dtype=float)


def compute_vwap(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    volume: pd.Series,
    window: Optional[int] = None,
) -> pd.Series:
    """
    Computes Volume-Weighted Average Price (VWAP).
    Uses typical price (H+L+C)/3; falls back to typical price mean when cumulative volume <= 0.
    """
    if close is None or len(close) == 0:
        return pd.Series(dtype=float)

    h = high.astype(float) if high is not None else close.astype(float)
    l = low.astype(float) if low is not None else close.astype(float)
    c = close.astype(float)
    tp = (h + l + c) / 3.0

    vol = (
        volume.astype(float).fillna(0.0)
        if volume is not None and len(volume) == len(close)
        else pd.Series(0.0, index=close.index)
    )
    has_vol = bool((vol > 0).any())

    if window is not None and int(window) > 1:
        w = int(window)
        if has_vol:
            pv = tp * vol
            cum_pv = pd.Series(pv.rolling(w).sum())
            cum_vol = pd.Series(vol.rolling(w).sum())
            fallback_tp = pd.Series(tp.rolling(w).mean())
            vwap_arr = np.where(cum_vol > 1e-12, cum_pv / np.maximum(cum_vol, 1e-12), fallback_tp)
            return pd.Series(vwap_arr, index=close.index, dtype=float).fillna(tp)
        return pd.Series(tp.rolling(w).mean(), index=close.index, dtype=float).fillna(tp)

    if isinstance(close.index, pd.DatetimeIndex):
        date_labels = [str(ts)[:10] for ts in close.index]
        if len(set(date_labels)) > 1:
            dates = pd.Index(date_labels)
            if has_vol:
                pv = tp * vol
                cum_pv = pv.groupby(dates).cumsum()
                cum_vol = vol.groupby(dates).cumsum()
                fallback_tp = tp.groupby(dates).expanding().mean().reset_index(level=0, drop=True)
                vwap_arr = np.where(cum_vol > 1e-12, cum_pv / np.maximum(cum_vol, 1e-12), fallback_tp)
                return pd.Series(vwap_arr, index=close.index, dtype=float).fillna(tp)
            return pd.Series(
                tp.groupby(dates).expanding().mean().reset_index(level=0, drop=True),
                index=close.index,
                dtype=float,
            ).fillna(tp)

    if has_vol:
        pv = tp * vol
        cum_pv = pv.cumsum()
        cum_vol = vol.cumsum()
        fallback_tp = tp.expanding().mean()
        vwap_arr = np.where(cum_vol > 1e-12, cum_pv / np.maximum(cum_vol, 1e-12), fallback_tp)
        return pd.Series(vwap_arr, index=close.index, dtype=float).fillna(tp)
    return pd.Series(tp.expanding().mean(), index=close.index, dtype=float).fillna(tp)


def compute_supertrend(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 10,
    multiplier: float = 3.0,
) -> tuple[pd.Series, pd.Series]:
    """Computes Supertrend indicator and trend direction (1 bullish, -1 bearish)."""
    if close is None or len(close) == 0:
        return pd.Series(dtype=float), pd.Series(dtype=int)

    p = max(2, min(500, int(period)))
    mult = max(0.1, min(20.0, float(multiplier)))

    if len(close) < p:
        return pd.Series(np.nan, index=close.index, dtype=float), pd.Series(1, index=close.index, dtype=int)

    h_arr = high.to_numpy(dtype=float) if isinstance(high, pd.Series) else np.asarray(high, dtype=float)
    l_arr = low.to_numpy(dtype=float) if isinstance(low, pd.Series) else np.asarray(low, dtype=float)
    c_arr = close.to_numpy(dtype=float) if isinstance(close, pd.Series) else np.asarray(close, dtype=float)

    from monika.core.native.rust_bridge import supertrend_f64

    res = supertrend_f64(h_arr, l_arr, c_arr, period=p, multiplier=mult)
    if res is not None:
        idx = close.index if isinstance(close, pd.Series) else None
        return pd.Series(res[0], index=idx, dtype=float), pd.Series(res[1], index=idx, dtype=int)

    atr = compute_atr(high, low, close, period=p)
    hl2 = (high.astype(float) + low.astype(float)) / 2.0
    bu_arr = (hl2 + (mult * atr)).to_numpy()
    bl_arr = (hl2 - (mult * atr)).to_numpy()

    n = len(close)
    final_upper = np.zeros(n, dtype=float)
    final_lower = np.zeros(n, dtype=float)
    supertrend = np.zeros(n, dtype=float)
    direction = np.zeros(n, dtype=int)

    start_idx = p - 1
    final_upper[:start_idx] = np.nan
    final_lower[:start_idx] = np.nan
    supertrend[:start_idx] = np.nan
    direction[:start_idx] = 1

    final_upper[start_idx] = bu_arr[start_idx]
    final_lower[start_idx] = bl_arr[start_idx]
    if c_arr[start_idx] <= final_upper[start_idx]:
        supertrend[start_idx] = final_upper[start_idx]
        direction[start_idx] = -1
    else:
        supertrend[start_idx] = final_lower[start_idx]
        direction[start_idx] = 1

    for i in range(start_idx + 1, n):
        final_upper[i] = (
            bu_arr[i] if (bu_arr[i] < final_upper[i - 1] or c_arr[i - 1] > final_upper[i - 1]) else final_upper[i - 1]
        )
        final_lower[i] = (
            bl_arr[i] if (bl_arr[i] > final_lower[i - 1] or c_arr[i - 1] < final_lower[i - 1]) else final_lower[i - 1]
        )

        if supertrend[i - 1] == final_upper[i - 1]:
            if c_arr[i] <= final_upper[i]:
                supertrend[i] = final_upper[i]
                direction[i] = -1
            else:
                supertrend[i] = final_lower[i]
                direction[i] = 1
        else:
            if c_arr[i] >= final_lower[i]:
                supertrend[i] = final_lower[i]
                direction[i] = 1
            else:
                supertrend[i] = final_upper[i]
                direction[i] = -1

    return pd.Series(supertrend, index=close.index, dtype=float), pd.Series(direction, index=close.index, dtype=int)


def compute_keltner_channels(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    window: int = 20,
    window_atr: int = 10,
    multiplier: float = 2.0,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Computes Keltner Channels (upper, middle, lower) using canonical SMA-seeded EMA."""
    w = max(2, min(500, int(window)))
    w_atr = max(2, min(500, int(window_atr)))
    mult = max(0.1, min(20.0, float(multiplier)))

    ma_res = compute_moving_averages(close.astype(float), sma_periods=(), ema_periods=(w,))
    mid = ma_res.get(f"EMA_{w}", pd.Series(np.nan, index=close.index, dtype=float))
    atr = compute_atr(high, low, close, period=w_atr)
    upper = mid + (mult * atr)
    lower = mid - (mult * atr)
    return upper, mid, lower


def compute_donchian_channels(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    window: int = 20,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Computes Donchian Channels (upper, middle, lower) with Rust C-ABI acceleration."""
    w = max(2, min(500, int(window)))
    h_arr = high.to_numpy(dtype=float) if isinstance(high, pd.Series) else np.asarray(high, dtype=float)
    l_arr = low.to_numpy(dtype=float) if isinstance(low, pd.Series) else np.asarray(low, dtype=float)

    from monika.core.native.rust_bridge import donchian_f64

    res = donchian_f64(h_arr, l_arr, window=w)
    if res is not None:
        idx = close.index if isinstance(close, pd.Series) else None
        return (
            pd.Series(res[0], index=idx),
            pd.Series(res[1], index=idx),
            pd.Series(res[2], index=idx),
        )

    upper = pd.Series(high.astype(float).rolling(w).max(), index=close.index)
    lower = pd.Series(low.astype(float).rolling(w).min(), index=close.index)
    mid = (upper + lower) / 2.0
    return upper, mid, lower


def compute_ichimoku_series(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    tenkan_period: int = 9,
    kijun_period: int = 26,
    senkou_b_period: int = 52,
) -> dict[str, pd.Series]:
    """
    Computes strictly causal Ichimoku Kinko Hyo series:
    - senkou_span_a / senkou_span_b shifted +kijun_period (causal active cloud at bar t)
    - chikou_span kept strictly causal at current bar t (zero future look-ahead shift)
    """
    tk_p = max(2, min(500, int(tenkan_period)))
    kj_p = max(2, min(500, int(kijun_period)))
    sb_p = max(2, min(500, int(senkou_b_period)))

    h = high.astype(float)
    l = low.astype(float)
    c = close.astype(float)

    tenkan = (pd.Series(h.rolling(tk_p).max()) + pd.Series(l.rolling(tk_p).min())) / 2.0
    kijun = (pd.Series(h.rolling(kj_p).max()) + pd.Series(l.rolling(kj_p).min())) / 2.0
    senkou_a = pd.Series((tenkan + kijun) / 2.0).shift(kj_p)
    senkou_b = pd.Series((pd.Series(h.rolling(sb_p).max()) + pd.Series(l.rolling(sb_p).min())) / 2.0).shift(kj_p)

    return {
        "tenkan_sen": pd.Series(tenkan, index=close.index),
        "kijun_sen": pd.Series(kijun, index=close.index),
        "senkou_span_a": pd.Series(senkou_a, index=close.index),
        "senkou_span_b": pd.Series(senkou_b, index=close.index),
        "chikou_span": pd.Series(c, index=close.index),
    }


def compute_obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """Computes On-Balance Volume (OBV)."""
    if close is None or len(close) == 0:
        return pd.Series(dtype=float)
    if volume is None or len(volume) == 0 or not (volume > 0).any():
        return pd.Series(0.0, index=close.index, dtype=float)
    c_arr = close.to_numpy(dtype=float)
    v_arr = volume.to_numpy(dtype=float)
    diff = np.diff(c_arr, prepend=c_arr[0])
    dir_arr = np.where(diff > 0, 1.0, np.where(diff < 0, -1.0, 0.0))
    dir_arr[0] = 0.0
    obv_arr = np.cumsum(dir_arr * v_arr)
    return pd.Series(obv_arr, index=close.index, dtype=float).fillna(0.0)


def compute_cvd_series(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    volume: pd.Series,
) -> pd.Series:
    """Computes Cumulative Volume Delta (CVD) via intrabar Close Location Value (CLV)."""
    if close is None or len(close) == 0:
        return pd.Series(dtype=float)

    o = open_.astype(float) if open_ is not None else close.astype(float)
    h = high.astype(float) if high is not None else close.astype(float)
    l = low.astype(float) if low is not None else close.astype(float)
    c = close.astype(float)
    v = (
        volume.astype(float).fillna(0.0)
        if volume is not None and len(volume) == len(close)
        else pd.Series(0.0, index=close.index)
    )

    hl_diff = h - l
    delta = np.where(
        hl_diff > 1e-12,
        v * ((c - l) - (h - c)) / np.maximum(hl_diff, 1e-12),
        np.where(c >= o, v, -v),
    )
    return pd.Series(delta, index=close.index).cumsum()
