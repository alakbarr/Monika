"""
Account Inspection, Background Tasks, Audit Trail, Tearsheet, and Weekly Report Handlers.
"""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.core.streaming.markup_sanitizer import render_unicode_table, sanitize_telegram_html
from monika.interfaces.telegram.controllers.common import chunk_html_for_bot, record_command_reply_outbound

logger = logging.getLogger(__name__)


async def cmd_account(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Display MT5 balance, equity, margin, free margin, and margin level (/account)."""
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    if not bot.execution_service or not hasattr(bot.execution_service, "mt5"):
        await update.message.reply_text("MT5 client is not connected.")
        return

    try:
        acc = await bot.execution_service.mt5.get_account_info()
        if not acc:
            await update.message.reply_text("Failed to fetch MT5 account information.")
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
            "● HEALTHY"
            if margin_level == 0 or margin_level >= 300
            else ("▲ CAUTION" if margin_level >= 200 else "▼ CRITICAL")
        )

        table = render_unicode_table(
            ["Account Metric", "Value"],
            [
                ["Login", f"{login} ({server})"],
                ["Currency / Lev", f"{currency} · 1:{leverage}"],
                ["Balance", f"${balance:,.2f}"],
                ["Equity", f"${equity:,.2f}"],
                ["Used Margin", f"${margin:,.2f}"],
                ["Free Margin", f"${free_margin:,.2f}"],
                ["Margin Level", f"{margin_level:.1f}% ({health})"],
            ],
            align=["l", "r"],
        )
        text = f"<b>● MT5 ACCOUNT OVERVIEW</b>\n<pre>{html.escape(table)}</pre>"
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
        await record_command_reply_outbound(update, command="account", text=text)
    except Exception as e:
        logger.error(f"Error handling /account: {e}", exc_info=True)
        await update.message.reply_text(f"Error retrieving account details: {e}")


async def cmd_tasks(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Display status table of background workers and monitors (/tasks)."""
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    try:
        from monika.application.agent.task_registry import TaskRegistry

        table_md = TaskRegistry.get_formatted_status_table(getattr(bot, "task_registry", None))
        await update.message.reply_text(sanitize_telegram_html(table_md), parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Error handling /tasks: {e}", exc_info=True)
        await update.message.reply_text(f"Error retrieving background task status: {e}")


async def cmd_audit(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Inspect trade reasoning audit trail and lifecycle events (/audit)."""
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)

    from monika.application.services.telegram_command_service import TelegramCommandService

    ticket_arg = int(ctx.args[0]) if ctx.args and ctx.args[0].isdigit() else None
    audit_data = await TelegramCommandService.get_audit_trail(ticket=ticket_arg)

    if ticket_arg:
        if not audit_data["found"]:
            await update.message.reply_text(
                f"Position with ticket <b>#{ticket_arg}</b> was not found.", parse_mode=ParseMode.HTML
            )
            return
        pos = audit_data["pos"]
        analysis = audit_data["analysis"]
        pnl_fmt = f"+${pos.pnl:,.2f}" if (pos.pnl is not None and pos.pnl >= 0) else f"-${abs(pos.pnl or 0):,.2f}"
        rows = [
            ["Symbol / Side", f"{pos.symbol} {pos.direction} ({pos.volume}L)"],
            ["Entry / SL / TP", f"{pos.entry_price} / {pos.sl} / {pos.tp}"],
            ["Status", f"{pos.status} ({pnl_fmt})" if pos.pnl is not None else str(pos.status)],
            ["Opened UTC", pos.opened_at.strftime("%Y-%m-%d %H:%M:%S UTC") if pos.opened_at else "N/A"],
        ]
        table = render_unicode_table(["Field", "Detail"], rows, align=["l", "r"])
        lines = [f"<b>● AUDIT TRAIL · TICKET #{ticket_arg}</b>", f"<pre>{html.escape(table)}</pre>"]
        if analysis:
            lines.append("\n<b>AI Reasoning</b>")
            lines.append(
                f"• Confluence: <code>{analysis.confluence_score}</code> · Confidence: <code>{analysis.confidence:.0%}</code> · "
                f"Regime: <code>{html.escape(str(analysis.market_regime_at_analysis or 'N/A'))}</code>"
            )
            rationale_txt = f"{analysis.rationale[:250]}..." if analysis.rationale else "N/A"
            lines.append(f"<blockquote>{html.escape(rationale_txt)}</blockquote>")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
    else:
        positions = audit_data.get("positions", [])
        if not positions:
            await update.message.reply_text("No position history is available for audit yet.")
            return
        rows = []
        for p in positions:
            pnl_str = f"+${p.pnl:,.2f}" if p.pnl and p.pnl >= 0 else f"-${abs(p.pnl or 0):,.2f}"
            rows.append(
                [f"#{p.mt5_ticket or p.id}", f"{p.symbol} {p.direction}", f"{p.volume}L", str(p.status), pnl_str]
            )
        table = render_unicode_table(["Ticket", "Asset", "Vol", "Status", "PnL"], rows, align=["l", "l", "r", "l", "r"])
        text = (
            f"<b>● RECENT POSITION AUDIT (LAST 5)</b>\n"
            f"<pre>{html.escape(table)}</pre>\n"
            "<i>Use <code>/audit &lt;ticket&gt;</code> for full trade reasoning.</i>"
        )
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)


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
            await update.message.reply_text(f"No closed trades recorded in the last {days} days.")
            return

        tearsheet = QuantTearsheetGenerator.generate_from_trades(trades)
        html_text = sanitize_telegram_html(tearsheet.to_telegram_html())
        for chunk in bot._chunk_text(html_text, is_html=True):
            await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)
        await record_command_reply_outbound(update, command="tearsheet", text=html_text)

        try:
            from monika.application.analytics.chart_generator import generate_equity_curve_chart

            trade_records = []
            for t in trades:
                t_time = getattr(t, "closed_at", getattr(t, "opened_at", None))
                pnl_val = float(getattr(t, "pnl", getattr(t, "realized_pnl", 0.0)) or 0.0)
                trade_records.append({"time": t_time, "pnl": pnl_val})
            chart_buf, _ = await asyncio.to_thread(
                generate_equity_curve_chart,
                trade_records,
                title=f"Portfolio Performance & Drawdown ({days}D)",
                save_to_disk=False,
            )
            chart_buf.seek(0)
            await update.message.reply_photo(photo=chart_buf, caption=f"Equity Curve & Drawdown Profile ({days}D)")
        except Exception as chart_err:
            logger.debug(f"Equity chart generation omitted: {chart_err}")
    except Exception as e:
        logger.error(f"Error executing /tearsheet: {e}")
        await update.message.reply_text(f"Error generating tearsheet: {e}")


async def cmd_report(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = sanitize_telegram_html(await bot._build_weekly_report())
    for chunk in chunk_html_for_bot(bot, text):
        await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)
    await record_command_reply_outbound(update, command="report", text=text, category="daily_desk_report")
