"""
System Diagnostics, Status, Risk, and Cost Command Handlers for Telegram Bot.
"""

from __future__ import annotations

import html
import logging
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.core.streaming.markup_sanitizer import render_unicode_table, sanitize_telegram_html
from monika.interfaces.telegram.controllers.common import (
    authorized_admin_only,
    chunk_html_for_bot,
    record_command_reply_outbound,
)

logger = logging.getLogger(__name__)


async def cmd_start(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    user = update.effective_user
    name = html.escape((user.first_name if user else None) or "Trader")
    if not bot._is_authorized(update):
        uid = user.id if user else "N/A"
        await update.message.reply_text(
            f"Hello <b>{name}</b>.\n\n"
            "Welcome to <b>Monika Algorithmic Trading Desk</b>.\n"
            f"Your Telegram account (<code>{uid}</code>) is not yet paired with this desk.\n\n"
            "To pair your account, send:\n"
            "• <code>/pair</code> to generate a challenge code, or\n"
            "• <code>/pair &lt;OTP_CODE&gt;</code> to complete verification.\n"
            "Obtain your OTP code from the CLI console or admin web dashboard.",
            parse_mode=ParseMode.HTML,
        )
        return

    await update.message.reply_text(
        f"Hello <b>{name}</b>.\n\n"
        "<b>Monika</b> — autonomous multi-agent MT5 trading desk is online.\n\n"
        "Use <code>/help</code> to view all available commands, or send any question to converse directly with the desk assistant.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_help(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        uid = update.effective_user.id if update.effective_user else "N/A"
        await update.message.reply_text(
            f"<b>ACCESS RESTRICTED</b>\nYour Telegram account (<code>{uid}</code>) is not paired.\n\n"
            "Use <code>/start</code> for onboarding instructions or <code>/pair &lt;OTP_CODE&gt;</code> to verify.",
            parse_mode=ParseMode.HTML,
        )
        return
    from monika.interfaces.telegram.command_router import CommandRouter

    help_text = sanitize_telegram_html(CommandRouter.build_help_text())
    for chunk in chunk_html_for_bot(bot, help_text):
        if not chunk.strip():
            continue
        try:
            await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)
        except Exception:
            await update.message.reply_text(chunk)


async def cmd_stats(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_stats_text()
    sanitized = sanitize_telegram_html(text)
    await update.message.reply_text(sanitized, parse_mode=ParseMode.HTML)
    await record_command_reply_outbound(update, command="stats", text=sanitized)


async def cmd_cost(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    try:
        from monika.application.services.telegram_command_service import TelegramCommandService

        b_stat, rolling = await TelegramCommandService.get_cost_report(bot.settings)
        budget = b_stat["monthly_budget"]
        daily_budget = b_stat["daily_budget"]
        table = render_unicode_table(
            ["Spend Metric", "Value"],
            [
                ["Today Spend", f"${b_stat['daily_cost']:.4f} / ${daily_budget:.2f}"],
                ["Month-to-Date", f"${b_stat['mtd_cost']:.4f} / ${budget:.2f} ({b_stat['usage_pct']:.1f}%)"],
                ["Last 7 Days", f"${rolling['cost_7d']:.4f} ({rolling['cycles_7d']} cycles)"],
                ["Avg / Cycle", f"${rolling['avg_per_cycle']:.4f}"],
                ["Projected / Mo", f"${rolling['projected_monthly']:.2f}"],
                ["Budget Status", "PAUSED" if b_stat["is_paused"] else "ACTIVE"],
            ],
            align=["l", "r"],
        )
        text = f"<b>● API COST REPORT</b>\n<pre>{html.escape(table)}</pre>"
        if rolling["projected_monthly"] > budget:
            text += "\n<b>▲ OVER-BUDGET PROJECTION:</b> Consider reducing cycle frequency or disabling escalation."
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
    except Exception as e:
        await update.message.reply_text(f"Error loading cost report: {e}")


async def cmd_credits(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = sanitize_telegram_html(await bot._build_credits_text())
    for chunk in chunk_html_for_bot(bot, text):
        await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)


async def cmd_calibration(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    try:
        from monika.application.services.telegram_command_service import TelegramCommandService

        lines = await TelegramCommandService.get_calibration_lines(bot.settings)
        text = "\n".join(lines) if len(lines) > 1 else "No active calibration directives."
        await update.message.reply_text(sanitize_telegram_html(text), parse_mode=ParseMode.HTML)
    except Exception as e:
        await update.message.reply_text(f"Error loading calibration status: {e}")


async def cmd_edge(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    from monika.application.services.telegram_command_service import TelegramCommandService

    await update.message.reply_text("Computing edge assessment...")
    stats, dir_acc, factors = await TelegramCommandService.get_edge_assessment()

    lines = [
        "<b>● EDGE ASSESSMENT</b>\n",
        f"• <b>Paper Win Rate:</b> <code>{stats.get('win_rate_pct', 0)}%</code> ({stats.get('total_trades', 0)} trades)",
    ]
    if not dir_acc.get("insufficient_data") and "overall_accuracy_4h_pct" in dir_acc:
        lines.append(f"• <b>4H Direction Accuracy:</b> <code>{dir_acc['overall_accuracy_4h_pct']}%</code>")
    elif "direction_accuracy_4h" in dir_acc and dir_acc["direction_accuracy_4h"] is not None:
        lines.append(f"• <b>4H Direction Accuracy:</b> <code>{dir_acc['direction_accuracy_4h']}%</code>")

    lines.append("\n<b>Top Edge Factors</b>")
    raw_factors = factors.get("factor_effectiveness", {}) if isinstance(factors, dict) else {}
    top_factors = sorted(
        raw_factors.items(), key=lambda x: x[1].get("win_rate", 0) if isinstance(x[1], dict) else 0, reverse=True
    )[:5]
    if top_factors:
        for factor, data in top_factors:
            if isinstance(data, dict):
                lines.append(
                    f"• <code>{html.escape(factor.upper())}</code>: {data.get('win_rate', 0)}% WR "
                    f"({data.get('wins', 0)}/{data.get('total', 0)})"
                )
    else:
        lines.append("<i>Insufficient data for factor edge calculation.</i>")

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_status(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_status_text()
    sanitized = sanitize_telegram_html(text)
    await update.message.reply_text(sanitized, parse_mode=ParseMode.HTML)
    await record_command_reply_outbound(update, command="status", text=sanitized)


async def cmd_positions(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    from monika.application.services.telegram_command_service import TelegramCommandService
    from monika.interfaces.telegram.message_formatter import format_positions_slip

    try:
        positions = await TelegramCommandService.get_open_positions()
    except Exception as e:
        await update.message.reply_text(f"Error loading open positions: {e}")
        return

    text = sanitize_telegram_html(format_positions_slip(positions))
    reply_markup = None
    if positions and bot._is_admin(update):
        keyboard = []
        for p in positions[:8]:
            ticket = getattr(p, "mt5_ticket", getattr(p, "ticket", None))
            if ticket:
                keyboard.append(
                    [
                        InlineKeyboardButton(f"Close #{ticket}", callback_data=f"close:{ticket}"),
                        InlineKeyboardButton(f"Set BE #{ticket}", callback_data=f"be:{ticket}"),
                    ]
                )
        if len(positions) > 1:
            keyboard.append(
                [
                    InlineKeyboardButton("Bulk BE (All Profitable)", callback_data="bulk_be"),
                    InlineKeyboardButton("Close All Positions", callback_data="closeall"),
                ]
            )
        reply_markup = InlineKeyboardMarkup(keyboard)

    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
    await record_command_reply_outbound(update, command="positions", text=text, category="position_alert")


async def cmd_pipeline(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = sanitize_telegram_html(await bot._build_pipeline_text())
    for chunk in chunk_html_for_bot(bot, text):
        await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)


async def cmd_history(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_history_text()
    await update.message.reply_text(sanitize_telegram_html(text), parse_mode=ParseMode.HTML)


async def cmd_risk(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    text = await bot._build_risk_text()
    sanitized = sanitize_telegram_html(text)
    await update.message.reply_text(sanitized, parse_mode=ParseMode.HTML)
    await record_command_reply_outbound(update, command="risk", text=sanitized, category="risk_alert")


async def cmd_risk_deep(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_risk_deep_text()
    sanitized = sanitize_telegram_html(text)
    await update.message.reply_text(sanitized, parse_mode=ParseMode.HTML)
    await record_command_reply_outbound(update, command="risk_deep", text=sanitized, category="risk_alert")


async def cmd_tokens(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_tokens_text()
    await update.message.reply_text(sanitize_telegram_html(text), parse_mode=ParseMode.HTML)


@authorized_admin_only
async def cmd_debate(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Trigger an ad-hoc Multi-Agent Bull vs Bear debate (/debate <symbol>)."""
    if not update.message:
        return
    symbol = ctx.args[0].upper().strip().replace("/", "") if ctx.args else "XAUUSD"
    await update.message.reply_text(
        f"Starting Multi-Agent Debate for <b>{html.escape(symbol)}</b>...\n"
        "<i>Bull Specialist vs Bear Specialist vs Investment Judge</i>",
        parse_mode=ParseMode.HTML,
    )
    from monika.application.services.telegram_command_service import TelegramCommandService

    try:
        result = await TelegramCommandService.run_debate(symbol, bot.settings)
        decision = result.get("decision", "WAIT").upper()
        confidence = result.get("confidence", 0.0)
        rationale = result.get("rationale", "-")
        bull_arg = result.get("bull_summary", "-")
        bear_arg = result.get("bear_summary", "-")

        text = (
            f"<b>● MULTI-AGENT DEBATE · {html.escape(symbol)}</b>\n\n"
            f"<b>Judge Decision:</b> <code>{html.escape(decision)}</code> (Confidence: <code>{confidence:.1%}</code>)\n\n"
            f"<b>▲ Bull Thesis</b>\n<blockquote>{html.escape(str(bull_arg)[:300])}</blockquote>\n\n"
            f"<b>▼ Bear Thesis</b>\n<blockquote>{html.escape(str(bear_arg)[:300])}</blockquote>\n\n"
            f"<b>Arbitration Rationale</b>\n{html.escape(str(rationale)[:400])}"
        )
        for chunk in chunk_html_for_bot(bot, text):
            await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Error handling /debate: {e}", exc_info=True)
        await update.message.reply_text(f"Error running debate: {e}")
