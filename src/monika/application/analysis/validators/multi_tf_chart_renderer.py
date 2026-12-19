# ==============================================================================
# File: application/analysis/validators/multi_tf_chart_renderer.py
# ==============================================================================

"""Institutional 4-panel (D1 + H4 + H1 + M15) headless TradingView-dark chart renderer."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
import io
import math
from typing import Any, Mapping, Optional, Sequence

import pandas as pd

from monika.application.analytics._institutional_chart_renderer import (
    _get_tv_dark_style,
    _normalize_ohlcv_df,
    _to_naive_utc,
)
from monika.domain.indicators.classic import (
    compute_adx,
    compute_atr,
    compute_bollinger_bands,
    compute_moving_averages,
    compute_rsi,
)

_TF_PANEL_ORDER: tuple[tuple[str, int, str], ...] = (
    ("D1", 70, "D1 Macro (EMA20/50 + SMA200 + Range)"),
    ("H4", 45, "H4 Swing (EMA20/50 + BB20 + S/R + Entry/SL/TP)"),
    ("H1", 48, "H1 Execution (EMA20 + Range H/L + RVOL/RSI)"),
    ("M15", 48, "M15 Precision (EMA20 + Sweep/Micro Structure)"),
)
_INDICATOR_WARMUP_BARS = 260


def _finite_pos_float(raw: Any) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except ValueError, TypeError:
        return None
    return val if math.isfinite(val) and val > 0.0 else None


def _last_finite(series: pd.Series) -> Optional[float]:
    cleaned = pd.Series(pd.to_numeric(series, errors="coerce")).dropna()
    if cleaned.empty:
        return None
    val = float(cleaned.iloc[-1])
    return val if math.isfinite(val) else None


def _slice_causal_df(
    raw_bars: Sequence[Mapping[str, Any]] | pd.DataFrame | None,
    *,
    max_bars: int,
    as_of: Optional[datetime],
) -> Optional[pd.DataFrame]:
    """Normalize OHLCV dataset, strictly enforce bar_time <= as_of (zero look-ahead), and cap tail bars."""
    if raw_bars is None or (isinstance(raw_bars, Sequence) and len(raw_bars) < 2):
        return None
    if isinstance(raw_bars, pd.DataFrame) and len(raw_bars) < 2:
        return None
    try:
        norm_input: list[dict[Any, Any]] | pd.DataFrame = (
            raw_bars if isinstance(raw_bars, pd.DataFrame) else [dict(row) for row in raw_bars]
        )
        df = _normalize_ohlcv_df(norm_input)
    except ValueError, TypeError, KeyError:
        return None

    fallback_now = datetime.now(UTC).replace(tzinfo=None)
    naive_idx = pd.DatetimeIndex([_to_naive_utc(idx) or fallback_now for idx in df.index])
    df = df.copy()
    df.index = naive_idx
    cutoff = _to_naive_utc(as_of)
    if cutoff is not None:
        df = df.loc[df.index <= cutoff]
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    if len(df) < 2:
        return None
    if len(df) > max_bars:
        df = df.iloc[-max_bars:]
    return df


def _plot_empty_panel(ax: Any, tf_label: str) -> None:
    ax.set_facecolor("#131722")
    ax.text(
        0.5,
        0.5,
        f"{tf_label}: [TF DATA UNAVAILABLE — FAIL-SAFE]",
        ha="center",
        va="center",
        color="#9598A1",
        fontsize=9,
        fontweight="bold",
        transform=ax.transAxes,
    )
    ax.set_xticks([])
    ax.set_yticks([])


def _plot_tf_panel(
    ax: Any,
    df_full: Optional[pd.DataFrame],
    *,
    tf_name: str,
    max_bars: int,
    subtitle: str,
    direction: str,
    entry: Optional[float],
    sl: Optional[float],
    tp: Optional[float],
    blocking_sr: Optional[float],
) -> dict[str, Any]:
    """Render one TradingView-dark candlestick panel with warmup-computed indicators and extract telemetry."""
    if df_full is None or len(df_full) < 2:
        _plot_empty_panel(ax, tf_name)
        return {"bars": 0}

    import matplotlib.patches as patches
    import mplfinance as mpf

    df = df_full.iloc[-max_bars:] if len(df_full) > max_bars else df_full
    n_bars = len(df)
    closes_full = pd.Series(df_full["Close"].astype(float).tolist())
    highs_full = pd.Series(df_full["High"].astype(float).tolist())
    lows_full = pd.Series(df_full["Low"].astype(float).tolist())
    highs = pd.Series(df["High"].astype(float).tolist())
    lows = pd.Series(df["Low"].astype(float).tolist())

    ma_dict = compute_moving_averages(closes_full, sma_periods=(200,), ema_periods=(20, 50))
    rsi_val = _last_finite(compute_rsi(closes_full, period=14))
    atr_val = _last_finite(compute_atr(highs_full, lows_full, closes_full, period=14))
    adx_s, _, _ = compute_adx(highs_full, lows_full, closes_full, period=14)
    adx_val = _last_finite(adx_s)

    rvol_val: Optional[float] = None
    if "Volume" in df.columns:
        vols = pd.Series(pd.to_numeric(df["Volume"], errors="coerce")).fillna(0.0)
        avg_vol = float(vols.iloc[-20:].mean()) if len(vols) >= 1 else 0.0
        if avg_vol > 0.0:
            rvol_val = round(float(vols.iloc[-1]) / avg_vol, 2)

    mpf.plot(
        df,
        type="candle",
        style=_get_tv_dark_style(),
        ax=ax,
        volume=False,
        show_nontrading=False,
        warn_too_much_data=10000,
    )
    x_coords = list(range(n_bars))
    ema20 = ma_dict["EMA_20"].iloc[-n_bars:]
    ema50 = ma_dict["EMA_50"].iloc[-n_bars:]
    ax.plot(x_coords, ema20.tolist(), color="#F5B700", linewidth=1.25, label="EMA20", zorder=3)
    ax.plot(x_coords, ema50.tolist(), color="#29B6F6", linewidth=1.25, label="EMA50", zorder=3)

    if tf_name == "D1" and n_bars >= 20:
        sma200 = ma_dict["SMA_200"].iloc[-n_bars:]
        if sma200.notna().any():
            ax.plot(x_coords, sma200.tolist(), color="#AB47BC", linewidth=1.4, label="SMA200", zorder=3)
        win_hi = float(highs.max())
        win_lo = float(lows.min())
        ax.axhline(win_hi, color="#9598A1", linestyle="--", linewidth=0.9, alpha=0.8)
        ax.axhline(win_lo, color="#9598A1", linestyle="--", linewidth=0.9, alpha=0.8)

    if tf_name == "H4":
        bb_u, _, bb_l, _, _ = compute_bollinger_bands(closes_full, period=20, std_dev=2.0)
        bb_u_s = bb_u.iloc[-n_bars:]
        bb_l_s = bb_l.iloc[-n_bars:]
        if bb_u_s.notna().any() and bb_l_s.notna().any():
            ax.plot(x_coords, bb_u_s.tolist(), color="#26C6DA", linestyle=":", linewidth=0.9, alpha=0.75)
            ax.plot(x_coords, bb_l_s.tolist(), color="#26C6DA", linestyle=":", linewidth=0.9, alpha=0.75)
            ax.fill_between(x_coords, bb_l_s.tolist(), bb_u_s.tolist(), color="#26C6DA", alpha=0.06)

    if tf_name in ("H4", "M15") and entry is not None and sl is not None and tp is not None:
        box_start = max(0, n_bars - 1)
        box_w = max(4, n_bars // 8)
        ax.add_patch(
            patches.Rectangle(
                (box_start, min(entry, tp)),
                box_w,
                abs(tp - entry),
                facecolor="#00e676",
                alpha=0.18,
                edgecolor="#00e676",
                linewidth=1.2,
                zorder=4,
            )
        )
        ax.add_patch(
            patches.Rectangle(
                (box_start, min(entry, sl)),
                box_w,
                abs(sl - entry),
                facecolor="#ff1744",
                alpha=0.20,
                edgecolor="#ff1744",
                linewidth=1.2,
                zorder=4,
            )
        )
        line_start = max(0, n_bars - 8)
        ax.hlines(entry, line_start, box_start + box_w, colors="#ffffff", linestyles="-", linewidth=1.4, zorder=5)
        ax.hlines(
            sl, max(0, n_bars - 18), box_start + box_w, colors="#ff1744", linestyles="--", linewidth=1.3, zorder=5
        )
        ax.hlines(tp, line_start, box_start + box_w, colors="#00e676", linestyles="--", linewidth=1.3, zorder=5)
        ax.set_xlim(-1, n_bars + box_w + 2)

    if tf_name in ("H4", "H1") and blocking_sr is not None:
        ax.axhline(blocking_sr, color="#ffea00", linestyle=":", linewidth=1.8, zorder=5)
        ax.text(1, blocking_sr, f" S/R {blocking_sr:.4g}", color="#ffea00", fontsize=7.5, fontweight="bold")

    badge_parts: list[str] = []
    if rsi_val is not None:
        badge_parts.append(f"RSI14={rsi_val:.1f}")
    if adx_val is not None:
        badge_parts.append(f"ADX={adx_val:.1f}")
    if rvol_val is not None:
        badge_parts.append(f"RVOL={rvol_val:.2f}")
    badge_str = f" | {' '.join(badge_parts)}" if badge_parts else ""
    ax.set_title(f"{subtitle}{badge_str}", color="#e0e6f0", fontsize=8.5, pad=5)

    return {
        "bars": n_bars,
        "last_close": float(closes_full.iloc[-1]),
        "ema20": _last_finite(ema20),
        "ema50": _last_finite(ema50),
        "rsi14": round(rsi_val, 2) if rsi_val is not None else None,
        "adx14": round(adx_val, 2) if adx_val is not None else None,
        "atr14": round(atr_val, 5) if atr_val is not None else None,
        "rvol": rvol_val,
    }


def render_multi_tf_chart_png(
    symbol: str,
    *,
    bars_by_tf: Mapping[str, Sequence[Mapping[str, Any]] | pd.DataFrame],
    direction: str = "",
    entry_price: Any = None,
    stop_loss: Any = None,
    take_profit: Any = None,
    blocking_sr_level: Any = None,
    as_of: Optional[datetime] = None,
    telemetry_summary: Optional[Mapping[str, Any]] = None,
) -> tuple[Optional[str], dict[str, Any]]:
    """Render 4-panel (D1 + H4 + H1 + M15) causal TradingView-dark chart and return `(b64_png, manifest)`."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    sliced: dict[str, Optional[pd.DataFrame]] = {}
    tfs_available: list[str] = []
    for tf_name, max_bars, _ in _TF_PANEL_ORDER:
        raw = bars_by_tf.get(tf_name)
        if raw is None:
            raw = bars_by_tf.get(tf_name.lower())
        df = _slice_causal_df(raw, max_bars=max(max_bars, _INDICATOR_WARMUP_BARS), as_of=as_of)
        sliced[tf_name] = df
        if df is not None:
            tfs_available.append(tf_name)

    if not tfs_available:
        return None, {"symbol": symbol, "direction": direction.upper(), "error": "insufficient_multi_tf_bars"}

    entry = _finite_pos_float(entry_price)
    sl = _finite_pos_float(stop_loss)
    tp = _finite_pos_float(take_profit)
    sr_wall = _finite_pos_float(blocking_sr_level)
    dir_up = direction.strip().upper() or "NEUTRAL"

    fig, axes_grid = plt.subplots(2, 2, figsize=(14.0, 9.0), facecolor="#131722")
    tf_manifest: dict[str, dict[str, Any]] = {}
    try:
        flat_axes = [axes_grid[0][0], axes_grid[0][1], axes_grid[1][0], axes_grid[1][1]]
        for ax, (tf_name, max_bars, subtitle) in zip(flat_axes, _TF_PANEL_ORDER, strict=True):
            tf_manifest[tf_name] = _plot_tf_panel(
                ax,
                sliced[tf_name],
                tf_name=tf_name,
                max_bars=max_bars,
                subtitle=subtitle,
                direction=dir_up,
                entry=entry,
                sl=sl,
                tp=tp,
                blocking_sr=sr_wall,
            )

        summary_extras: list[str] = []
        if isinstance(telemetry_summary, Mapping):
            for k in ("vix", "dxy", "regime", "strategy_id"):
                if telemetry_summary.get(k) is not None:
                    summary_extras.append(f"{k}={telemetry_summary[k]}")
        extra_str = f" | {' '.join(summary_extras)}" if summary_extras else ""
        ts_str = (as_of.astimezone(UTC) if as_of and as_of.tzinfo else as_of or datetime.now(UTC)).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
        fig.suptitle(
            f"{symbol} — {dir_up} Multi-Timeframe Cockpit (D1 + H4 + H1 + M15) @ {ts_str}{extra_str}",
            color="#ffffff",
            fontsize=11,
            fontweight="bold",
        )
        fig.tight_layout(rect=(0.0, 0.0, 1.0, 0.96))
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=115, bbox_inches="tight", pad_inches=0.08, facecolor="#131722")
        b64_png = base64.b64encode(buf.getvalue()).decode("ascii")
    finally:
        plt.close(fig)

    h4_meta = tf_manifest.get("H4") or {}
    d1_meta = tf_manifest.get("D1") or {}
    ema_aligned = False
    if h4_meta.get("ema20") is not None and h4_meta.get("ema50") is not None:
        ema_aligned = (
            bool(h4_meta["ema20"] > h4_meta["ema50"]) if dir_up != "SELL" else bool(h4_meta["ema20"] < h4_meta["ema50"])
        )
    elif d1_meta.get("ema20") is not None and d1_meta.get("ema50") is not None:
        ema_aligned = (
            bool(d1_meta["ema20"] > d1_meta["ema50"]) if dir_up != "SELL" else bool(d1_meta["ema20"] < d1_meta["ema50"])
        )

    dist_ratio = 1.0
    if sr_wall is not None and entry is not None and tp is not None:
        if dir_up == "SELL":
            dist_ratio = round((entry - sr_wall) / max(1e-6, entry - tp), 3)
        else:
            dist_ratio = round((sr_wall - entry) / max(1e-6, tp - entry), 3)

    manifest: dict[str, Any] = {
        "symbol": symbol,
        "direction": dir_up,
        "timeframe": "+".join(tfs_available),
        "tfs_rendered": tfs_available,
        "tf_telemetry": tf_manifest,
        "ema20_vs_ema50_aligned": ema_aligned,
        "recent_22bar_wick_pierces_beyond_sl": 0,
        "dist_to_blocking_sr_fraction_of_tp": dist_ratio,
        "blocking_sr_level": sr_wall,
    }
    return b64_png, manifest


__all__ = ["render_multi_tf_chart_png"]
