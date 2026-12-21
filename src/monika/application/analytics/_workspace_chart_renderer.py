"""
Multi-panel workspace candlestick, SMC, volume profile, and TimesFM cone renderer.
Extracted from chart_generator.py to keep each module below 680 physical lines.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import io
from typing import Any, Optional

import numpy as np
import pandas as pd

from monika.application.services.workspace_chart import normalize_chart_workspace_config
from monika.core.paths import get_data_dir
from monika.domain.indicators.technical import (
    compute_adx,
    compute_atr,
    compute_bollinger_bands,
    compute_cvd_series,
    compute_donchian_channels,
    compute_ichimoku_series,
    compute_keltner_channels,
    compute_lag1_autocorrelation,
    compute_macd,
    compute_pivot_points,
    compute_rsi,
    compute_stochastic,
    compute_supertrend,
    compute_vwap,
    compute_wma,
    compute_yang_zhang_volatility,
)


def _get_dark_style() -> Any:
    cached = globals().get("DARK_STYLE")
    if cached is not None:
        return cached
    import matplotlib

    matplotlib.use("Agg")
    import mplfinance as mpf

    style = mpf.make_mpf_style(
        base_mpf_style="nightclouds",
        rc={
            "font.size": 8,
            "axes.titlesize": 10,
            "axes.labelsize": 8,
            "xtick.labelsize": 7,
            "ytick.labelsize": 7,
            "figure.facecolor": "#131722",
            "axes.facecolor": "#131722",
        },
    )
    globals()["DARK_STYLE"] = style
    return style


def __getattr__(name: str) -> Any:
    if name == "DARK_STYLE":
        return _get_dark_style()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def generate_configured_workspace_chart(
    ohlcv_rows: list[dict] | pd.DataFrame | None,
    symbol: str,
    timeframe: str = "H4",
    workspace_config: Optional[dict[str, Any]] = None,
    fvg_zones: Optional[list[dict]] = None,
    order_blocks: Optional[list[dict]] = None,
    structure_breaks: Optional[list[dict]] = None,
    volume_profile: Optional[dict] = None,
    timesfm_cone: Optional[dict] = None,
    drawings: Optional[list[dict[str, Any]]] = None,
    hd_profile: bool = False,
    save_to_disk: bool = False,
) -> tuple[io.BytesIO, Optional[str]]:
    """
    Renders dark-theme multi-panel chart configured by canonical workspace presets.
    Overlays: EMA, SMA, WMA, Bollinger, Keltner, Donchian, VWAP, Supertrend, Ichimoku,
              Pivot Points, Order Blocks, FVGs, Structure Breaks, Volume Profile, TimesFM Cone.
    Oscillators: Dedicated subpanels for Volume, RSI, MACD, Stochastic, ADX, ATR, CVD / Volatility.
    """
    if ohlcv_rows is None or len(ohlcv_rows) < 2:
        count = len(ohlcv_rows) if ohlcv_rows is not None else 0
        raise ValueError(f"Insufficient OHLCV data for {symbol} ({count} candles)")

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.patches as patches
    import matplotlib.pyplot as plt
    import mplfinance as mpf

    dark_style = _get_dark_style()

    df = pd.DataFrame(ohlcv_rows)
    col_map: dict[str, str] = {}
    for col in df.columns:
        c_low = str(col).lower()
        if c_low in ["timestamp", "time", "date"]:
            col_map[col] = "Date"
        elif c_low == "open":
            col_map[col] = "Open"
        elif c_low == "high":
            col_map[col] = "High"
        elif c_low == "low":
            col_map[col] = "Low"
        elif c_low == "close":
            col_map[col] = "Close"
        elif c_low in ["volume", "tick_volume", "vol"]:
            col_map[col] = "Volume"

    df.rename(columns=col_map, inplace=True)
    if "Date" in df.columns:
        df["Date"] = pd.to_datetime(df["Date"])
        df.set_index("Date", inplace=True)
    elif not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.date_range(end=pd.Timestamp.now(tz="UTC"), periods=len(df), freq="h")

    for req_col in ["Open", "High", "Low", "Close"]:
        if req_col not in df.columns:
            raise ValueError(f"Missing required OHLC column '{req_col}' in dataset")
        df[req_col] = pd.to_numeric(df[req_col], errors="coerce")

    if "Volume" not in df.columns:
        vol_s = pd.Series(0.0, index=df.index, dtype=float)
    else:
        vol_s = pd.Series(pd.to_numeric(df["Volume"], errors="coerce"), index=df.index, dtype=float).fillna(0.0)
    df["Volume"] = vol_s

    open_s = pd.Series(df["Open"], index=df.index, dtype=float)
    high_s = pd.Series(df["High"], index=df.index, dtype=float)
    low_s = pd.Series(df["Low"], index=df.index, dtype=float)
    close_s = pd.Series(df["Close"], index=df.index, dtype=float)

    cfg = normalize_chart_workspace_config(workspace_config)
    overlays = cfg.get("overlays", {})
    oscillators = cfg.get("oscillators", {})

    add_plots: list[Any] = []

    ema_cfg = overlays.get("ema", {})
    if ema_cfg.get("enabled", False):
        ema_colors = ["#00e5ff", "#ffeb3b", "#ff9800", "#e040fb", "#76ff03", "#ff5252"]
        periods = ema_cfg.get("periods", [20, 50, 200])
        for idx, p in enumerate(periods):
            if len(df) >= p:
                ema_s = close_s.ewm(span=p, adjust=False).mean()
                color = ema_colors[idx % len(ema_colors)]
                add_plots.append(mpf.make_addplot(ema_s, panel=0, color=color, width=1.0))

    sma_cfg = overlays.get("sma", {})
    if sma_cfg.get("enabled", False):
        sma_colors = ["#80d8ff", "#ffff8d", "#ffcc80"]
        periods = sma_cfg.get("periods", [20, 50])
        for idx, p in enumerate(periods):
            if len(df) >= p:
                sma_s = close_s.rolling(window=p).mean()
                color = sma_colors[idx % len(sma_colors)]
                add_plots.append(mpf.make_addplot(sma_s, panel=0, color=color, width=1.0, linestyle="--"))

    wma_cfg = overlays.get("wma", {})
    if wma_cfg.get("enabled", False):
        periods = wma_cfg.get("periods", [20])
        for p in periods:
            if len(df) >= p:
                wma_s = compute_wma(close_s, period=p)
                add_plots.append(mpf.make_addplot(wma_s, panel=0, color="#b388ff", width=1.0))

    bb_cfg = overlays.get("bollinger", {})
    if bb_cfg.get("enabled", False):
        p = bb_cfg.get("period", 20)
        dev = bb_cfg.get("std_dev", 2.0)
        if len(df) >= p:
            bb_u, bb_m, bb_l, _, _ = compute_bollinger_bands(close_s, period=p, std_dev=dev)
            add_plots.append(mpf.make_addplot(bb_u, panel=0, color="#787b86", linestyle="--", width=0.8))
            add_plots.append(mpf.make_addplot(bb_m, panel=0, color="#ff9800", linestyle="-", width=0.8))
            add_plots.append(mpf.make_addplot(bb_l, panel=0, color="#787b86", linestyle="--", width=0.8))

    kc_cfg = overlays.get("keltner", {})
    if kc_cfg.get("enabled", False):
        w = kc_cfg.get("window", 20)
        w_atr = kc_cfg.get("window_atr", 10)
        mult = kc_cfg.get("multiplier", 2.0)
        if len(df) >= max(w, w_atr):
            kc_u, kc_m, kc_l = compute_keltner_channels(
                high_s, low_s, close_s, window=w, window_atr=w_atr, multiplier=mult
            )
            add_plots.append(mpf.make_addplot(kc_u, panel=0, color="#29b6f6", linestyle="--", width=0.8))
            add_plots.append(mpf.make_addplot(kc_m, panel=0, color="#0288d1", linestyle="-", width=0.8))
            add_plots.append(mpf.make_addplot(kc_l, panel=0, color="#29b6f6", linestyle="--", width=0.8))

    dc_cfg = overlays.get("donchian", {})
    if dc_cfg.get("enabled", False):
        w = dc_cfg.get("window", 20)
        if len(df) >= w:
            dc_u, dc_m, dc_l = compute_donchian_channels(high_s, low_s, close_s, window=w)
            add_plots.append(mpf.make_addplot(dc_u, panel=0, color="#ab47bc", linestyle=":", width=0.8))
            add_plots.append(mpf.make_addplot(dc_m, panel=0, color="#7b1fa2", linestyle="-", width=0.8))
            add_plots.append(mpf.make_addplot(dc_l, panel=0, color="#ab47bc", linestyle=":", width=0.8))

    vwap_cfg = overlays.get("vwap", {})
    if vwap_cfg.get("enabled", False):
        vwap_s = compute_vwap(high_s, low_s, close_s, vol_s, window=vwap_cfg.get("window"))
        add_plots.append(mpf.make_addplot(vwap_s, panel=0, color="#ff4081", linestyle="-", width=1.2))

    st_cfg = overlays.get("supertrend", {})
    if st_cfg.get("enabled", False):
        p = st_cfg.get("period", 10)
        mult = st_cfg.get("multiplier", 3.0)
        if len(df) >= p:
            st_s, st_dir = compute_supertrend(high_s, low_s, close_s, period=p, multiplier=mult)
            st_bull = pd.Series(np.where(st_dir == 1, st_s, np.nan), index=df.index)
            st_bear = pd.Series(np.where(st_dir == -1, st_s, np.nan), index=df.index)
            add_plots.append(mpf.make_addplot(st_bull, panel=0, color="#00e676", width=1.3))
            add_plots.append(mpf.make_addplot(st_bear, panel=0, color="#ff1744", width=1.3))

    ichi_cfg = overlays.get("ichimoku", {})
    if ichi_cfg.get("enabled", False):
        tk = ichi_cfg.get("tenkan", 9)
        kj = ichi_cfg.get("kijun", 26)
        sb = ichi_cfg.get("senkou_b", 52)
        if len(df) >= max(tk, kj):
            ichi = compute_ichimoku_series(
                high_s, low_s, close_s, tenkan_period=tk, kijun_period=kj, senkou_b_period=sb
            )
            add_plots.append(mpf.make_addplot(ichi["tenkan_sen"], panel=0, color="#00bcd4", width=0.8))
            add_plots.append(mpf.make_addplot(ichi["kijun_sen"], panel=0, color="#e91e63", width=0.8))
            if len(df) >= sb:
                add_plots.append(
                    mpf.make_addplot(ichi["senkou_span_a"], panel=0, color="#4caf50", linestyle="--", width=0.7)
                )
                add_plots.append(
                    mpf.make_addplot(ichi["senkou_span_b"], panel=0, color="#f44336", linestyle="--", width=0.7)
                )

    curr_panel = 1

    vol_cfg = oscillators.get("volume", {})
    if vol_cfg.get("enabled", False):
        p_vol = curr_panel
        curr_panel += 1
        vol_colors = ["#00e676" if c >= o else "#ff1744" for c, o in zip(close_s, open_s)]
        add_plots.append(mpf.make_addplot(vol_s, type="bar", panel=p_vol, color=vol_colors, width=0.8, ylabel="Vol"))
        ma_p = vol_cfg.get("ma_period", 20)
        if len(df) >= ma_p:
            vol_ma = pd.Series(vol_s.rolling(ma_p).mean(), index=df.index)
            add_plots.append(mpf.make_addplot(vol_ma, panel=p_vol, color="#ffeb3b", width=0.9))

    rsi_cfg = oscillators.get("rsi", {})
    if rsi_cfg.get("enabled", False):
        p = rsi_cfg.get("period", 14)
        if len(df) >= p:
            p_rsi = curr_panel
            curr_panel += 1
            rsi_s = compute_rsi(close_s, period=p)
            add_plots.append(mpf.make_addplot(rsi_s, panel=p_rsi, color="#ab47bc", width=1.1, ylabel="RSI"))
            ob = float(rsi_cfg.get("overbought", 70.0))
            os_ = float(rsi_cfg.get("oversold", 30.0))
            add_plots.append(
                mpf.make_addplot(pd.Series(ob, index=df.index), panel=p_rsi, color="#ef5350", linestyle="--", width=0.7)
            )
            add_plots.append(
                mpf.make_addplot(
                    pd.Series(os_, index=df.index), panel=p_rsi, color="#26a69a", linestyle="--", width=0.7
                )
            )

    macd_cfg = oscillators.get("macd", {})
    if macd_cfg.get("enabled", False):
        fast = macd_cfg.get("fast", 12)
        slow = macd_cfg.get("slow", 26)
        sig = macd_cfg.get("signal", 9)
        if len(df) >= slow:
            p_macd = curr_panel
            curr_panel += 1
            m_line, m_sig, m_hist = compute_macd(close_s, fast=fast, slow=slow, signal=sig)
            add_plots.append(mpf.make_addplot(m_line, panel=p_macd, color="#29b6f6", width=1.0, ylabel="MACD"))
            add_plots.append(mpf.make_addplot(m_sig, panel=p_macd, color="#ff9800", width=0.9))
            m_hist_s = pd.Series(m_hist, dtype=float).fillna(0.0)
            hist_colors = ["#00e676" if v >= 0 else "#ff1744" for v in m_hist_s]
            add_plots.append(mpf.make_addplot(m_hist_s, type="bar", panel=p_macd, color=hist_colors, width=0.6))

    stoch_cfg = oscillators.get("stochastic", {})
    if stoch_cfg.get("enabled", False):
        k_p = stoch_cfg.get("k_period", 14)
        d_p = stoch_cfg.get("d_period", 3)
        if len(df) >= k_p:
            p_stoch = curr_panel
            curr_panel += 1
            stoch_k, stoch_d = compute_stochastic(high_s, low_s, close_s, k_period=k_p, d_period=d_p)
            add_plots.append(mpf.make_addplot(stoch_k, panel=p_stoch, color="#29b6f6", width=1.0, ylabel="Stoch"))
            add_plots.append(mpf.make_addplot(stoch_d, panel=p_stoch, color="#ff7043", width=0.9))
            add_plots.append(
                mpf.make_addplot(
                    pd.Series(80.0, index=df.index), panel=p_stoch, color="#787b86", linestyle=":", width=0.6
                )
            )
            add_plots.append(
                mpf.make_addplot(
                    pd.Series(20.0, index=df.index), panel=p_stoch, color="#787b86", linestyle=":", width=0.6
                )
            )

    adx_cfg = oscillators.get("adx", {})
    if adx_cfg.get("enabled", False):
        p = adx_cfg.get("period", 14)
        if len(df) >= p:
            p_adx = curr_panel
            curr_panel += 1
            adx_v, p_di, m_di = compute_adx(high_s, low_s, close_s, period=p)
            add_plots.append(mpf.make_addplot(adx_v, panel=p_adx, color="#ffd54f", width=1.1, ylabel="ADX"))
            add_plots.append(mpf.make_addplot(p_di, panel=p_adx, color="#00e676", linestyle="--", width=0.8))
            add_plots.append(mpf.make_addplot(m_di, panel=p_adx, color="#ff1744", linestyle="--", width=0.8))
            add_plots.append(
                mpf.make_addplot(
                    pd.Series(25.0, index=df.index), panel=p_adx, color="#787b86", linestyle=":", width=0.6
                )
            )

    atr_cfg = oscillators.get("atr", {})
    if atr_cfg.get("enabled", False):
        p = atr_cfg.get("period", 14)
        if len(df) >= p:
            p_atr = curr_panel
            curr_panel += 1
            atr_s = compute_atr(high_s, low_s, close_s, period=p)
            add_plots.append(mpf.make_addplot(atr_s, panel=p_atr, color="#26c6da", width=1.0, ylabel="ATR"))

    cvd_cfg = oscillators.get("cvd_volatility", {})
    if cvd_cfg.get("enabled", False):
        p_cvd = curr_panel
        curr_panel += 1
        mode = cvd_cfg.get("mode", "cvd")
        w = cvd_cfg.get("window", 20)
        if mode in ("yz_vol", "yang_zhang"):
            yz_df = df.rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close"})
            yz_s = compute_yang_zhang_volatility(yz_df, window=w)
            add_plots.append(mpf.make_addplot(yz_s, panel=p_cvd, color="#ab47bc", width=1.0, ylabel="YZ Vol"))
        elif mode == "ac1":
            ac1_s = compute_lag1_autocorrelation(close_s, window=w)
            add_plots.append(mpf.make_addplot(ac1_s, panel=p_cvd, color="#26a69a", width=1.0, ylabel="AC1"))
        else:
            cvd_s = compute_cvd_series(open_s, high_s, low_s, close_s, vol_s)
            add_plots.append(mpf.make_addplot(cvd_s, panel=p_cvd, color="#ffb74d", width=1.0, ylabel="CVD"))

    num_subpanels = curr_panel - 1
    if num_subpanels > 0:
        panel_ratios = (4.0, *([1.2] * num_subpanels))
        fig_h = max(6.0, 4.5 + (num_subpanels * 1.5))
    else:
        panel_ratios = None
        fig_h = 6.0

    plot_kwargs: dict[str, Any] = {
        "type": "candle",
        "style": dark_style,
        "volume": False,
        "figsize": (12.8, max(7.2, fig_h + 1.2)) if hd_profile else (11, fig_h),
        "returnfig": True,
    }
    if add_plots:
        plot_kwargs["addplot"] = add_plots
    if panel_ratios is not None:
        plot_kwargs["panel_ratios"] = panel_ratios

    fig, axlist = mpf.plot(df, **plot_kwargs)
    main_ax = axlist[0]

    if overlays.get("smc_order_blocks", True) and order_blocks:
        for ob in order_blocks:
            top = float(ob.get("high", ob.get("price_high", 0)))
            bottom = float(ob.get("low", ob.get("price_low", 0)))
            direction = str(ob.get("direction", "bullish")).lower()
            height = abs(top - bottom)
            y_min = min(top, bottom)
            is_bull = "bull" in direction or "demand" in direction
            color = "#00e676" if is_bull else "#ff1744"
            rect = patches.Rectangle(
                (0, y_min), len(df), height, linewidth=1.2, edgecolor=color, facecolor=color, alpha=0.22
            )
            main_ax.add_patch(rect)

    if overlays.get("smc_fvg", True) and fvg_zones:
        for fvg in fvg_zones:
            top = float(fvg.get("top", fvg.get("high", 0)))
            bottom = float(fvg.get("bottom", fvg.get("low", 0)))
            fvg_type = str(fvg.get("type", "bullish")).lower()
            height = abs(top - bottom)
            y_min = min(top, bottom)
            is_bull = "bull" in fvg_type
            color = "#00e676" if is_bull else "#ff1744"
            rect = patches.Rectangle(
                (0, y_min), len(df), height, linewidth=1.0, edgecolor=color, facecolor=color, alpha=0.18, linestyle="--"
            )
            main_ax.add_patch(rect)

    if overlays.get("smc_bos", True) and structure_breaks:
        for sb in structure_breaks:
            lvl = float(sb.get("price", sb.get("level", 0)))
            sb_type = str(sb.get("type", "BOS")).upper()
            sb_color = "#00e5ff" if "BOS" in sb_type else "#ffea00"
            if lvl > 0:
                main_ax.axhline(lvl, color=sb_color, linestyle="--", linewidth=1.0, alpha=0.8)

    pp_ov = overlays.get("pivot_points", {})
    if pp_ov.get("enabled", False) and len(df) >= 2:
        method = pp_ov.get("method", "classic")
        bar = df.iloc[-2]
        pp = compute_pivot_points(float(bar["High"]), float(bar["Low"]), float(bar["Close"]), method=method)
        if "pivot" in pp:
            main_ax.axhline(pp["pivot"], color="#ffffff", linestyle="-", linewidth=1.0, alpha=0.7)
        for k, color in [("r1", "#ef5350"), ("r2", "#ef5350"), ("s1", "#26a69a"), ("s2", "#26a69a")]:
            if k in pp:
                main_ax.axhline(pp[k], color=color, linestyle=":", linewidth=0.8, alpha=0.65)

    if overlays.get("volume_profile", True) and volume_profile and isinstance(volume_profile, dict):
        poc = volume_profile.get("poc")
        vah = volume_profile.get("vah")
        val = volume_profile.get("val")
        if poc:
            main_ax.axhline(float(poc), color="#ffd700", linestyle="-", linewidth=1.4, alpha=0.9, label="POC")
        if vah:
            main_ax.axhline(float(vah), color="#42a5f5", linestyle=":", linewidth=1.1, alpha=0.8, label="VAH")
        if val:
            main_ax.axhline(float(val), color="#42a5f5", linestyle=":", linewidth=1.1, alpha=0.8, label="VAL")

    drawings_count = _render_user_drawings(main_ax, df, drawings) if drawings else 0

    if overlays.get("timesfm_cone", True) and timesfm_cone and isinstance(timesfm_cone, dict):
        q10 = timesfm_cone.get("q10", [])
        q50 = timesfm_cone.get("q50", [])
        q90 = timesfm_cone.get("q90", [])
        if q10 and q90:
            horizon = min(len(q10), len(q90))
            start_x = len(df) - 1
            x_indices = np.arange(start_x, start_x + horizon)
            main_ax.fill_between(x_indices, q10[:horizon], q90[:horizon], color="#7c4dff", alpha=0.25)
            if q50:
                main_ax.plot(x_indices, q50[:horizon], color="#b388ff", linestyle="-.", linewidth=1.5)

    active_overlays: list[str] = []
    if overlays.get("ema", {}).get("enabled"):
        active_overlays.append(f"EMA{overlays['ema']['periods']}")
    if overlays.get("sma", {}).get("enabled"):
        active_overlays.append(f"SMA{overlays['sma']['periods']}")
    if overlays.get("wma", {}).get("enabled"):
        active_overlays.append(f"WMA{overlays['wma']['periods']}")
    if overlays.get("bollinger", {}).get("enabled"):
        active_overlays.append(f"BB({overlays['bollinger'].get('period', 20)})")
    if overlays.get("keltner", {}).get("enabled"):
        active_overlays.append(f"KC({overlays['keltner'].get('window', 20)})")
    if overlays.get("donchian", {}).get("enabled"):
        active_overlays.append(f"DC({overlays['donchian'].get('window', 20)})")
    if overlays.get("vwap", {}).get("enabled"):
        active_overlays.append("VWAP")
    if overlays.get("supertrend", {}).get("enabled"):
        active_overlays.append(f"ST({overlays['supertrend'].get('period', 10)})")
    if overlays.get("ichimoku", {}).get("enabled"):
        active_overlays.append("Ichimoku")
    if overlays.get("pivot_points", {}).get("enabled"):
        active_overlays.append(f"Pivot({overlays['pivot_points'].get('method', 'classic')})")
    if overlays.get("smc_order_blocks", False) and order_blocks:
        active_overlays.append(f"OB({len(order_blocks)})")
    if overlays.get("smc_fvg", False) and fvg_zones:
        active_overlays.append(f"FVG({len(fvg_zones)})")
    if overlays.get("volume_profile", False) and volume_profile:
        active_overlays.append("VP")
    if overlays.get("timesfm_cone", False) and timesfm_cone:
        active_overlays.append("TimesFM")

    active_oscillators: list[str] = []
    if oscillators.get("volume", {}).get("enabled"):
        active_oscillators.append("Volume")
    if oscillators.get("rsi", {}).get("enabled"):
        active_oscillators.append(f"RSI({oscillators['rsi'].get('period', 14)})")
    if oscillators.get("macd", {}).get("enabled"):
        active_oscillators.append("MACD")
    if oscillators.get("stochastic", {}).get("enabled"):
        active_oscillators.append("Stoch")
    if oscillators.get("adx", {}).get("enabled"):
        active_oscillators.append(f"ADX({oscillators['adx'].get('period', 14)})")
    if oscillators.get("atr", {}).get("enabled"):
        active_oscillators.append(f"ATR({oscillators['atr'].get('period', 14)})")
    if oscillators.get("cvd_volatility", {}).get("enabled"):
        active_oscillators.append(str(oscillators["cvd_volatility"].get("mode", "cvd")).upper())

    preset_label = str(cfg.get("preset_id", "custom")).upper()
    ov_str = ", ".join(active_overlays) if active_overlays else "None"
    osc_str = ", ".join(active_oscillators) if active_oscillators else "None"
    draw_str = f"  |  Drawings: {drawings_count}" if drawings_count > 0 else ""

    title_text = (
        f"{symbol}  •  {timeframe}  [{preset_label}]  ({len(df)} candles)\n"
        f"Overlays: {ov_str}  |  Oscillators: {osc_str}{draw_str}"
    )
    fig.suptitle(title_text, color="#ffffff", fontsize=9, fontweight="bold", y=0.985)

    render_dpi = 145 if hd_profile else 120
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=render_dpi, bbox_inches="tight", facecolor=fig.get_facecolor())
    buf.seek(0)
    if hd_profile and buf.getbuffer().nbytes > 1024 * 1024:
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=115, bbox_inches="tight", facecolor=fig.get_facecolor())
        buf.seek(0)

    saved_path = None
    if save_to_disk:
        out_dir = get_data_dir() / "charts"
        out_dir.mkdir(parents=True, exist_ok=True)
        ts_str = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        saved_path = str(out_dir / f"{symbol}_{timeframe}_{preset_label.lower()}_{ts_str}.png")
        with open(saved_path, "wb") as f:
            f.write(buf.getvalue())

    plt.close(fig)
    return buf, saved_path


async def generate_configured_workspace_chart_async(
    ohlcv_rows: list[dict] | pd.DataFrame,
    symbol: str,
    timeframe: str = "H4",
    workspace_config: Optional[dict[str, Any]] = None,
    fvg_zones: Optional[list[dict]] = None,
    order_blocks: Optional[list[dict]] = None,
    structure_breaks: Optional[list[dict]] = None,
    volume_profile: Optional[dict] = None,
    timesfm_cone: Optional[dict] = None,
    drawings: Optional[list[dict[str, Any]]] = None,
    hd_profile: bool = False,
    save_to_disk: bool = False,
) -> tuple[io.BytesIO, Optional[str]]:
    """Async wrapper non-blocking running workspace chart generation in a worker thread."""
    return await asyncio.to_thread(
        generate_configured_workspace_chart,
        ohlcv_rows,
        symbol,
        timeframe=timeframe,
        workspace_config=workspace_config,
        fvg_zones=fvg_zones,
        order_blocks=order_blocks,
        structure_breaks=structure_breaks,
        volume_profile=volume_profile,
        timesfm_cone=timesfm_cone,
        drawings=drawings,
        hd_profile=hd_profile,
        save_to_disk=save_to_disk,
    )


def _resolve_drawing_x(df: pd.DataFrame, raw_time: Any) -> float:
    """Resolve drawing timestamp or numeric index onto [0, len(df)-1] axis coordinate."""
    n = len(df)
    if n <= 1:
        return 0.0
    try:
        if isinstance(raw_time, (int, float)):
            val = float(raw_time)
            if 0.0 <= val <= float(n - 1):
                return val
            ts = pd.to_datetime(val, unit="s", utc=True)
        else:
            ts = pd.to_datetime(raw_time, utc=True)
        idx_dt = pd.to_datetime(df.index, utc=True)
        diffs = np.abs(np.asarray(idx_dt - ts, dtype="timedelta64[ns]").astype(np.float64))
        return float(int(np.argmin(diffs)))
    except Exception:
        return float(max(0, n - 1))


def _render_user_drawings(main_ax: Any, df: pd.DataFrame, drawings: list[dict[str, Any]]) -> int:
    import matplotlib.patches as patches

    """Composite persisted user drawings (horizontal, trendline, ray, rect, fib, text) onto main axis."""
    rendered = 0
    x_right = max(1.0, float(len(df) - 0.5))
    fib_ratios = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0)

    for dr in drawings:
        if not isinstance(dr, dict):
            continue
        dtype = str(dr.get("drawing_type") or "").strip().lower()
        points = dr.get("points")
        if not isinstance(points, list) or not points:
            continue
        raw_style = dr.get("style")
        style: dict[str, Any] = raw_style if isinstance(raw_style, dict) else {}
        color = str(style.get("color") or "#38bdf8")
        try:
            lw = max(0.8, min(5.0, float(style.get("lineWidth") or style.get("width") or 1.6)))
        except ValueError, TypeError:
            lw = 1.6
        label = str(dr.get("label") or "").strip()

        coords: list[tuple[float, float]] = []
        for pt in points:
            if not isinstance(pt, dict) or pt.get("price") is None:
                continue
            try:
                price_f = float(pt["price"])
            except ValueError, TypeError:
                continue
            coords.append((_resolve_drawing_x(df, pt.get("time")), price_f))
        if not coords:
            continue

        x1, y1 = coords[0]
        if dtype == "horizontal":
            main_ax.axhline(y1, color=color, linestyle="--", linewidth=lw, alpha=0.9)
            if label:
                main_ax.text(0.5, y1, f" {label}", color=color, fontsize=7.5, va="bottom")
            rendered += 1
        elif dtype == "text":
            main_ax.scatter([x1], [y1], color=color, s=22, zorder=6)
            main_ax.text(x1, y1, f" {label or 'Note'}", color=color, fontsize=8, fontweight="bold", va="bottom")
            rendered += 1
        elif dtype == "trendline" and len(coords) >= 2:
            x2, y2 = coords[1]
            main_ax.plot([x1, x2], [y1, y2], color=color, linewidth=lw, alpha=0.95)
            if label:
                main_ax.text((x1 + x2) / 2.0, (y1 + y2) / 2.0, f" {label}", color=color, fontsize=7.5)
            rendered += 1
        elif dtype == "ray" and len(coords) >= 2:
            x2, y2 = coords[1]
            dx = x2 - x1
            if abs(dx) < 1e-6:
                main_ax.plot([x1, x_right], [y1, y2], color=color, linestyle="-.", linewidth=lw, alpha=0.9)
            else:
                y_edge = y1 + (y2 - y1) * ((x_right - x1) / dx)
                main_ax.plot([x1, x_right], [y1, y_edge], color=color, linestyle="-.", linewidth=lw, alpha=0.9)
            if label:
                main_ax.text(x2, y2, f" {label}", color=color, fontsize=7.5)
            rendered += 1
        elif dtype == "rect" and len(coords) >= 2:
            x2, y2 = coords[1]
            rect_patch = patches.Rectangle(
                (min(x1, x2), min(y1, y2)),
                max(0.5, abs(x2 - x1)),
                max(1e-6, abs(y2 - y1)),
                linewidth=lw,
                edgecolor=color,
                facecolor=color,
                alpha=0.18,
            )
            main_ax.add_patch(rect_patch)
            if label:
                main_ax.text(min(x1, x2), max(y1, y2), f" {label}", color=color, fontsize=7.5, va="bottom")
            rendered += 1
        elif dtype == "fib" and len(coords) >= 2:
            x2, y2 = coords[1]
            span = y1 - y2
            x_start = min(x1, x2)
            for ratio in fib_ratios:
                lvl = y2 + span * ratio
                main_ax.plot([x_start, x_right], [lvl, lvl], color=color, linestyle=":", linewidth=1.0, alpha=0.8)
                main_ax.text(x_start, lvl, f" {ratio:.3f} ({lvl:.2f})", color=color, fontsize=7, va="bottom")
            rendered += 1

    return rendered
