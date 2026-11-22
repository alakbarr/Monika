"""
Chart Generation, Regime, Calendar, and Backtest Task Controllers for Telegram.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import html
import logging
from typing import Any, cast

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.interfaces.telegram.controllers.common import authorized_admin_only, track_task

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

        if not rows and bot.execution_service and hasattr(bot.execution_service, "mt5_client"):
            client = bot.execution_service.mt5_client
            if hasattr(client, "copy_rates_from_pos"):
                raw_rates = await asyncio.to_thread(client.copy_rates_from_pos, sym, tf, 0, 80)
                if raw_rates:
                    rows = raw_rates

        if not rows or len(rows) < 2:
            await update.message.reply_text(
                f"[PERINGATAN] Data OHLCV untuk <code>{html.escape(sym)}</code> ({html.escape(tf)}) belum tersedia di database atau broker MT5.",
                parse_mode=ParseMode.HTML,
            )
            return

        ohlcv_data = [
            {
                "timestamp": getattr(r, "timestamp", getattr(r, "time", None)),
                "open": float(getattr(r, "open", 0.0)),
                "high": float(getattr(r, "high", 0.0)),
                "low": float(getattr(r, "low", 0.0)),
                "close": float(getattr(r, "close", 0.0)),
                "volume": float(getattr(r, "volume", getattr(r, "tick_volume", 0.0))),
            }
            for r in rows
        ]
        buf = await generate_candlestick_chart_async(ohlcv_data, symbol=sym, timeframe=tf)
        buf.seek(0)
        await update.message.reply_photo(
            photo=buf,
            caption=f"📊 <b>Candlestick Chart: {html.escape(sym)} ({html.escape(tf)})</b>\nTotal: {len(ohlcv_data)} candles | Moving Averages (20, 50)",
            parse_mode=ParseMode.HTML,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(f"Error generating /chart for {sym}: {exc}", exc_info=True)
        await update.message.reply_text(
            f"[GAGAL] Gagal membuat grafik {html.escape(sym)}: {html.escape(str(exc))}", parse_mode=ParseMode.HTML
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
        fvg_list = list(smc_res.get("fvg_list") or [])
        ob_list = list(smc_res.get("ob_list") or [])

        if not rows or len(rows) < 2:
            await update.message.reply_text(
                f"[PERINGATAN] Data OHLCV untuk <code>{html.escape(sym)}</code> ({html.escape(tf)}) belum tersedia untuk pemetaan SMC.",
                parse_mode=ParseMode.HTML,
            )
            return

        ohlcv_data = [
            {
                "timestamp": getattr(r, "timestamp", getattr(r, "time", None)),
                "open": float(getattr(r, "open", 0.0)),
                "high": float(getattr(r, "high", 0.0)),
                "low": float(getattr(r, "low", 0.0)),
                "close": float(getattr(r, "close", 0.0)),
                "volume": float(getattr(r, "volume", getattr(r, "tick_volume", 0.0))),
            }
            for r in rows
        ]
        buf, _ = await asyncio.to_thread(
            generate_smc_candlestick_chart,
            ohlcv_data,
            symbol=sym,
            timeframe=tf,
            fvg_list=fvg_list,
            order_blocks=ob_list,
            save_to_disk=False,
        )
        buf.seek(0)
        await update.message.reply_photo(
            photo=buf,
            caption=(
                f"🏛️ <b>Smart Money Concepts (SMC): {html.escape(sym)} ({html.escape(tf)})</b>\n"
                f"• Order Blocks Terdeteksi: {len(ob_list)}\n"
                f"• Fair Value Gaps (FVG): {len(fvg_list)}\n"
                "<i>Kotak hijau: Demand/Bullish | Kotak merah: Supply/Bearish</i>"
            ),
            parse_mode=ParseMode.HTML,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(f"Error generating /smc for {sym}: {exc}", exc_info=True)
        await update.message.reply_text(
            f"[GAGAL] Gagal membuat grafik SMC {html.escape(sym)}: {html.escape(str(exc))}", parse_mode=ParseMode.HTML
        )


async def cmd_regime(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)

    symbol = ctx.args[0].upper().strip() if ctx.args else "XAUUSD"
    await update.message.reply_text(
        f"[TELUSURI] Menganalisis rezim pasar untuk *{symbol}*...", parse_mode=ParseMode.MARKDOWN
    )
    from monika.application.services.telegram_command_service import TelegramCommandService

    snap = await TelegramCommandService.get_regime_snapshot(symbol, bot.settings)
    vix_val = snap.get("vix_val")
    vol_ratio = snap.get("vol_ratio")
    adx = snap.get("adx")
    lines = [
        f"[LAPORAN] *Rezim Pasar & Volatilitas* — `{symbol}`",
        f"• *Rezim Komposit:* `{snap.get('regime', 'UNKNOWN')}`",
        f"• *Kualitas Sinyal:* `{snap.get('quality', 0.0):.2f}`",
        f"• *ADX Trend Strength:* `{adx if adx is not None else 'N/A'}`",
        f"• *Rasio Ekspansi Volatilitas:* `{vol_ratio:.2f}`" if vol_ratio else "• *Rasio Volatilitas:* `N/A`",
        f"• *VIX Indeks:* `{f'{vix_val:.2f}' if vix_val is not None else 'N/A'}`",
        f"• *Sentimen Makro Global:* `{str(snap.get('macro_sentiment', 'neutral')).upper()}`",
    ]
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)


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
                await update.message.reply_text("[GAGAL] Parameter hari harus antara 1 dan 365.")
                return
        except ValueError:
            await update.message.reply_text(
                "[GAGAL] Format salah. Contoh: `/backtest 30 [mode] [equity]`", parse_mode=ParseMode.MARKDOWN
            )
            return
        if len(ctx.args) > 1 and ctx.args[1].lower() in ("full", "replay", "walk_forward", "langgraph_parity"):
            mode = ctx.args[1].lower()
        if len(ctx.args) > 2:
            try:
                equity = float(ctx.args[2])
            except ValueError:
                logging.getLogger("monika.suppressed").debug("suppressed")

    await update.message.reply_text(
        f"[MEMPROSES] *Memulai Point-in-Time Backtest ({days} hari)...*\n\n"
        "Proses berjalan di background. Anda akan menerima notifikasi ringkasan setelah selesai.",
        parse_mode=ParseMode.MARKDOWN,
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
                f"[BERHASIL] <b>Walk-Forward Optimization Selesai!</b>\n\n"
                f"Overall WFE: <b>{result.overall_wfe:.2f}</b>\n"
                f"IS Sharpe: {result.aggregate_is_sharpe:.2f}\nOOS Sharpe: {result.aggregate_oos_sharpe:.2f}\n"
                f"OOS Trades: {result.total_oos_trades}\n"
                f"Overfit: {'[PERINGATAN] YES' if result.is_overfit else '[BERHASIL] NO'}\n"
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
            f"[BERHASIL] <b>Backtest {days} hari Selesai!</b>\n\n<b>[LAPORAN] PERFORMANCE REPORT:</b>\n"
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
        await update.message.reply_text(f"[GAGAL] Backtest gagal: {e}")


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
            filter_txt = f" untuk {currency}" if currency else ""
            await update.message.reply_text(
                f"[INFORMASI] Tidak ada event kalender signifikan dalam 36 jam ke depan{filter_txt}."
            )
            return
        lines = ["[KALENDER] <b>Jadwal Kalender Ekonomi Makro (Next 36h):</b>\n"]
        for e in events:
            impact_emoji = (
                "[KRITIS]"
                if (e.impact or "").lower() == "high"
                else "[WASPADA]"
                if (e.impact or "").lower() == "medium"
                else "[NONAKTIF]"
            )
            t_str = e.event_time.strftime("%d %b %H:%M UTC") if e.event_time else "TBD"
            act = f" | Act: {html.escape(str(e.actual))}" if e.actual else ""
            fcst = f" | Fct: {html.escape(str(e.forecast))}" if e.forecast else ""
            lines.append(
                f"{impact_emoji} <b>[{html.escape(str(e.currency))}]</b> {html.escape(str(e.event_name))}\n"
                f"   [WAKTU] <code>{t_str}</code>{fcst}{act}"
            )
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Error fetching calendar: {e}", exc_info=True)
        await update.message.reply_text(f"[GAGAL] Gagal memuat kalender ekonomi: {e}")
