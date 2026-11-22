"""
System Diagnostics, Status, Risk, and Cost Command Handlers for Telegram Bot.
"""

from __future__ import annotations

import logging
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.core.streaming.markup_sanitizer import sanitize_telegram_html
from monika.interfaces.telegram.controllers.common import authorized_admin_only

logger = logging.getLogger(__name__)


async def cmd_start(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    user = update.effective_user
    name = (user.first_name if user else None) or "Trader"
    if not bot._is_authorized(update):
        uid = user.id if user else "N/A"
        await update.message.reply_text(
            f"Halo *{name}*!\n\n"
            f"Selamat datang di *Monika Algorithmic Trading Desk*.\n"
            f"Akun Telegram Anda (`{uid}`) belum terhubung dengan akun trading.\n\n"
            f"Untuk menghubungkan akun, silakan kirimkan perintah:\n"
            f"`/pair` untuk membuat kode challenge atau `/pair <KODE_OTP>` untuk verifikasi.\n"
            f"Kode OTP dapat diperoleh dari konsol CLI atau web dashboard admin.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    await update.message.reply_text(
        f"[SALAM] Halo *{name}*!\n\n"
        f"Halo! Saya *Monika* — MT5 Trading Agent otonom berbasis multi-agent LLM.\n\n"
        f"Gunakan /help untuk melihat semua perintah yang tersedia.\n"
        f"Atau ketik pertanyaan apa saja untuk berdiskusi langsung dengan asisten AI.",
        parse_mode=ParseMode.MARKDOWN,
    )


async def cmd_help(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        uid = update.effective_user.id if update.effective_user else "N/A"
        await update.message.reply_text(
            f"[AKSES TERBATAS] Akun Telegram Anda (`{uid}`) belum terhubung dengan akun trading.\n\n"
            f"Gunakan perintah /start untuk petunjuk awal atau `/pair <KODE_OTP>` untuk verifikasi akun.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return
    from monika.interfaces.telegram.command_router import CommandRouter

    help_text = CommandRouter.build_help_text()
    for chunk in bot._chunk_text(help_text):
        if not chunk.strip():
            continue
        try:
            await update.message.reply_text(chunk, parse_mode=ParseMode.MARKDOWN)
        except Exception:
            await update.message.reply_text(chunk)


async def cmd_stats(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_stats_text()
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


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
        text = (
            f"[SALDO] *API Cost Report*\n\n"
            f"• *Today Spend:* `${b_stat['daily_cost']:.4f}` / `${daily_budget:.2f}`\n"
            f"• *Month-to-Date:* `${b_stat['mtd_cost']:.4f}` / `${budget:.2f}` ({b_stat['usage_pct']:.1f}%)\n"
            f"• *Last 7 days:* `${rolling['cost_7d']:.4f}` ({rolling['cycles_7d']} cycles)\n"
            f"• *Avg/cycle:* `${rolling['avg_per_cycle']:.4f}`\n"
            f"• *Projected/month:* `${rolling['projected_monthly']:.2f}`\n"
            f"• *Budget Status:* `{'[BERHENTI] PAUSED' if b_stat['is_paused'] else '[BERHASIL] ACTIVE'}`\n"
        )
        if rolling["projected_monthly"] > budget:
            text += "\n[PERINGATAN] *OVER BUDGET projection!* Consider reducing cycles or disabling escalation."
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        await update.message.reply_text(f"[GAGAL] Error: {e}")


async def cmd_credits(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_credits_text()
    for chunk in bot._chunk_text(text):
        await update.message.reply_text(chunk, parse_mode=ParseMode.MARKDOWN)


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
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        await update.message.reply_text(f"[GAGAL] Error: {e}")


async def cmd_edge(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    from monika.application.services.telegram_command_service import TelegramCommandService

    await update.message.reply_text("[MEMPROSES] Menghitung edge assessment... (bisa memakan waktu beberapa detik)")
    stats, dir_acc, factors = await TelegramCommandService.get_edge_assessment()

    msg = "[LAPORAN] *EDGE ASSESSMENT*\n\n"
    msg += f"• *Win Rate (Paper):* {stats.get('win_rate_pct', 0)}% (Total: {stats.get('total_trades', 0)})\n"
    if not dir_acc.get("insufficient_data") and "overall_accuracy_4h_pct" in dir_acc:
        msg += f"• *Direction Accuracy (4H):* {dir_acc['overall_accuracy_4h_pct']}%\n\n"
    elif "direction_accuracy_4h" in dir_acc and dir_acc["direction_accuracy_4h"] is not None:
        msg += f"• *Direction Accuracy (4H):* {dir_acc['direction_accuracy_4h']}%\n\n"

    msg += "*Top Edge Factors:*\n"
    raw_factors = factors.get("factor_effectiveness", {}) if isinstance(factors, dict) else {}
    top_factors = sorted(
        raw_factors.items(), key=lambda x: x[1].get("win_rate", 0) if isinstance(x[1], dict) else 0, reverse=True
    )[:5]
    if top_factors:
        for factor, data in top_factors:
            if isinstance(data, dict):
                msg += f"- {factor.upper()}: {data.get('win_rate', 0)}% WR ({data.get('wins', 0)}/{data.get('total', 0)})\n"
    else:
        msg += "- _Insufficient data for factor edge calculation_\n"

    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)


async def cmd_status(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_status_text()
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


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
        await update.message.reply_text(f"[ GAGAL ] Error: {e}")
        return

    text = format_positions_slip(positions)
    reply_markup = None
    if positions and bot._is_admin(update):
        keyboard = []
        for p in positions[:8]:
            ticket = getattr(p, "mt5_ticket", getattr(p, "ticket", None))
            if ticket:
                keyboard.append(
                    [
                        InlineKeyboardButton(f"❌ Tutup #{ticket}", callback_data=f"close:{ticket}"),
                        InlineKeyboardButton(f"🛡️ Set BE #{ticket}", callback_data=f"be:{ticket}"),
                    ]
                )
        if len(positions) > 1:
            keyboard.append(
                [
                    InlineKeyboardButton("🛡️ Bulk BE (Semua Profit)", callback_data="bulk_be"),
                    InlineKeyboardButton("🚨 Tutup Semua Posisi", callback_data="closeall"),
                ]
            )
        reply_markup = InlineKeyboardMarkup(keyboard)

    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=reply_markup)


async def cmd_pipeline(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_pipeline_text()
    for chunk in bot._chunk_text(text):
        await update.message.reply_text(chunk, parse_mode=ParseMode.MARKDOWN)


async def cmd_history(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_history_text()
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def cmd_risk(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    text = await bot._build_risk_text()
    await update.message.reply_text(sanitize_telegram_html(text), parse_mode=ParseMode.HTML)


async def cmd_risk_deep(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_risk_deep_text()
    await update.message.reply_text(sanitize_telegram_html(text), parse_mode=ParseMode.HTML)


async def cmd_tokens(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_tokens_text()
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


@authorized_admin_only
async def cmd_debate(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Memicu sesi ad-hoc Multi-Agent Debate Bull vs Bear (/debate <symbol>)."""
    if not update.message:
        return
    symbol = ctx.args[0].upper().strip().replace("/", "") if ctx.args else "XAUUSD"
    await update.message.reply_text(
        f"[DEBAT] Memulai Multi-Agent Debate untuk *{symbol}*...\n_Bull Specialist vs Bear Specialist vs Investment Judge_",
        parse_mode=ParseMode.MARKDOWN,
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
            f"[DEBAT] *HASIL MULTI-AGENT DEBATE: {symbol}*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"[HASIL] *Keputusan Judge:* `{decision}` (Conf: `{confidence:.1%}`)\n\n"
            f"[BULL] *Bull Thesis:*\n_{bull_arg[:300]}_\n\n"
            f"[BEAR] *Bear Thesis:*\n_{bear_arg[:300]}_\n\n"
            f"[ARBITRASE] *Rationale:*\n{rationale[:400]}\n"
            f"━━━━━━━━━━━━━━━━━━━━"
        )
        for chunk in bot._chunk_text(text):
            await update.message.reply_text(chunk, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        logger.error(f"Error handling /debate: {e}", exc_info=True)
        await update.message.reply_text(f"[GAGAL] Error menjalankan debate: {e}")
