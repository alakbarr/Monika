# ==============================================================================
# File: application/services/workspace_chart/evaluator.py
# ==============================================================================

"""Chart workspace overlay and oscillator evaluator delegating 100% of math to SSOT classic.py."""

from __future__ import annotations

from typing import Any, Callable, Optional

import numpy as np
import pandas as pd

from monika.application.services.workspace_chart.presets import normalize_chart_workspace_config
from monika.application.services.workspace_chart.serializer import (
    _extract_unix_timestamps,
    pack_series,
    summarize_overall,
)
from monika.domain.indicators.classic import (
    compute_adx,
    compute_atr,
    compute_bollinger_bands,
    compute_cvd_series,
    compute_donchian_channels,
    compute_ichimoku_series,
    compute_keltner_channels,
    compute_lag1_autocorrelation,
    compute_macd,
    compute_moving_averages,
    compute_pivot_points,
    compute_rsi,
    compute_stochastic,
    compute_supertrend,
    compute_vwap,
    compute_wma,
    compute_yang_zhang_volatility,
)


def _slope_str(delta: Optional[float], eps: float = 1e-7) -> str:
    if delta is None:
        return "flat"
    return "rising" if delta > eps else ("falling" if delta < -eps else "flat")


def _last_and_prev(s: pd.Series) -> tuple[Optional[float], Optional[float]]:
    if s is None or len(s) == 0 or pd.isna(s.iloc[-1]):
        return None, None
    val = float(s.iloc[-1])
    if not np.isfinite(val):
        return None, None
    prev = float(s.iloc[-2]) if len(s) >= 2 and pd.notna(s.iloc[-2]) else val
    if not np.isfinite(prev):
        prev = val
    return val, prev


