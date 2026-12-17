"""
Chart Generation, Regime, Calendar, and Backtest Task Controllers for Telegram.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import html
import inspect
import logging
from typing import Any, cast

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.core.streaming.markup_sanitizer import render_unicode_table
from monika.interfaces.telegram.controllers.common import (
    authorized_admin_only,
    record_command_reply_outbound,
    track_task,
)

logger = logging.getLogger(__name__)


async def cmd_chart(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.UPLOAD_PHOTO)

    args = ctx.args or []
    sym = args[0].strip().upper().replace("/", "") if args else "XAUUSD"
    tf = args[1].strip().upper() if len(args) > 1 else "H1"

    try:
        from monika.application.analytics.chart_generator import generate_candlestick_chart_async
        from monika.application.services.telegram_command_service import TelegramCommandService

        ohlcv_res = await TelegramCommandService.get_ohlcv_and_smc_data(sym, tf, include_smc=False, limit=80)
        rows = list(ohlcv_res.get("rows") or [])
        warmup_rows = list(ohlcv_res.get("warmup_rows") or rows)

        if not rows and bot.execution_service and hasattr(bot.execution_service, "mt5_client"):
            client = bot.execution_service.mt5_client
            if not hasattr(client, "copy_rates_from_pos") and inspect.iscoroutinefunction(
                getattr(client, "get_ohlcv", None)
            ):
                ohlcv_df = await client.get_ohlcv(sym, tf, count=80)
                if ohlcv_df is not None and not ohlcv_df.empty:
                    raw_rates = list(ohlcv_df.itertuples(index=True))
                    rows = raw_rates
                    warmup_rows = raw_rates
            elif hasattr(client, "copy_rates_from_pos"):
                raw_rates = await asyncio.to_thread(client.copy_rates_from_pos, sym, tf, 0, 80)
                if raw_rates:
                    rows = raw_rates
                    warmup_rows = raw_rates

        if not rows or len(rows) < 2:
            await update.message.reply_text(
                f"OHLCV data for <code>{html.escape(sym)}</code> ({html.escape(tf)}) is unavailable in the database or MT5 broker.",
                parse_mode=ParseMode.HTML,
            )
            return

        def _row_to_dict(r: Any) -> dict[str, Any]:
            return {
                "timestamp": getattr(r, "timestamp", getattr(r, "time", getattr(r, "Index", None))),
                "open": float(getattr(r, "open", 0.0)),
                "high": float(getattr(r, "high", 0.0)),
                "low": float(getattr(r, "low", 0.0)),
                "close": float(getattr(r, "close", 0.0)),
                "volume": float(getattr(r, "volume", getattr(r, "tick_volume", 0.0))),
            }

        ohlcv_data = [_row_to_dict(r) for r in rows]
        warmup_data = [_row_to_dict(r) for r in warmup_rows]
        buf = await generate_candlestick_chart_async(ohlcv_data, symbol=sym, timeframe=tf, ema_warmup_ohlcv=warmup_data)
        buf.seek(0)
        raw_cap = getattr(buf, "caption", "") or (
            f"<b>Candlestick Chart · {html.escape(sym)} ({html.escape(tf)})</b>\n{len(ohlcv_data)} bars · Moving Averages (20, 50)"
        )
        caption_txt = str(raw_cap)[:1024]
        await update.message.reply_photo(
            photo=buf,
            caption=caption_txt,
            parse_mode=ParseMode.HTML,
        )
        await record_command_reply_outbound(
            update,
            command="chart",
            text=caption_txt,
            category="chart_artifact",
            metadata={"symbol": sym, "timeframe": tf, "manifest": getattr(buf, "manifest", {})},
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(f"Error generating /chart for {sym}: {exc}", exc_info=True)
        await update.message.reply_text(
            f"Failed to generate chart for {html.escape(sym)}: {html.escape(str(exc))}", parse_mode=ParseMode.HTML
        )


async def cmd_smc(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.UPLOAD_PHOTO)

    args = ctx.args or []
    sym = args[0].strip().upper().replace("/", "") if args else "XAUUSD"
    tf = args[1].strip().upper() if len(args) > 1 else "H1"

    try:
        from monika.application.analytics.chart_generator import generate_smc_candlestick_chart
        from monika.application.services.telegram_command_service import TelegramCommandService

        smc_res = await TelegramCommandService.get_ohlcv_and_smc_data(sym, tf, include_smc=True, limit=80)
        rows = list(smc_res.get("rows") or [])
        warmup_rows = list(smc_res.get("warmup_rows") or rows)
        fvg_list = list(smc_res.get("fvg_list") or [])
        ob_list = list(smc_res.get("ob_list") or [])
        swing_points = list(smc_res.get("swing_points") or [])
        structure_breaks = list(smc_res.get("structure_breaks") or [])

        if not rows or len(rows) < 2:
            await update.message.reply_text(
                f"OHLCV data for <code>{html.escape(sym)}</code> ({html.escape(tf)}) is unavailable for SMC mapping.",
                parse_mode=ParseMode.HTML,
            )
            return

        def _row_to_dict(r: Any) -> dict[str, Any]:
            return {
                "timestamp": getattr(r, "timestamp", getattr(r, "time", None)),
                "open": float(getattr(r, "open", 0.0)),
                "high": float(getattr(r, "high", 0.0)),
                "low": float(getattr(r, "low", 0.0)),
                "close": float(getattr(r, "close", 0.0)),
                "volume": float(getattr(r, "volume", getattr(r, "tick_volume", 0.0))),
            }

        ohlcv_data = [_row_to_dict(r) for r in rows]
        warmup_data = [_row_to_dict(r) for r in warmup_rows]
        buf, _ = await asyncio.to_thread(
            generate_smc_candlestick_chart,
            ohlcv_data,
            symbol=sym,
            timeframe=tf,
            fvg_list=fvg_list,
            swing_points=swing_points,
            order_blocks=ob_list,
            structure_breaks=structure_breaks,
            show_ma=(20, 50, 200),
            ema_warmup_ohlcv=warmup_data,
            save_to_disk=False,
        )
        buf.seek(0)
        raw_cap = getattr(buf, "caption", "") or (
            f"<b>Smart Money Concepts (SMC) · {html.escape(sym)} ({html.escape(tf)})</b>\n"
            f"• Order Blocks Detected: {len(ob_list)}\n"
            f"• Fair Value Gaps (FVG): {len(fvg_list)}\n"
            "<i>Solid Teal/Red: OB · Dashed Aqua/Orange: FVG · Dotted: BOS/CHoCH</i>"
        )
        caption_txt = str(raw_cap)[:1024]
        await update.message.reply_photo(
            photo=buf,
            caption=caption_txt,
            parse_mode=ParseMode.HTML,
        )
        await record_command_reply_outbound(
            update,
            command="smc",
            text=caption_txt,
            category="chart_artifact",
            metadata={"symbol": sym, "timeframe": tf, "manifest": getattr(buf, "manifest", {})},
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(f"Error generating /smc for {sym}: {exc}", exc_info=True)
        await update.message.reply_text(
            f"Failed to generate SMC chart for {html.escape(sym)}: {html.escape(str(exc))}", parse_mode=ParseMode.HTML
        )


async def cmd_regime(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)

    symbol = ctx.args[0].upper().strip() if ctx.args else "XAUUSD"
    await update.message.reply_text(
        f"Analyzing market regime for <b>{html.escape(symbol)}</b>...", parse_mode=ParseMode.HTML
    )
    from monika.application.services.telegram_command_service import TelegramCommandService

    snap = await TelegramCommandService.get_regime_snapshot(symbol, bot.settings)
    vix_val = snap.get("vix_val")
    vol_ratio = snap.get("vol_ratio")
    adx = snap.get("adx")
    table = render_unicode_table(
        ["Dimension", "Reading"],
        [
            ["Composite Regime", str(snap.get("regime", "UNKNOWN"))],
            ["Signal Quality", f"{snap.get('quality', 0.0):.2f}"],
            ["ADX Trend", f"{adx}" if adx is not None else "N/A"],
            ["Volatility Ratio", f"{vol_ratio:.2f}" if vol_ratio else "N/A"],
            ["VIX Index", f"{vix_val:.2f}" if vix_val is not None else "N/A"],
            ["Macro Sentiment", str(snap.get("macro_sentiment", "neutral")).upper()],
        ],
        align=["l", "r"],
    )
    regime_text = f"<b>● MARKET REGIME &amp; VOLATILITY · {html.escape(symbol)}</b>\n<pre>{html.escape(table)}</pre>"
    await update.message.reply_text(
        regime_text,
        parse_mode=ParseMode.HTML,
    )
    await record_command_reply_outbound(update, command="regime", text=regime_text, metadata={"symbol": symbol})


@authorized_admin_only
async def cmd_backtest(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    days = 30
    mode = "full"
    equity = 10000.0
    if ctx.args:
        try:
            days = int(ctx.args[0])
            if days <= 0 or days > 365:
                await update.message.reply_text("Days parameter must be between 1 and 365.")
                return
        except ValueError:
            await update.message.reply_text(
                "Invalid format. Example: <code>/backtest 30 [mode] [equity]</code>", parse_mode=ParseMode.HTML
            )
            return
        if len(ctx.args) > 1 and ctx.args[1].lower() in ("full", "replay", "walk_forward", "langgraph_parity"):
            mode = ctx.args[1].lower()
        if len(ctx.args) > 2:
            try:
                equity = float(ctx.args[2])
            except ValueError as exc:
                logger.debug("Ignoring invalid chart equity argument %r: %s", ctx.args[2], exc)

    await update.message.reply_text(
        f"<b>● POINT-IN-TIME BACKTEST STARTED ({days}D)</b>\n\n"
        "Running in the background. You will receive a performance summary once complete.",
        parse_mode=ParseMode.HTML,
    )
    coro = (
        bot._run_backtest_and_notify(update, days)
        if (mode == "full" and equity == 10000.0)
        else bot._run_backtest_and_notify(update, days, mode=mode, initial_equity=equity)
    )
    track_task(bot, asyncio.create_task(coro))


async def run_backtest_and_notify(
    bot: Any, update: Update, days: int, mode: str = "full", initial_equity: float = 10000.0
) -> None:
    if not update.message:
        return
    try:
        from monika.application.backtest.point_in_time_engine import BacktestMode, PointInTimeBacktestEngine
        from monika.application.backtest.walk_forward_engine import WalkForwardEngine

        end_time = datetime.now(timezone.utc)
        start_time = end_time - timedelta(days=days)
        if mode == "walk_forward":
            result = await WalkForwardEngine(
                start_date=start_time, end_date=end_time, settings=bot.settings, mode="full"
            ).run()
            msg = (
                f"<b>● WALK-FORWARD OPTIMIZATION COMPLETE</b>\n\n"
                f"• Overall WFE: <b>{result.overall_wfe:.2f}</b>\n"
                f"• IS Sharpe: {result.aggregate_is_sharpe:.2f}\n• OOS Sharpe: {result.aggregate_oos_sharpe:.2f}\n"
                f"• OOS Trades: {result.total_oos_trades}\n"
                f"• Overfit Risk: {'▲ YES' if result.is_overfit else '● NO'}\n"
            )
            await update.message.reply_text(msg, parse_mode=ParseMode.HTML)
            return

        bt_mode: BacktestMode = (
            cast(BacktestMode, mode) if mode in ("full", "replay", "langgraph_parity", "graph") else "full"
        )
        engine = PointInTimeBacktestEngine(
            start_time, end_time, bot.settings, mode=bt_mode, initial_equity=initial_equity
        )
        run_record = await engine.run()

        by_symbol: dict[str, dict[str, Any]] = {}
        for t in engine.trades:
            bucket = by_symbol.setdefault(t.symbol, {"trades": 0, "wins": 0, "total_pnl": 0.0})
            bucket["trades"] += 1
            if (t.pnl_pct or 0) > 0:
                bucket["wins"] += 1
            bucket["total_pnl"] += t.pnl_pct or 0
        for data in by_symbol.values():
            data["win_rate"] = round((data["wins"] / data["trades"]) * 100, 2)

        total_pnl_pct = (
            ((run_record.final_equity - run_record.initial_equity) / run_record.initial_equity) * 100
            if (run_record.initial_equity and run_record.final_equity is not None and run_record.initial_equity > 0)
            else 0.0
        )
        msg = (
            f"<b>● BACKTEST COMPLETE ({days}D)</b>\n\n<b>Performance Summary</b>\n"
            f"Total trades: {run_record.total_trades}\nWin rate: {float(run_record.win_rate or 0.0):.2f}%\n"
        )
        if isinstance(getattr(run_record, "profit_factor", None), (int, float)):
            msg += f"Profit Factor: {run_record.profit_factor:.2f}\n"
        if isinstance(getattr(run_record, "sharpe_ratio", None), (int, float)):
            msg += f"Sharpe (Ann): {run_record.sharpe_ratio:.2f}\n"
        if isinstance(getattr(run_record, "max_drawdown_pct", None), (int, float)):
            msg += f"Max Drawdown: {run_record.max_drawdown_pct:.2f}%\n"
        msg += f"Total PnL: {total_pnl_pct:+.2f}%\n\n<b>By Symbol:</b>\n"
        for sym, data in by_symbol.items():
            msg += f"• {html.escape(sym)}: {data['trades']} trades, {data['win_rate']}% WR, {data['total_pnl']:+.2f}% PnL\n"
        await update.message.reply_text(msg, parse_mode=ParseMode.HTML)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error(f"Backtest error: {e}", exc_info=True)
        await update.message.reply_text(f"Backtest failed: {e}")


async def cmd_calendar(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    from monika.application.services.telegram_command_service import TelegramCommandService

    currency = ctx.args[0].upper() if ctx.args else None
    try:
        events = await TelegramCommandService.get_upcoming_calendar_36h(currency)
        if not events:
            filter_txt = f" for {currency}" if currency else ""
            await update.message.reply_text(
                f"No significant economic calendar events in the next 36 hours{filter_txt}."
            )
            return
        rows: list[list[str]] = []
        for e in events:
            imp_raw = (e.impact or "").lower()
            tier = "HIGH" if imp_raw == "high" else ("MED" if imp_raw == "medium" else "LOW")
            t_str = e.event_time.strftime("%d %b %H:%M") if e.event_time else "TBD"
            extra_parts: list[str] = []
            if e.forecast:
                extra_parts.append(f"F:{e.forecast}")
            if e.actual:
                extra_parts.append(f"A:{e.actual}")
            label = str(e.event_name or "")[:28]
            if extra_parts:
                label = f"{label} ({' '.join(extra_parts)})"
            rows.append([t_str, str(e.currency or ""), tier, label])
        table = render_unicode_table(["UTC", "CCY", "Tier", "Event"], rows, align=["l", "l", "l", "l"])
        cal_text = f"<b>● ECONOMIC CALENDAR · NEXT 36H</b>\n<pre>{html.escape(table)}</pre>"
        await update.message.reply_text(
            cal_text,
            parse_mode=ParseMode.HTML,
        )
        await record_command_reply_outbound(update, command="calendar", text=cal_text)
    except Exception as e:
        logger.error(f"Error fetching calendar: {e}", exc_info=True)
        await update.message.reply_text(f"Failed to load economic calendar: {e}")
