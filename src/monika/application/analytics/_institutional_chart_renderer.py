# ==============================================================================
# File: application/analytics/_institutional_chart_renderer.py
# Description: TradingView-Dark Institutional SMC Candlestick Renderer & Manifest
# ==============================================================================

"""
Institutional TradingView-dark candlestick & SMC chart renderer.

Renders high-contrast OHLCV candlesticks with canonical SMA-seeded EMAs
(20/50/200), causally X-anchored Order Blocks and Fair Value Gaps, BOS/CHoCH
breaks, swing markers, two-pass non-overlapping right-gutter labels, right-spine
live price pill, external top legend, and exact `rendered_manifest` metadata.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
import html
import io
import logging
import math
from typing import TYPE_CHECKING, Any, Optional, Sequence

if TYPE_CHECKING:
    TV_DARK_STYLE: Any

import numpy as np
import pandas as pd

from monika.core.streaming.sanitizer import format_instrument_price
from monika.domain.indicators.classic import compute_moving_averages

logger = logging.getLogger("TradingAgent.ChartRenderer")


def _get_tv_dark_style() -> Any:
    cached = globals().get("TV_DARK_STYLE")
    if cached is not None:
        return cached
    import matplotlib

    matplotlib.use("Agg")
    import mplfinance as mpf

    style = mpf.make_mpf_style(
        base_mpf_style="nightclouds",
        marketcolors=mpf.make_marketcolors(
            up="#26A69A",
            down="#EF5350",
            wick={"up": "#26A69A", "down": "#EF5350"},
            edge={"up": "#26A69A", "down": "#EF5350"},
            volume={"up": "#26A69A", "down": "#EF5350"},
        ),
        gridcolor="#252A36",
        gridstyle=":",
        y_on_right=True,
        rc={
            "font.size": 8,
            "axes.titlesize": 10,
            "axes.labelsize": 8,
            "xtick.labelsize": 7.5,
            "ytick.labelsize": 7.5,
            "figure.facecolor": "#131722",
            "axes.facecolor": "#131722",
            "axes.edgecolor": "#2A2E39",
            "xtick.color": "#9598A1",
            "ytick.color": "#9598A1",
        },
    )
    globals()["TV_DARK_STYLE"] = style
    return style


def __getattr__(name: str) -> Any:
    if name == "TV_DARK_STYLE":
        return _get_tv_dark_style()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


_EMA_STYLES: dict[int, tuple[str, float]] = {
    20: ("#F5B700", 1.25),
    50: ("#29B6F6", 1.25),
    200: ("#AB47BC", 1.35),
}
_FALLBACK_EMA_COLORS: tuple[str, ...] = ("#F5B700", "#29B6F6", "#AB47BC", "#FFA726")


class AnnotatedChartBuffer(io.BytesIO):
    """BytesIO PNG buffer carrying caption HTML and exact rendered chart manifest."""

    def __init__(
        self,
        initial_bytes: bytes = b"",
        *,
        caption: str = "",
        manifest: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(initial_bytes)
        self.caption: str = caption
        self.manifest: dict[str, Any] = dict(manifest or {})


@dataclass(frozen=True)
class _GutterLabel:
    target_y: float
    text: str
    color: str


def _normalize_ohlcv_df(ohlcv_rows: list[dict] | pd.DataFrame | None) -> pd.DataFrame:
    df = pd.DataFrame(ohlcv_rows)
    col_map: dict[Any, str] = {}
    for col in df.columns:
        c_low = str(col).lower()
        if c_low in ("timestamp", "time", "date"):
            col_map[col] = "Date"
        elif c_low == "open":
            col_map[col] = "Open"
        elif c_low == "high":
            col_map[col] = "High"
        elif c_low == "low":
            col_map[col] = "Low"
        elif c_low == "close":
            col_map[col] = "Close"
        elif c_low in ("volume", "tick_volume", "vol"):
            col_map[col] = "Volume"
    df = df.rename(columns=col_map)
    if "Date" in df.columns:
        df["Date"] = pd.to_datetime(df["Date"])
        df = df.set_index("Date")
    elif not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.date_range(end=pd.Timestamp.now(tz="UTC"), periods=len(df), freq="h")

    for req_col in ("Open", "High", "Low", "Close"):
        if req_col not in df.columns:
            raise ValueError(f"Missing required OHLC column '{req_col}' in dataset")
        df[req_col] = pd.to_numeric(df[req_col], errors="coerce")
    return df


def _to_naive_utc(value: Any) -> Optional[pd.Timestamp]:
    try:
        ts = pd.Timestamp(value)
    except Exception:
        return None
    if not isinstance(ts, pd.Timestamp) or bool(pd.isna(ts)):
        return None
    if ts.tzinfo is not None:
        return ts.tz_convert("UTC").tz_localize(None)
    return ts


def _resolve_causal_x(
    record: dict[str, Any],
    naive_index: pd.DatetimeIndex,
    *,
    default_start: int = 0,
    nearest_within_index: bool = False,
) -> Optional[int]:
    """Map an SMC event/zone record to candle x-index `[0, len-1]` safely."""
    raw_idx = record.get("index")
    if isinstance(raw_idx, (int, float)) and not isinstance(raw_idx, bool):
        i_val = int(raw_idx)
        return i_val if 0 <= i_val < len(naive_index) else None

    raw_ts = record.get("formed_at") or record.get("timestamp") or record.get("time")
    if raw_ts is None:
        return None if nearest_within_index else default_start
    ts_norm = _to_naive_utc(raw_ts)
    idx_list = naive_index.tolist()
    if ts_norm is None or not idx_list:
        return None if nearest_within_index else default_start

    if ts_norm <= idx_list[0]:
        return None if (nearest_within_index and ts_norm < idx_list[0]) else 0
    if ts_norm >= idx_list[-1]:
        return len(idx_list) - 1 if ts_norm == idx_list[-1] else (None if nearest_within_index else len(idx_list) - 1)
    pos = bisect.bisect_left(idx_list, ts_norm)
    if pos > 0 and abs(idx_list[pos] - ts_norm) > abs(ts_norm - idx_list[pos - 1]):
        pos -= 1
    return min(max(pos, 0), len(idx_list) - 1)


def _place_non_overlapping_labels(
    candidates: Sequence[_GutterLabel],
    y_bot: float,
    y_top: float,
    min_gap: float,
) -> list[tuple[_GutterLabel, float]]:
    """Two-pass bidirectional label relaxation inside `[y_bot, y_top]` with strict spacing."""
    if not candidates:
        return []
    ordered = sorted(candidates, key=lambda c: c.target_y)
    max_slots = max(1, int((y_top - y_bot) / max(min_gap, 1e-9)))
    if len(ordered) > max_slots:
        ordered = ordered[:max_slots]

    placed = [min(max(c.target_y, y_bot), y_top) for c in ordered]
    for i in range(1, len(placed)):
        if placed[i] - placed[i - 1] < min_gap:
            placed[i] = placed[i - 1] + min_gap
    if placed[-1] > y_top:
        placed[-1] = y_top
    for i in range(len(placed) - 2, -1, -1):
        if placed[i + 1] - placed[i] < min_gap:
            placed[i] = max(y_bot, placed[i + 1] - min_gap)
    return list(zip(ordered, placed))


def _format_manifest_caption(symbol: str, timeframe: str, manifest: dict[str, Any]) -> str:
    """Build deterministic Telegram HTML caption mirroring ONLY actually-rendered elements."""
    sym_e = html.escape(symbol)
    tf_e = html.escape(timeframe)
    last_close = manifest.get("last_close")
    px_txt = format_instrument_price(symbol, last_close) if isinstance(last_close, (int, float)) else "-"
    emas = manifest.get("emas_plotted") or []
    ema_txt = f"EMA {', '.join(str(p) for p in emas)}" if emas else "Price Action"
    lines = [
        f"<b>{sym_e} ({tf_e}) · {html.escape(px_txt)}</b>",
        f"• {manifest.get('candles_plotted', 0)} candles · {ema_txt}",
    ]

    def _balanced(items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        bulls = [it for it in items if it.get("direction") == "bullish"][:2]
        bears = [it for it in items if it.get("direction") != "bullish"][:2]
        return bulls + bears

    obs = manifest.get("rendered_obs") or []
    if obs:
        ob_parts = [
            f"{'Demand' if ob['direction'] == 'bullish' else 'Supply'} {format_instrument_price(symbol, ob['low'])}-{format_instrument_price(symbol, ob['high'])}"
            for ob in _balanced(obs)
        ]
        lines.append(f"• Order Blocks ({len(obs)}): {html.escape(' | '.join(ob_parts))}")
    fvgs = manifest.get("rendered_fvgs") or []
    if fvgs:
        fvg_parts = [
            f"{'Bull' if f['direction'] == 'bullish' else 'Bear'} {format_instrument_price(symbol, f['bottom'])}-{format_instrument_price(symbol, f['top'])}"
            for f in _balanced(fvgs)
        ]
        lines.append(f"• Fair Value Gaps ({len(fvgs)}): {html.escape(' | '.join(fvg_parts))}")
    sbs = manifest.get("rendered_structure_breaks") or []
    if sbs:
        sb_parts = [
            f"{str(s.get('type', 'BOS')).upper()} {s.get('direction', '')} @ {format_instrument_price(symbol, s['price'])}"
            for s in sbs[:2]
        ]
        lines.append(f"• Structure: {html.escape(' | '.join(sb_parts))}")
    lines.append("<i>Solid Teal/Red: OB | Dashed Aqua/Orange: FVG | Dotted: BOS/CHoCH</i>")
    return "\n".join(lines)


def _extract_zone_direction(item: dict[str, Any], default: str = "bullish") -> str:
    raw = str(item.get("direction") or item.get("type") or default).lower()
    if "bear" in raw or "supply" in raw or "sell" in raw:
        return "bearish"
    return "bullish"


def _fmt_tick(val: object, fmt: str) -> str:
    return pd.Timestamp(str(val)).strftime(fmt)


def generate_institutional_smc_chart(
    ohlcv_rows: list[dict] | pd.DataFrame | None,
    symbol: str,
    timeframe: str = "H4",
    *,
    show_volume: bool = True,
    show_ma: tuple[int, ...] = (20, 50, 200),
    indicators: Optional[dict[str, Any]] = None,
    fvg_list: Optional[list[dict[str, Any]]] = None,
    order_blocks: Optional[list[dict[str, Any]]] = None,
    swing_points: Optional[list[dict[str, Any]]] = None,
    structure_breaks: Optional[list[dict[str, Any]]] = None,
    volume_profile: Optional[dict[str, Any]] = None,
    ema_warmup_ohlcv: Optional[list[dict] | pd.DataFrame] = None,
    save_to_disk: bool = False,
) -> tuple[AnnotatedChartBuffer, Optional[str]]:
    """Render TradingView-dark OHLCV+SMC chart and return `(AnnotatedChartBuffer, saved_path)`."""
    if ohlcv_rows is None or len(ohlcv_rows) < 2:
        count = len(ohlcv_rows) if ohlcv_rows is not None else 0
        raise ValueError(f"Insufficient OHLCV data for {symbol} ({count} candles)")

    df = _normalize_ohlcv_df(ohlcv_rows)
    if "Volume" not in df.columns or df["Volume"].dropna().empty or bool((df["Volume"] == 0).all()):
        df["Volume"] = 0.0
        has_volume = False
    else:
        vol_s = pd.Series(pd.to_numeric(df["Volume"], errors="coerce"), index=df.index).fillna(0.0)
        df["Volume"] = vol_s
        has_volume = bool(show_volume and not (vol_s == 0).all())

    raw_naive = pd.DatetimeIndex([_to_naive_utc(t) or pd.Timestamp.now() for t in df.index])

    warmup_df = (
        _normalize_ohlcv_df(ema_warmup_ohlcv)
        if (ema_warmup_ohlcv is not None and len(ema_warmup_ohlcv) >= len(df))
        else df
    )
    ema_periods = tuple(int(p) for p in show_ma if int(p) > 0)
    visible_emas: dict[int, pd.Series] = {}
    if ema_periods:
        close_series = pd.Series(pd.to_numeric(warmup_df["Close"], errors="coerce"), dtype=float).dropna()
        close_all = pd.Series(close_series.to_numpy(dtype=float), dtype=float)
        eligible = tuple(p for p in ema_periods if len(close_all) >= p)
        if eligible:
            computed = compute_moving_averages(close_all, sma_periods=(), ema_periods=eligible)
            for p in eligible:
                series = computed[f"EMA_{p}"]
                tail_vals = series.iloc[-len(df) :].to_numpy(dtype=float)
                visible_emas[p] = pd.Series(tail_vals, index=df.index)

    add_plots: list[Any] = []
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.lines as mlines
    import matplotlib.patches as patches
    import matplotlib.pyplot as plt
    import mplfinance as mpf

    tv_style = _get_tv_dark_style()
    if indicators:
        for name, values in indicators.items():
            if len(values) == len(df):
                try:
                    s = pd.Series(values, index=df.index)
                    panel = (
                        0 if any(k in name.lower() for k in ("ma", "ema", "sma", "band")) else (2 if has_volume else 0)
                    )
                    color = "#F5B700" if "rsi" in name.lower() else "#4DD0E1"
                    add_plots.append(mpf.make_addplot(s, panel=panel, color=color, width=0.9))
                except Exception as exc:
                    logger.debug(f"Failed to add indicator plot for {name}: {exc}")

    for idx_p, (period, ema_series) in enumerate(sorted(visible_emas.items())):
        col_hex, lw = _EMA_STYLES.get(period, (_FALLBACK_EMA_COLORS[idx_p % len(_FALLBACK_EMA_COLORS)], 1.15))
        add_plots.append(mpf.make_addplot(ema_series, panel=0, color=col_hex, width=lw))

    plot_kwargs: dict[str, Any] = {
        "type": "candle",
        "style": tv_style,
        "volume": has_volume,
        "figsize": (11.2, 6.4),
        "returnfig": True,
        "show_nontrading": False,
        "datetime_format": "%Y-%m-%d" if timeframe.upper() in ("D1", "W1") else "%m-%d %H:%M",
    }
    if add_plots:
        plot_kwargs["addplot"] = add_plots

    fig, axlist = mpf.plot(df, **plot_kwargs)
    main_ax = axlist[0]
    fig.subplots_adjust(top=0.84, bottom=0.11, left=0.04, right=0.88)

    for spine_name in ("top", "left"):
        main_ax.spines[spine_name].set_visible(False)

    n_bars = len(df)
    gutter_bars = max(8, int(round(n_bars * 0.22)))
    right_end = n_bars - 0.5
    main_ax.set_xlim(-0.5, right_end + gutter_bars)

    open_s = pd.Series(df["Open"], dtype=float)
    high_s = pd.Series(df["High"], dtype=float)
    low_s = pd.Series(df["Low"], dtype=float)
    close_s = pd.Series(df["Close"], dtype=float)
    prev_close = float(close_s.iloc[-2])
    last_open = float(open_s.iloc[-1])
    last_high = float(high_s.iloc[-1])
    last_low = float(low_s.iloc[-1])
    last_close = float(close_s.iloc[-1])
    pct_chg = ((last_close - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0

    gutter_candidates: list[_GutterLabel] = []
    rendered_obs: list[dict[str, Any]] = []
    rendered_fvgs: list[dict[str, Any]] = []
    rendered_sbs: list[dict[str, Any]] = []
    rendered_swings = 0

    low_min = float(low_s.min())
    high_max = float(high_s.max())
    all_y_vals = [low_min, high_max]

    # Render Order Blocks (solid outline + semi-transparent fill, max 3 per direction)
    if order_blocks:
        bull_count = 0
        bear_count = 0
        for ob in order_blocks:
            top = float(ob.get("high", ob.get("price_high", 0.0)) or 0.0)
            bottom = float(ob.get("low", ob.get("price_low", 0.0)) or 0.0)
            hi, lo = max(top, bottom), min(top, bottom)
            if hi <= 0:
                continue
            direction = _extract_zone_direction(ob)
            if direction == "bullish":
                if bull_count >= 3:
                    continue
                bull_count += 1
                color = "#26A69A"
                tag_prefix = "Bull OB"
            else:
                if bear_count >= 3:
                    continue
                bear_count += 1
                color = "#EF5350"
                tag_prefix = "Bear OB"
            x_start = _resolve_causal_x(ob, raw_naive, default_start=0) or 0
            width = max(1.0, right_end - x_start)
            rect = patches.Rectangle(
                (x_start, lo),
                width,
                max(hi - lo, 1e-9),
                linewidth=1.1,
                edgecolor=color,
                facecolor=color,
                alpha=0.20,
                linestyle="-",
                zorder=2,
            )
            main_ax.add_patch(rect)
            mid_y = (hi + lo) / 2.0
            all_y_vals.extend((lo, hi))
            rendered_obs.append({"direction": direction, "high": hi, "low": lo})
            gutter_candidates.append(
                _GutterLabel(
                    target_y=mid_y,
                    text=f"{tag_prefix} {format_instrument_price(symbol, lo)}-{format_instrument_price(symbol, hi)}",
                    color=color,
                )
            )

    # Render FVGs (dashed distinct aqua/amber rectangles, max 4 total)
    if fvg_list:
        for fvg in fvg_list[:4]:
            top = float(fvg.get("top", fvg.get("high", fvg.get("gap_high", 0.0))) or 0.0)
            bottom = float(fvg.get("bottom", fvg.get("low", fvg.get("gap_low", 0.0))) or 0.0)
            hi, lo = max(top, bottom), min(top, bottom)
            if hi <= 0:
                continue
            direction = _extract_zone_direction(fvg)
            color = "#00BFA5" if direction == "bullish" else "#FF9100"
            tag_prefix = "Bull FVG" if direction == "bullish" else "Bear FVG"
            x_start = _resolve_causal_x(fvg, raw_naive, default_start=0) or 0
            width = max(1.0, right_end - x_start)
            rect = patches.Rectangle(
                (x_start, lo),
                width,
                max(hi - lo, 1e-9),
                linewidth=1.0,
                edgecolor=color,
                facecolor=color,
                alpha=0.14,
                linestyle="--",
                zorder=2,
            )
            main_ax.add_patch(rect)
            all_y_vals.extend((lo, hi))
            rendered_fvgs.append({"direction": direction, "top": hi, "bottom": lo})
            gutter_candidates.append(
                _GutterLabel(
                    target_y=(hi + lo) / 2.0,
                    text=f"{tag_prefix} {format_instrument_price(symbol, lo)}-{format_instrument_price(symbol, hi)}",
                    color=color,
                )
            )

    # Render BOS / CHoCH structure break levels
    if structure_breaks:
        for sb in structure_breaks[:3]:
            level = float(sb.get("price", sb.get("level", 0.0)) or 0.0)
            if level <= 0:
                continue
            sb_dir = _extract_zone_direction(sb)
            sb_type = str(sb.get("type", "BOS") or "BOS").upper()
            color = "#26A69A" if sb_dir == "bullish" else "#EF5350"
            default_sb_start = max(0, n_bars - 15)
            resolved_sb = _resolve_causal_x(sb, raw_naive, default_start=default_sb_start)
            x_start = default_sb_start if resolved_sb is None else resolved_sb
            main_ax.plot(
                [x_start, right_end],
                [level, level],
                color=color,
                linestyle="-.",
                linewidth=1.0,
                alpha=0.85,
                zorder=4,
            )
            mid_x = (x_start + right_end) / 2.0
            main_ax.text(
                mid_x,
                level,
                f" {sb_type} ",
                color=color,
                fontsize=6.8,
                fontweight="bold",
                ha="center",
                va="bottom" if sb_dir == "bullish" else "top",
                bbox={
                    "boxstyle": "round,pad=0.12",
                    "facecolor": "#131722",
                    "edgecolor": color,
                    "alpha": 0.85,
                    "lw": 0.6,
                },
                zorder=6,
            )
            all_y_vals.append(level)
            rendered_sbs.append({"type": sb_type, "direction": sb_dir, "price": level})

    # Render Volume Profile lines
    if volume_profile and isinstance(volume_profile, dict):
        for key, col_hex, ls in (("poc", "#FFD54F", "-"), ("vah", "#64B5F6", ":"), ("val", "#64B5F6", ":")):
            val = volume_profile.get(key)
            if isinstance(val, (int, float)) and val > 0:
                fval = float(val)
                main_ax.plot(
                    [0, right_end], [fval, fval], color=col_hex, linestyle=ls, linewidth=1.2, alpha=0.85, zorder=3
                )
                gutter_candidates.append(
                    _GutterLabel(
                        target_y=fval, text=f"{key.upper()} {format_instrument_price(symbol, fval)}", color=col_hex
                    )
                )
                all_y_vals.append(fval)

    # Render Swing High / Swing Low markers supporting time, timestamp, and index
    if swing_points:
        for sp in swing_points:
            p_type = str(sp.get("type", "")).lower()
            price = float(sp.get("price", 0.0) or 0.0)
            if price <= 0:
                continue
            int_idx = _resolve_causal_x(sp, raw_naive, nearest_within_index=True)
            if int_idx is not None and 0 <= int_idx < n_bars:
                is_high = any(tok in p_type for tok in ("high", "top", "peak"))
                marker = "v" if is_high else "^"
                col = "#EF5350" if is_high else "#26A69A"
                main_ax.scatter(int_idx, price, marker=marker, color=col, s=55, zorder=6)
                rendered_swings += 1

    # Y-limits & Non-Overlapping Right-Gutter Labels + Current Price Pill
    finite_y = [v for v in all_y_vals if math.isfinite(v)]
    y_min = min(finite_y) if finite_y else low_min
    y_max = max(finite_y) if finite_y else high_max
    span = max(y_max - y_min, max(abs(last_close) * 0.002, 1e-4))
    y_bot = y_min - span * 0.08
    y_top = y_max + span * 0.08
    main_ax.set_ylim(y_bot, y_top)

    live_color = "#26A69A" if last_close >= last_open else "#EF5350"
    main_ax.plot(
        [0, right_end], [last_close, last_close], color=live_color, linestyle=":", linewidth=1.1, alpha=0.8, zorder=5
    )
    main_ax.annotate(
        f" {format_instrument_price(symbol, last_close)} ",
        xy=(right_end + gutter_bars, last_close),
        xytext=(3, 0),
        textcoords="offset points",
        color="#FFFFFF",
        fontsize=7.5,
        fontweight="bold",
        ha="left",
        va="center",
        bbox={"boxstyle": "round,pad=0.22", "facecolor": live_color, "edgecolor": live_color, "lw": 0.8},
        annotation_clip=False,
        zorder=8,
    )

    min_gap = (y_top - y_bot) * 0.065
    label_x = right_end + 0.8
    for cand, placed_y in _place_non_overlapping_labels(
        gutter_candidates, y_bot + min_gap * 0.5, y_top - min_gap * 0.5, min_gap
    ):
        if abs(placed_y - cand.target_y) > (y_top - y_bot) * 0.004:
            main_ax.plot(
                [right_end, label_x - 0.15],
                [cand.target_y, placed_y],
                color="#5C667A",
                linestyle=":",
                linewidth=0.7,
                zorder=5,
            )
        main_ax.text(
            label_x,
            placed_y,
            cand.text,
            color=cand.color,
            fontsize=6.9,
            fontweight="bold",
            ha="left",
            va="center",
            bbox={
                "boxstyle": "round,pad=0.18",
                "facecolor": "#1E222D",
                "edgecolor": cand.color,
                "alpha": 0.92,
                "lw": 0.7,
            },
            zorder=7,
        )

    # Clean Top Header + External Legend Strip Above Plot
    chg_sign = "+" if pct_chg >= 0 else ""
    hdr_main = f"{symbol}  ·  {timeframe}  ·  {format_instrument_price(symbol, last_close)} ({chg_sign}{pct_chg:.2f}%)"
    ohlc_sub = (
        f"O {format_instrument_price(symbol, last_open)}   "
        f"H {format_instrument_price(symbol, last_high)}   "
        f"L {format_instrument_price(symbol, last_low)}   "
        f"C {format_instrument_price(symbol, last_close)}"
    )
    fig.text(0.04, 0.955, hdr_main, color="#EAECEF", fontsize=11, fontweight="bold", ha="left", va="top")
    fig.text(0.04, 0.918, ohlc_sub, color="#9598A1", fontsize=8.2, ha="left", va="top")

    legend_handles: list[Any] = []
    for period in sorted(visible_emas):
        col_hex, _ = _EMA_STYLES.get(period, ("#F5B700", 1.2))
        legend_handles.append(mlines.Line2D([], [], color=col_hex, lw=1.4, label=f"EMA {period}"))
    if rendered_obs:
        legend_handles.append(patches.Patch(facecolor="#26A69A", edgecolor="#26A69A", alpha=0.45, label="Bull/Bear OB"))
    if rendered_fvgs:
        legend_handles.append(
            patches.Patch(facecolor="#00BFA5", edgecolor="#FF9100", linestyle="--", alpha=0.45, label="FVG")
        )
    if rendered_sbs:
        legend_handles.append(mlines.Line2D([], [], color="#9598A1", linestyle="-.", lw=1.1, label="BOS/CHoCH"))
    if legend_handles:
        fig.legend(
            handles=legend_handles,
            loc="upper right",
            bbox_to_anchor=(0.88, 0.955),
            frameon=False,
            labelcolor="#D1D4DC",
            fontsize=7.6,
            ncol=len(legend_handles),
        )

    # Clean evenly-spaced x-ticks on bottom visible axis
    bottom_ax = axlist[-1]
    bottom_ax.set_xlim(-0.5, right_end + gutter_bars)
    if n_bars >= 6:
        tick_idxs = [int(round(v)) for v in np.linspace(0, n_bars - 1, 6)]
        fmt = "%Y-%m-%d" if timeframe.upper() in ("D1", "W1") else "%m-%d %H:%M"
        bottom_ax.set_xticks(tick_idxs)
        bottom_ax.set_xticklabels([_fmt_tick(raw_naive[i], fmt) for i in tick_idxs], rotation=0, ha="center")

    manifest: dict[str, Any] = {
        "symbol": symbol,
        "timeframe": timeframe,
        "candles_plotted": n_bars,
        "last_close": last_close,
        "emas_plotted": sorted(visible_emas.keys()),
        "rendered_obs": rendered_obs,
        "rendered_fvgs": rendered_fvgs,
        "rendered_structure_breaks": rendered_sbs,
        "rendered_swings_count": rendered_swings,
    }
    caption = _format_manifest_caption(symbol, timeframe, manifest)

    png_bytes_buf = io.BytesIO()
    fig.savefig(png_bytes_buf, format="png", dpi=130, bbox_inches="tight", facecolor=fig.get_facecolor())
    saved_path: Optional[str] = None
    raw_png = png_bytes_buf.getvalue()

    if save_to_disk:
        from monika.core.paths import get_data_dir
        import monika.core.primitives.clock as clock

        out_dir = get_data_dir() / "charts"
        out_dir.mkdir(parents=True, exist_ok=True)
        ts_str = clock.now().strftime("%Y%m%d_%H%M%S")
        saved_path = str(out_dir / f"{symbol}_{timeframe}_{ts_str}.png")
        with open(saved_path, "wb") as f:
            f.write(raw_png)

    plt.close(fig)
    plt.close("all")

    out_buf = AnnotatedChartBuffer(raw_png, caption=caption, manifest=manifest)
    out_buf.seek(0)
    return out_buf, saved_path


__all__ = [
    "AnnotatedChartBuffer",
    "TV_DARK_STYLE",
    "generate_institutional_smc_chart",
]
