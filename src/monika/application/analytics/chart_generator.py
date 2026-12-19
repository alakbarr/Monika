# ==============================================================================
# File: utils/chart_generator.py
# ==============================================================================

"""
Generator Grafik Candlestick Headless (PNG) menggunakan mplfinance.

Mendukung ekspor langsung ke in-memory buffer (io.BytesIO) untuk dikirim
melalui Telegram Bot via send_photo() tanpa perlu I/O disk.
Gaya tampilan gelap (dark theme) yang selaras dengan terminal trading.
"""

import io
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    DARK_STYLE: Any

import pandas as pd

from monika.application.analytics._institutional_chart_renderer import (
    AnnotatedChartBuffer,
    generate_institutional_smc_chart,
)

logger = logging.getLogger("TradingAgent.ChartGenerator")


def __getattr__(name: str) -> Any:
    if name == "DARK_STYLE":
        from monika.application.analytics._institutional_chart_renderer import _get_tv_dark_style

        val = _get_tv_dark_style()
        globals()["DARK_STYLE"] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def generate_candlestick_chart(
    ohlcv_rows: list[dict] | pd.DataFrame | None,
    symbol: str,
    timeframe: str = "H1",
    show_volume: bool = True,
    show_ma: tuple = (20, 50),
    indicators: dict | None = None,
    *,
    ema_warmup_ohlcv: list[dict] | pd.DataFrame | None = None,
) -> io.BytesIO:
    """Render dark-theme TradingView-style candlestick chart with EMA overlays to in-memory PNG."""
    buf, _ = generate_institutional_smc_chart(
        ohlcv_rows,
        symbol=symbol,
        timeframe=timeframe,
        show_volume=show_volume,
        show_ma=tuple(int(p) for p in (show_ma or ())),
        indicators=indicators,
        ema_warmup_ohlcv=ema_warmup_ohlcv,
        save_to_disk=False,
    )
    logger.debug(f"Candlestick chart generated: {symbol} {timeframe}, size={buf.getbuffer().nbytes} bytes")
    return buf


async def generate_candlestick_chart_async(
    ohlcv_rows: list[dict],
    symbol: str,
    timeframe: str = "H1",
    show_volume: bool = True,
    show_ma: tuple = (20, 50),
    indicators: dict | None = None,
    *,
    ema_warmup_ohlcv: list[dict] | pd.DataFrame | None = None,
) -> io.BytesIO:
    """Async wrapper non-blocking untuk eksekusi render grafik di thread terpisah."""
    import asyncio

    return await asyncio.to_thread(
        generate_candlestick_chart,
        ohlcv_rows,
        symbol,
        timeframe=timeframe,
        show_volume=show_volume,
        show_ma=show_ma,
        indicators=indicators,
        ema_warmup_ohlcv=ema_warmup_ohlcv,
    )


def generate_smc_candlestick_chart(
    ohlcv_rows: list[dict],
    symbol: str,
    timeframe: str = "H1",
    fvg_list: list[dict] | None = None,
    swing_points: list[dict] | None = None,
    order_blocks: list[dict] | None = None,
    volume_profile: dict | None = None,
    save_to_disk: bool = True,
    *,
    structure_breaks: list[dict] | None = None,
    show_ma: tuple = (20, 50, 200),
    ema_warmup_ohlcv: list[dict] | None = None,
) -> tuple[io.BytesIO, str | None]:
    """Render TradingView-dark candlestick chart with SMA-seeded EMAs and full SMC structure overlays."""
    return generate_institutional_smc_chart(
        ohlcv_rows,
        symbol=symbol,
        timeframe=timeframe,
        show_volume=True,
        show_ma=tuple(int(p) for p in (show_ma or ())),
        fvg_list=fvg_list,
        swing_points=swing_points,
        order_blocks=order_blocks,
        structure_breaks=structure_breaks,
        volume_profile=volume_profile,
        ema_warmup_ohlcv=ema_warmup_ohlcv,
        save_to_disk=save_to_disk,
    )


