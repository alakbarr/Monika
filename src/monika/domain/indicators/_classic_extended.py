"""Extended divergence and vectorized series indicators (WMA, VWAP, Supertrend, Channels, Ichimoku, OBV, CVD)."""

from __future__ import annotations

from typing import Any, Optional

import numpy as np
import pandas as pd

from monika.core.native.rust_bridge import keltner_channels_f64, wma_f64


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

    c_arr = (
        close.to_numpy(dtype=np.float64, copy=False)
        if isinstance(close, pd.Series)
        else np.asarray(close, dtype=np.float64)
    )
    fast = wma_f64(c_arr, p)
    if fast is not None:
        return pd.Series(fast, index=close.index, dtype=float)

    weights = np.arange(1, p + 1, dtype=float)
    w = weights / weights.sum()

    win_view = np.lib.stride_tricks.sliding_window_view(c_arr, p)
    res = np.empty(len(c_arr), dtype=np.float64)
    res[: p - 1] = np.nan
    res[p - 1 :] = win_view @ w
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

    if isinstance(close.index, pd.DatetimeIndex) and not close.index.hasnans:
        dt_s = pd.Series(close.index)
        day_codes = (
            dt_s.dt.year.to_numpy(dtype=np.int64) * 10000
            + dt_s.dt.month.to_numpy(dtype=np.int64) * 100
            + dt_s.dt.day.to_numpy(dtype=np.int64)
        )
        n_rows = len(day_codes)
        day_changed = np.empty(n_rows, dtype=bool)
        day_changed[0] = True
        day_changed[1:] = day_codes[1:] != day_codes[:-1]
        starts = np.flatnonzero(day_changed)
        if len(starts) > 1:
            tp_arr = tp.to_numpy(dtype=np.float64, copy=False)
            if close.index.is_monotonic_increasing and not bool(np.isnan(tp_arr).any()):
                lengths = np.diff(np.append(starts, n_rows))
                seg_starts = np.repeat(starts, lengths)
                c_tp = np.cumsum(tp_arr)
                tp_off = np.where(seg_starts > 0, c_tp[seg_starts - 1], 0.0)
                seg_counts = np.arange(1, n_rows + 1, dtype=np.float64) - seg_starts
                fallback_tp = (c_tp - tp_off) / seg_counts
                if has_vol:
                    vol_arr = vol.to_numpy(dtype=np.float64, copy=False)
                    c_pv = np.cumsum(tp_arr * vol_arr)
                    c_vol = np.cumsum(vol_arr)
                    cum_pv = c_pv - np.where(seg_starts > 0, c_pv[seg_starts - 1], 0.0)
                    cum_vol = c_vol - np.where(seg_starts > 0, c_vol[seg_starts - 1], 0.0)
                    vwap_arr = np.where(cum_vol > 1e-12, cum_pv / np.maximum(cum_vol, 1e-12), fallback_tp)
                    return pd.Series(vwap_arr, index=close.index, dtype=float)
                return pd.Series(fallback_tp, index=close.index, dtype=float)
            dates = pd.Index(day_codes)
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

    h_arr = (
        high.to_numpy(dtype=np.float64, copy=False)
        if isinstance(high, pd.Series)
        else np.asarray(high, dtype=np.float64)
    )
    l_arr = (
        low.to_numpy(dtype=np.float64, copy=False) if isinstance(low, pd.Series) else np.asarray(low, dtype=np.float64)
    )
    c_arr = (
        close.to_numpy(dtype=np.float64, copy=False)
        if isinstance(close, pd.Series)
        else np.asarray(close, dtype=np.float64)
    )
    fast = keltner_channels_f64(h_arr, l_arr, c_arr, window=w, window_atr=w_atr, multiplier=mult)
    if fast is not None:
        upper_arr, mid_arr, lower_arr = fast
        idx = close.index
        return (
            pd.Series(upper_arr, index=idx, dtype=float),
            pd.Series(mid_arr, index=idx, dtype=float),
            pd.Series(lower_arr, index=idx, dtype=float),
        )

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


from monika.domain.indicators._classic_core import (
    compute_atr,
    compute_macd,
    compute_moving_averages,
    compute_rsi,
)
