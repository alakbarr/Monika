"""
Account Inspection, Background Tasks, Audit Trail, Tearsheet, and Weekly Report Handlers.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

logger = logging.getLogger(__name__)


async def cmd_account(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Menampilkan detail balance, equity, margin, free margin, margin level (/account)."""
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    if not bot.execution_service or not hasattr(bot.execution_service, "mt5"):
        await update.message.reply_text("[PERINGATAN] MT5 Client tidak terhubung.")
        return

    try:
        acc = await bot.execution_service.mt5.get_account_info()
        if not acc:
            await update.message.reply_text("[PERINGATAN] Gagal mengambil informasi akun MT5.")
            return

        login = acc.get("login", "-")
        server = acc.get("server", "-")
        currency = acc.get("currency", "USD")
        balance = acc.get("balance", 0.0)
        equity = acc.get("equity", 0.0)
        margin = acc.get("margin", 0.0)
        free_margin = acc.get("margin_free", 0.0)
        margin_level = acc.get("margin_level", 0.0)
        leverage = acc.get("leverage", 1)

        health = (
            "[AKTIF] SEHAT"
            if margin_level == 0 or margin_level >= 300
            else ("[WASPADA] PERHATIAN" if margin_level >= 200 else "[KRITIS] KRITIS")
        )

        text = (
            f"[BANK] *DETAIL AKUN MT5*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"• *Login:* `{login}` ({server})\n"
            f"• *Currency:* `{currency}` | *Leverage:* `1:{leverage}`\n\n"
            f"• *Balance:* `${balance:,.2f}`\n"
            f"• *Equity:* `${equity:,.2f}`\n"
            f"• *Margin Terpakai:* `${margin:,.2f}`\n"
            f"• *Free Margin:* `${free_margin:,.2f}`\n"
            f"• *Margin Level:* `{margin_level:.1f}%` [{health}]\n"
            f"━━━━━━━━━━━━━━━━━━━━"
        )
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        logger.error(f"Error handling /account: {e}", exc_info=True)
        await update.message.reply_text(f"[GAGAL] Error: {e}")


async def cmd_tasks(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Menampilkan tabel status background worker / monitors (/tasks)."""
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    try:
        from monika.application.agent.task_registry import TaskRegistry

        table_md = TaskRegistry.get_formatted_status_table(getattr(bot, "task_registry", None))
        await update.message.reply_text(table_md, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        logger.error(f"Error handling /tasks: {e}", exc_info=True)
        await update.message.reply_text(f"[GAGAL] Error mengambil status background tasks: {e}")


async def cmd_audit(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Jejak audit penalaran trade dan event lifecycle."""
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)

    from monika.application.services.telegram_command_service import TelegramCommandService

    ticket_arg = int(ctx.args[0]) if ctx.args and ctx.args[0].isdigit() else None
    audit_data = await TelegramCommandService.get_audit_trail(ticket=ticket_arg)

    if ticket_arg:
        if not audit_data["found"]:
            await update.message.reply_text(f"[GAGAL] Posisi dengan ticket *#{ticket_arg}* tidak ditemukan.")
            return
        pos = audit_data["pos"]
        analysis = audit_data["analysis"]
        lines = [
            f"[LOG] *Audit Trail — Ticket #{ticket_arg}*",
            f"• Simbol: `{pos.symbol}` | Side: `{pos.direction}` | Lot: `{pos.volume}`",
            f"• Entry: `{pos.entry_price}` | SL: `{pos.sl}` | TP: `{pos.tp}`",
            f"• Status: `{pos.status}` | PnL: `${pos.pnl:,.2f}`"
            if pos.pnl is not None
            else f"• Status: `{pos.status}`",
            f"• Waktu Buka: `{pos.opened_at.strftime('%Y-%m-%d %H:%M:%S UTC')}`" if pos.opened_at else "",
        ]
        if analysis:
            lines.extend(
                [
                    "\n[KEYAKINAN] *AI Reasoning:*",
                    f"• Confluence Score: `{analysis.confluence_score}`",
                    f"• Confidence: `{analysis.confidence:.0%}`",
                    f"• Regime: `{analysis.market_regime_at_analysis or 'N/A'}`",
                    f"• Rasional: _{analysis.rationale[:250]}..._" if analysis.rationale else "",
                ]
            )
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
    else:
        positions = audit_data.get("positions", [])
        if not positions:
            await update.message.reply_text("[INFORMASI] Belum ada riwayat posisi untuk diaudit.")
            return
        lines = ["[LOG] *Audit 5 Posisi Terakhir:*"]
        for p in positions:
            pnl_str = f"+${p.pnl:,.2f}" if p.pnl and p.pnl >= 0 else f"-${abs(p.pnl or 0):,.2f}"
            lines.append(f"• `#{p.mt5_ticket or p.id}` {p.symbol} {p.direction} {p.volume}L — {p.status} ({pnl_str})")
        lines.append("\nKetik `/audit <ticket>` untuk detail lengkap satu posisi.")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)


async def cmd_tearsheet(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    days = 30
    if ctx.args and len(ctx.args) > 0:
        try:
            days = max(1, int(ctx.args[0]))
        except ValueError:
            days = 30

    from monika.application.services.telegram_command_service import TelegramCommandService
    from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

    try:
        trades = await TelegramCommandService.get_tearsheet_trades(days=days)
        if not trades:
            await update.message.reply_text(f"[INFORMASI] Belum ada trade closed dalam {days} hari terakhir.")
            return

        tearsheet = QuantTearsheetGenerator.generate_from_trades(trades)
        html_text = tearsheet.to_telegram_html()
        for chunk in bot._chunk_text(html_text, is_html=True):
            await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)

        try:
            from monika.application.analytics.chart_generator import generate_equity_curve_chart

            trade_records = []
            for t in trades:
                t_time = getattr(t, "closed_at", getattr(t, "opened_at", None))
                pnl_val = float(getattr(t, "pnl", getattr(t, "realized_pnl", 0.0)) or 0.0)
                trade_records.append({"time": t_time, "pnl": pnl_val})
            if trade_records:
                chart_buf, _ = await asyncio.to_thread(
                    generate_equity_curve_chart,
                    trade_records,
                    title=f"Portfolio Performance & Drawdown ({days}D)",
                    save_to_disk=False,
                )
                chart_buf.seek(0)
                await update.message.reply_photo(
                    photo=chart_buf, caption=f"📈 Equity Curve & Drawdown Profile ({days}D)"
                )
        except Exception as chart_err:
            logger.debug(f"Equity chart generation omitted: {chart_err}")
    except Exception as e:
        logger.error(f"Error executing /tearsheet: {e}")
        await update.message.reply_text(f"[GAGAL] Error generating tearsheet: {e}")


async def cmd_report(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_weekly_report()
    for chunk in bot._chunk_text(text):
        await update.message.reply_text(chunk, parse_mode=ParseMode.MARKDOWN)