def generate_equity_curve_chart(
    records: list[dict],
    title: str = "Monika Portfolio Equity Curve",
    save_to_disk: bool = True,
) -> tuple[io.BytesIO, str | None]:
    """
    Renders a dark-themed portfolio equity curve with drawdown fill band.
    """

    if not records:
        from monika.core.native.rust_bridge import render_equity_png_f64

        png_empty = render_equity_png_f64(None, width=1000, height=500, title=title)
        if png_empty is not None:
            return io.BytesIO(png_empty), None
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(10, 5), facecolor="#131722")
        ax.set_facecolor("#131722")
        ax.text(0.5, 0.5, "No closed trades recorded yet", color="#888888", ha="center", va="center")
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=120, bbox_inches="tight", facecolor=fig.get_facecolor())
        buf.seek(0)
        plt.close(fig)
        return buf, None

    df = pd.DataFrame(records)
    if "time" in df.columns:
        df["time"] = pd.to_datetime(df["time"])
        df = df.sort_values("time").reset_index(drop=True)
    else:
        df["time"] = range(len(df))

    if "equity" not in df.columns and "pnl" in df.columns:
        initial = 10000.0
        df["equity"] = initial + df["pnl"].cumsum()

    equity = df["equity"].values
    from monika.core.native.rust_bridge import render_equity_png_f64

    png_bytes = render_equity_png_f64(equity, width=1200, height=640, title=title)
    if png_bytes is not None:
        buf = io.BytesIO(png_bytes)
        saved_path = None
        if save_to_disk:
            from monika.core.paths import get_data_dir
            import monika.core.primitives.clock as clock

            out_dir = get_data_dir() / "charts"
            out_dir.mkdir(parents=True, exist_ok=True)
            ts_str = clock.now().strftime("%Y%m%d_%H%M%S")
            saved_path = str(out_dir / f"equity_curve_{ts_str}.png")
            with open(saved_path, "wb") as f:
                f.write(png_bytes)
        return buf, saved_path

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    peak = pd.Series(equity).cummax()
    dd_pct = (equity - peak) / peak * 100.0

    fig, (ax_eq, ax_dd) = plt.subplots(
        2, 1, figsize=(10, 6), sharex=True, gridspec_kw={"height_ratios": [3, 1]}, facecolor="#131722"
    )
    ax_eq.set_facecolor("#131722")
    ax_dd.set_facecolor("#131722")

    x_vals = df["time"] if "time" in df.columns else range(len(df))

    # Plot Equity
    ax_eq.plot(x_vals, equity, color="#00e676", lw=1.8, label="Portfolio Equity ($)")
    ax_eq.plot(x_vals, peak, color="#ffffff", lw=0.8, ls="--", alpha=0.5, label="High Watermark")
    ax_eq.fill_between(x_vals, equity, peak, color="#ff5252", alpha=0.15)
    ax_eq.set_title(title, color="#ffffff", fontsize=11, fontweight="bold", pad=10)
    ax_eq.grid(True, color="#2a2e39", linestyle=":", alpha=0.6)
    ax_eq.tick_params(colors="#b2b5be", labelsize=8)
    ax_eq.legend(loc="upper left", facecolor="#1e222d", edgecolor="#2a2e39", labelcolor="#ffffff", fontsize=8)

    # Plot Drawdown
    ax_dd.plot(x_vals, dd_pct, color="#ff5252", lw=1.2)
    ax_dd.fill_between(x_vals, dd_pct, 0, color="#ff5252", alpha=0.35)
    ax_dd.set_ylabel("Drawdown %", color="#b2b5be", fontsize=8)
    ax_dd.grid(True, color="#2a2e39", linestyle=":", alpha=0.6)
    ax_dd.tick_params(colors="#b2b5be", labelsize=8)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=120, bbox_inches="tight", facecolor=fig.get_facecolor())
    buf.seek(0)

    saved_path = None
    if save_to_disk:
        from monika.core.paths import get_data_dir
        import monika.core.primitives.clock as clock

        out_dir = get_data_dir() / "charts"
        out_dir.mkdir(parents=True, exist_ok=True)
        ts_str = clock.now().strftime("%Y%m%d_%H%M%S")
        saved_path = str(out_dir / f"equity_curve_{ts_str}.png")
        with open(saved_path, "wb") as f:
            f.write(buf.getvalue())

    plt.close(fig)
    return buf, saved_path


from monika.application.analytics._workspace_chart_renderer import (
    generate_configured_workspace_chart,
    generate_configured_workspace_chart_async,
)

__all__ = [
    "AnnotatedChartBuffer",
    "DARK_STYLE",
    "generate_candlestick_chart",
    "generate_candlestick_chart_async",
    "generate_configured_workspace_chart",
    "generate_configured_workspace_chart_async",
    "generate_equity_curve_chart",
    "generate_institutional_smc_chart",
]