def evaluate_workspace_indicators(
    df: pd.DataFrame,
    workspace_config: Optional[dict[str, Any]] = None,
    max_bars: int = 250,
) -> dict[str, Any]:
    """Evaluate active workspace overlays and oscillators using SSOT indicators."""
    cfg = normalize_chart_workspace_config(workspace_config)
    empty_result: dict[str, Any] = {
        "workspace_config": cfg,
        "series": {},
        "pivot_points": None,
        "summary": {},
        "overall": summarize_overall({}),
        "declared_figures": {},
    }
    if df is None or len(df) == 0:
        return empty_result

    col_map: dict[str, str] = {}
    for col in df.columns:
        c_low = str(col).lower()
        if c_low in {"open", "high", "low", "close", "volume"}:
            col_map[col] = c_low
        elif c_low in {"vol", "tick_volume"}:
            col_map[col] = "volume"
    work_df = df.rename(columns=col_map)
    if any(req not in work_df.columns for req in ("open", "high", "low", "close")):
        return empty_result

    open_s = pd.Series(pd.to_numeric(work_df["open"], errors="coerce"), index=work_df.index)
    high_s = pd.Series(pd.to_numeric(work_df["high"], errors="coerce"), index=work_df.index)
    low_s = pd.Series(pd.to_numeric(work_df["low"], errors="coerce"), index=work_df.index)
    close_s = pd.Series(pd.to_numeric(work_df["close"], errors="coerce"), index=work_df.index)
    vol_s = (
        pd.Series(pd.to_numeric(work_df["volume"], errors="coerce"), index=work_df.index).fillna(0.0)
        if "volume" in work_df.columns
        else pd.Series(0.0, index=work_df.index)
    )

    timestamps = _extract_unix_timestamps(df)
    n_total = len(df)
    slice_len = min(n_total, max(1, max_bars))
    slice_start = n_total - slice_len
    target_idx = df.index[slice_start:]
    target_ts = timestamps[slice_start:]

    pack: Callable[[pd.Series], list[dict[str, Any]]] = lambda s: pack_series(
        s, n_total, slice_start, slice_len, target_idx, target_ts
    )

    series_dict: dict[str, list[dict[str, Any]]] = {}
    summary_dict: dict[str, dict[str, Any]] = {}
    figures_dict: dict[str, float] = {}
    last_close = float(close_s.iloc[-1]) if pd.notna(close_s.iloc[-1]) else 0.0
    figures_dict["CLOSE"] = round(last_close, 5)

    overlays = cfg.get("overlays", {})
    oscillators = cfg.get("oscillators", {})

    def _record_ma_group(ma_type: str, periods: list[int], map_dict: dict[str, pd.Series]) -> None:
        prefix = ma_type.upper()
        for p in periods:
            s = map_dict.get(f"{prefix}_{p}", pd.Series(np.nan, index=close_s.index, dtype=float))
            series_dict[f"{ma_type}_{p}"] = pack(s)
            val, prev_val = _last_and_prev(s)
            if val is not None:
                figures_dict[f"{prefix}_{p}"] = round(val, 5)
                delta = round(val - prev_val, 6) if prev_val is not None else None
                slope = _slope_str(delta)
                sig = "bullish" if last_close > val else ("bearish" if last_close < val else "neutral")
                summary_dict[f"{prefix}_{p}"] = {
                    "name": f"{prefix} {p}",
                    "category": "overlay",
                    "latest": round(val, 5),
                    "prev": round(prev_val, 5) if prev_val is not None else None,
                    "delta": delta,
                    "slope": slope,
                    "signal": sig,
                    "details": f"Price ({last_close:.5f}) {'above' if sig == 'bullish' else 'below'} {prefix}_{p} ({val:.5f}), slope is {slope}",
                }

    # 1-3. Moving Averages via canonical SSOT (SMA-seeded EMA / SMA / WMA)
    ema_cfg = overlays.get("ema", {})
    sma_cfg = overlays.get("sma", {})
    wma_cfg = overlays.get("wma", {})
    ema_periods = tuple(ema_cfg.get("periods", [20, 50, 200])) if ema_cfg.get("enabled") else ()
    sma_periods = tuple(sma_cfg.get("periods", [20, 50])) if sma_cfg.get("enabled") else ()
    if ema_periods or sma_periods:
        ma_map = compute_moving_averages(close_s, sma_periods=sma_periods, ema_periods=ema_periods)
        if ema_periods:
            _record_ma_group("ema", list(ema_periods), ma_map)
        if sma_periods:
            _record_ma_group("sma", list(sma_periods), ma_map)
    if wma_cfg.get("enabled", False):
        wma_periods = list(wma_cfg.get("periods", [20]))
        wma_map = {f"WMA_{p}": compute_wma(close_s, period=p) for p in wma_periods}
        _record_ma_group("wma", wma_periods, wma_map)

    # 4. Bollinger Bands
    bb_cfg = overlays.get("bollinger", {})
    if bb_cfg.get("enabled", False):
        bb_u, bb_m, bb_l, _, _ = compute_bollinger_bands(
            close_s, period=bb_cfg.get("period", 20), std_dev=bb_cfg.get("std_dev", 2.0)
        )
        series_dict["bb_upper"], series_dict["bb_mid"], series_dict["bb_lower"] = pack(bb_u), pack(bb_m), pack(bb_l)
        u_val, _ = _last_and_prev(bb_u)
        m_val, prev_m = _last_and_prev(bb_m)
        l_val, _ = _last_and_prev(bb_l)
        if u_val is not None and m_val is not None and l_val is not None:
            figures_dict["BB_UPPER"], figures_dict["BB_MID"], figures_dict["BB_LOWER"] = (
                round(u_val, 5),
                round(m_val, 5),
                round(l_val, 5),
            )
            delta = round(m_val - prev_m, 6) if prev_m is not None else None
            sig = "bullish" if last_close > m_val else ("bearish" if last_close < m_val else "neutral")
            summary_dict["Bollinger_Bands"] = {
                "name": "Bollinger Bands",
                "category": "overlay",
                "latest": {"upper": round(u_val, 5), "mid": round(m_val, 5), "lower": round(l_val, 5)},
                "prev": round(prev_m, 5) if prev_m is not None else None,
                "delta": delta,
                "slope": _slope_str(delta),
                "signal": sig,
                "details": f"Price ({last_close:.5f}) relative to Bollinger Mid ({m_val:.5f}) is {sig}",
            }

    # 5. Keltner Channels
    kc_cfg = overlays.get("keltner", {})
    if kc_cfg.get("enabled", False):
        kc_u, kc_m, kc_l = compute_keltner_channels(
            high_s,
            low_s,
            close_s,
            window=kc_cfg.get("window", 20),
            window_atr=kc_cfg.get("window_atr", 10),
            multiplier=kc_cfg.get("multiplier", 2.0),
        )
        series_dict["kc_upper"], series_dict["kc_mid"], series_dict["kc_lower"] = pack(kc_u), pack(kc_m), pack(kc_l)
        u_val, _ = _last_and_prev(kc_u)
        m_val, _ = _last_and_prev(kc_m)
        l_val, _ = _last_and_prev(kc_l)
        if u_val is not None and m_val is not None and l_val is not None:
            figures_dict["KC_UPPER"], figures_dict["KC_MID"], figures_dict["KC_LOWER"] = (
                round(u_val, 5),
                round(m_val, 5),
                round(l_val, 5),
            )
            sig = "bullish" if last_close > m_val else ("bearish" if last_close < m_val else "neutral")
            summary_dict["Keltner_Channels"] = {
                "name": "Keltner Channels",
                "category": "overlay",
                "latest": {"upper": round(u_val, 5), "mid": round(m_val, 5), "lower": round(l_val, 5)},
                "prev": None,
                "delta": None,
                "slope": "flat",
                "signal": sig,
                "details": f"Price ({last_close:.5f}) vs KC Mid ({m_val:.5f}) is {sig}",
            }

    # 6. Donchian Channels
    dc_cfg = overlays.get("donchian", {})
    if dc_cfg.get("enabled", False):
        dc_u, dc_m, dc_l = compute_donchian_channels(high_s, low_s, close_s, window=dc_cfg.get("window", 20))
        series_dict["dc_upper"], series_dict["dc_mid"], series_dict["dc_lower"] = pack(dc_u), pack(dc_m), pack(dc_l)
        u_val, _ = _last_and_prev(dc_u)
        m_val, _ = _last_and_prev(dc_m)
        l_val, _ = _last_and_prev(dc_l)
        if u_val is not None and m_val is not None and l_val is not None:
            figures_dict["DC_UPPER"], figures_dict["DC_MID"], figures_dict["DC_LOWER"] = (
                round(u_val, 5),
                round(m_val, 5),
                round(l_val, 5),
            )
            sig = "bullish" if last_close > m_val else ("bearish" if last_close < m_val else "neutral")
            summary_dict["Donchian_Channels"] = {
                "name": "Donchian Channels",
                "category": "overlay",
                "latest": {"upper": round(u_val, 5), "mid": round(m_val, 5), "lower": round(l_val, 5)},
                "prev": None,
                "delta": None,
                "slope": "flat",
                "signal": sig,
                "details": f"Price ({last_close:.5f}) vs DC Mid ({m_val:.5f}) is {sig}",
            }

    # 7. VWAP
    vwap_cfg = overlays.get("vwap", {})
    if vwap_cfg.get("enabled", False):
        vwap_s = compute_vwap(high_s, low_s, close_s, vol_s, window=vwap_cfg.get("window"))
        series_dict["vwap"] = pack(vwap_s)
        val, prev_val = _last_and_prev(vwap_s)
        if val is not None:
            figures_dict["VWAP"] = round(val, 5)
            delta = round(val - prev_val, 6) if prev_val is not None else None
            sig = "bullish" if last_close > val else ("bearish" if last_close < val else "neutral")
            summary_dict["VWAP"] = {
                "name": "VWAP",
                "category": "overlay",
                "latest": round(val, 5),
                "prev": round(prev_val, 5) if prev_val is not None else None,
                "delta": delta,
                "slope": _slope_str(delta),
                "signal": sig,
                "details": f"Price ({last_close:.5f}) {'above' if sig == 'bullish' else 'below'} VWAP ({val:.5f})",
            }

    # 8. Supertrend
    st_cfg = overlays.get("supertrend", {})
    if st_cfg.get("enabled", False):
        st_s, st_dir = compute_supertrend(
            high_s, low_s, close_s, period=st_cfg.get("period", 10), multiplier=st_cfg.get("multiplier", 3.0)
        )
        st_pts = []
        for t, idx in zip(target_ts, target_idx):
            v, d = st_s.get(idx), st_dir.get(idx)
            if v is not None and pd.notna(v) and np.isfinite(v):
                st_pts.append({"time": t, "value": round(float(v), 6), "direction": int(d) if d is not None else 1})
        series_dict["supertrend"] = st_pts
        val, _ = _last_and_prev(st_s)
        if val is not None:
            dir_val = int(st_dir.iloc[-1]) if pd.notna(st_dir.iloc[-1]) else 1
            figures_dict["SUPERTREND"] = round(val, 5)
            sig = "bullish" if dir_val == 1 else "bearish"
            summary_dict["Supertrend"] = {
                "name": "Supertrend",
                "category": "overlay",
                "latest": round(val, 5),
                "prev": None,
                "delta": None,
                "slope": "rising" if sig == "bullish" else "falling",
                "signal": sig,
                "details": f"Supertrend {sig} support/resistance at {val:.5f}",
            }

    # 9. Ichimoku
    ichi_cfg = overlays.get("ichimoku", {})
    if ichi_cfg.get("enabled", False):
        ichi_dict = compute_ichimoku_series(
            high_s,
            low_s,
            close_s,
            tenkan_period=ichi_cfg.get("tenkan", 9),
            kijun_period=ichi_cfg.get("kijun", 26),
            senkou_b_period=ichi_cfg.get("senkou_b", 52),
        )
        for k_out, k_in in (
            ("ichimoku_tenkan", "tenkan_sen"),
            ("ichimoku_kijun", "kijun_sen"),
            ("ichimoku_senkou_a", "senkou_span_a"),
            ("ichimoku_senkou_b", "senkou_span_b"),
        ):
            series_dict[k_out] = pack(ichi_dict[k_in])
        tk_v, _ = _last_and_prev(ichi_dict["tenkan_sen"])
        kj_v, _ = _last_and_prev(ichi_dict["kijun_sen"])
        sa_v, _ = _last_and_prev(ichi_dict["senkou_span_a"])
        sb_v, _ = _last_and_prev(ichi_dict["senkou_span_b"])
        for fig_k, fig_v in (
            ("ICHIMOKU_TENKAN", tk_v),
            ("ICHIMOKU_KIJUN", kj_v),
            ("ICHIMOKU_SENKOU_A", sa_v),
            ("ICHIMOKU_SENKOU_B", sb_v),
        ):
            if fig_v is not None:
                figures_dict[fig_k] = round(fig_v, 5)
        sig = "neutral"
        if sa_v is not None and sb_v is not None:
            sig = (
                "bullish"
                if last_close > max(sa_v, sb_v)
                else ("bearish" if last_close < min(sa_v, sb_v) else "neutral")
            )
        summary_dict["Ichimoku"] = {
            "name": "Ichimoku",
            "category": "overlay",
            "latest": {"tenkan": tk_v, "kijun": kj_v, "senkou_a": sa_v, "senkou_b": sb_v},
            "prev": None,
            "delta": None,
            "slope": "flat",
            "signal": sig,
            "details": f"Price vs Cloud: {sig}, TK Cross: {'bullish' if (tk_v and kj_v and tk_v > kj_v) else 'bearish'}",
        }

    # 10. Pivot Points
    pp_cfg = overlays.get("pivot_points", {})
    pivot_dict: Optional[dict[str, Any]] = None
    if pp_cfg.get("enabled", False):
        bar = work_df.iloc[-2] if len(work_df) >= 2 else work_df.iloc[-1]
        pivot_dict = compute_pivot_points(
            float(bar["high"]), float(bar["low"]), float(bar["close"]), method=pp_cfg.get("method", "classic")
        )
        if "pivot" in pivot_dict:
            figures_dict["PIVOT"] = round(float(pivot_dict["pivot"]), 5)
            for k in ("r1", "r2", "r3", "s1", "s2", "s3"):
                if k in pivot_dict:
                    figures_dict[f"PIVOT_{k.upper()}"] = round(float(pivot_dict[k]), 5)

    # 11. Oscillators: Volume
    vol_cfg = oscillators.get("volume", {})
    if vol_cfg.get("enabled", False):
        vol_pts: list[dict[str, Any]] = []
        for t, idx in zip(target_ts, target_idx):
            v_raw = vol_s.loc[idx]
            if pd.notna(v_raw):
                c_raw = close_s.loc[idx]
                o_raw = open_s.loc[idx]
                is_bull = bool(float(c_raw) >= float(o_raw)) if (pd.notna(c_raw) and pd.notna(o_raw)) else True
                vol_pts.append({"time": t, "value": round(float(v_raw), 2), "bullish": is_bull})
        series_dict["volume"] = vol_pts
        series_dict["volume_ma"] = pack(
            pd.Series(vol_s.rolling(vol_cfg.get("ma_period", 20)).mean(), index=vol_s.index)
        )

    # 12. Oscillators: RSI
    rsi_cfg = oscillators.get("rsi", {})
    if rsi_cfg.get("enabled", False):
        p = rsi_cfg.get("period", 14)
        rsi_s = compute_rsi(close_s, period=p)
        series_dict["rsi"] = pack(rsi_s)
        val, prev_val = _last_and_prev(rsi_s)
        if val is not None:
            figures_dict[f"RSI_{p}"] = round(val, 2)
            delta = round(val - prev_val, 2) if prev_val is not None else None
            ob, os_ = float(rsi_cfg.get("overbought", 70.0)), float(rsi_cfg.get("oversold", 30.0))
            regime = "Overbought" if val >= ob else ("Oversold" if val <= os_ else "Neutral")
            sig = "bullish" if val > 50.0 else ("bearish" if val < 50.0 else "neutral")
            summary_dict[f"RSI_{p}"] = {
                "name": f"RSI {p}",
                "category": "oscillator",
                "latest": round(val, 2),
                "prev": round(prev_val, 2) if prev_val is not None else None,
                "delta": delta,
                "slope": _slope_str(delta, eps=0.05),
                "signal": sig,
                "details": f"RSI_{p} at {val:.1f} ({regime}), slope is {_slope_str(delta, eps=0.05)}",
            }

    # 13. Oscillators: MACD
    macd_cfg = oscillators.get("macd", {})
    if macd_cfg.get("enabled", False):
        m_line, m_sig, m_hist = compute_macd(
            close_s, fast=macd_cfg.get("fast", 12), slow=macd_cfg.get("slow", 26), signal=macd_cfg.get("signal", 9)
        )
        series_dict["macd_line"], series_dict["macd_signal"], series_dict["macd_hist"] = (
            pack(m_line),
            pack(m_sig),
            pack(m_hist),
        )
        l_val, _ = _last_and_prev(m_line)
        s_val, _ = _last_and_prev(m_sig)
        h_val, prev_h = _last_and_prev(m_hist)
        if l_val is not None and s_val is not None and h_val is not None:
            figures_dict["MACD_LINE"], figures_dict["MACD_SIGNAL"], figures_dict["MACD_HIST"] = (
                round(l_val, 5),
                round(s_val, 5),
                round(h_val, 5),
            )
            delta = round(h_val - prev_h, 6) if prev_h is not None else None
            sig = "bullish" if h_val > 0 else ("bearish" if h_val < 0 else "neutral")
            summary_dict["MACD"] = {
                "name": "MACD",
                "category": "oscillator",
                "latest": {"macd": round(l_val, 5), "signal": round(s_val, 5), "histogram": round(h_val, 5)},
                "prev": round(prev_h, 5) if prev_h is not None else None,
                "delta": delta,
                "slope": _slope_str(delta),
                "signal": sig,
                "details": f"Histogram {h_val:.5f} ({sig}), slope {_slope_str(delta)}",
            }

    # 14. Oscillators: Stochastic
    stoch_cfg = oscillators.get("stochastic", {})
    if stoch_cfg.get("enabled", False):
        st_k, st_d = compute_stochastic(
            high_s, low_s, close_s, k_period=stoch_cfg.get("k_period", 14), d_period=stoch_cfg.get("d_period", 3)
        )
        series_dict["stoch_k"], series_dict["stoch_d"] = pack(st_k), pack(st_d)
        k_val, _ = _last_and_prev(st_k)
        d_val, _ = _last_and_prev(st_d)
        if k_val is not None and d_val is not None:
            figures_dict["STOCH_K"], figures_dict["STOCH_D"] = round(k_val, 2), round(d_val, 2)
            sig = "bullish" if k_val > d_val else ("bearish" if k_val < d_val else "neutral")
            summary_dict["Stochastic"] = {
                "name": "Stochastic",
                "category": "oscillator",
                "latest": {"k": round(k_val, 2), "d": round(d_val, 2)},
                "prev": None,
                "delta": None,
                "slope": "flat",
                "signal": sig,
                "details": f"%K ({k_val:.1f}) vs %D ({d_val:.1f}) is {sig}",
            }

    # 15. Oscillators: ADX
    adx_cfg = oscillators.get("adx", {})
    if adx_cfg.get("enabled", False):
        p = adx_cfg.get("period", 14)
        adx_v, p_di, m_di = compute_adx(high_s, low_s, close_s, period=p)
        series_dict["adx"], series_dict["plus_di"], series_dict["minus_di"] = pack(adx_v), pack(p_di), pack(m_di)
        val, _ = _last_and_prev(adx_v)
        pos, _ = _last_and_prev(p_di)
        neg, _ = _last_and_prev(m_di)
        if val is not None and pos is not None and neg is not None:
            figures_dict[f"ADX_{p}"], figures_dict["PLUS_DI"], figures_dict["MINUS_DI"] = (
                round(val, 2),
                round(pos, 2),
                round(neg, 2),
            )
            sig = ("bullish" if pos > neg else "bearish") if val >= 25.0 else "neutral"
            details = (
                f"Strong trend (ADX {val:.1f}), +DI ({pos:.1f}) vs -DI ({neg:.1f})"
                if val >= 25.0
                else f"Rangebound / non-trending (ADX {val:.1f})"
            )
            summary_dict[f"ADX_{p}"] = {
                "name": f"ADX {p}",
                "category": "oscillator",
                "latest": {"adx": round(val, 2), "plus_di": round(pos, 2), "minus_di": round(neg, 2)},
                "prev": None,
                "delta": None,
                "slope": "flat",
                "signal": sig,
                "details": details,
            }

    # 16. Oscillators: ATR
    atr_cfg = oscillators.get("atr", {})
    if atr_cfg.get("enabled", False):
        p = atr_cfg.get("period", 14)
        atr_s = compute_atr(high_s, low_s, close_s, period=p)
        series_dict["atr"] = pack(atr_s)
        val, prev_val = _last_and_prev(atr_s)
        if val is not None:
            figures_dict[f"ATR_{p}"] = round(val, 5)
            delta = round(val - prev_val, 6) if prev_val is not None else None
            summary_dict[f"ATR_{p}"] = {
                "name": f"ATR {p}",
                "category": "oscillator",
                "latest": round(val, 5),
                "prev": round(prev_val, 5) if prev_val is not None else None,
                "delta": delta,
                "slope": _slope_str(delta),
                "signal": "neutral",
                "details": f"ATR_{p} volatility {val:.5f}, slope is {_slope_str(delta)}",
            }

    # 17. Oscillators: CVD / Volatility
    cvd_cfg = oscillators.get("cvd_volatility", {})
    if cvd_cfg.get("enabled", False):
        w = cvd_cfg.get("window", 20)
        cvd_s = compute_cvd_series(open_s, high_s, low_s, close_s, vol_s)
        yz_s = compute_yang_zhang_volatility(work_df, window=w)
        ac1_s = compute_lag1_autocorrelation(close_s, window=w)
        series_dict["cvd"], series_dict["yz_vol"], series_dict["ac1"] = pack(cvd_s), pack(yz_s), pack(ac1_s)
        cvd_val, prev_cvd = _last_and_prev(cvd_s)
        yz_val, _ = _last_and_prev(yz_s)
        ac1_val, _ = _last_and_prev(ac1_s)
        if cvd_val is not None:
            figures_dict["CVD"] = round(cvd_val, 2)
            delta = round(cvd_val - prev_cvd, 2) if prev_cvd is not None else None
            sig = (
                "bullish"
                if (delta is not None and delta > 0)
                else ("bearish" if (delta is not None and delta < 0) else "neutral")
            )
            summary_dict["CVD"] = {
                "name": "CVD",
                "category": "oscillator",
                "latest": round(cvd_val, 2),
                "prev": round(prev_cvd, 2) if prev_cvd is not None else None,
                "delta": delta,
                "slope": "rising" if (delta is not None and delta > 0) else "falling",
                "signal": sig,
                "details": f"CVD Net Delta: {cvd_val:.1f} (bar delta {delta})",
            }
        if yz_val is not None:
            figures_dict["YANG_ZHANG_VOL"] = round(yz_val, 6)
        if ac1_val is not None:
            figures_dict["AC1"] = round(ac1_val, 4)

    return {
        "workspace_config": cfg,
        "series": series_dict,
        "pivot_points": pivot_dict,
        "summary": summary_dict,
        "overall": summarize_overall(summary_dict),
        "declared_figures": figures_dict,
    }
