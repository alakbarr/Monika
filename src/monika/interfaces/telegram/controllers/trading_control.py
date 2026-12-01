"""
Trading Risk Control Commands: Interrupt, Resume Proposals, Pause/Resume, Suspend, and Kill/Emergency.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from monika.interfaces.telegram.controllers.common import (
    authorized_admin_only,
    store_nonce,
)

logger = logging.getLogger(__name__)


async def cmd_interrupt(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    user_id = update.effective_user.id if update.effective_user else 0
    chat_id = update.effective_chat.id if update.effective_chat else user_id
    thread_id = getattr(update.message, "message_thread_id", None)
    agent = None
    if isinstance(thread_id, int) and hasattr(bot, "topic_manager") and bot.topic_manager:
        topic_session = await bot.topic_manager.get_session_for_topic(chat_id, thread_id)
        if topic_session:
            agent = bot._chat_agents.get(topic_session)
    if not agent:
        agent = bot._chat_agents.get(user_id)

    if agent:
        redirect_msg = " ".join(ctx.args) if ctx.args else "Turn interrupted by user"
        success = agent.interrupt(redirect_msg)
        if success:
            await update.message.reply_text(f"Analysis interrupted. Note: {redirect_msg}")
        else:
            await update.message.reply_text("No active task is currently executing for your session.")
    else:
        await update.message.reply_text("No active chat session found.")


async def cmd_resume_proposals(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    user_id = update.effective_user.id if update.effective_user else 0
    chat_id = update.effective_chat.id if update.effective_chat else user_id
    thread_id = getattr(update.message, "message_thread_id", None)
    agent = None
    if isinstance(thread_id, int) and hasattr(bot, "topic_manager") and bot.topic_manager:
        topic_session = await bot.topic_manager.get_session_for_topic(chat_id, thread_id)
        if topic_session:
            agent = bot._chat_agents.get(topic_session)
    if not agent:
        agent = bot._chat_agents.get(user_id)

    if agent:
        res = agent.resume_proposals()
        await update.message.reply_text(str(res))
    else:
        await update.message.reply_text("No active chat session found.")


@authorized_admin_only
async def cmd_pause(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    clean_args = [a for a in ctx.args if a not in ("-y", "--force")] if ctx.args else []
    duration_hours = None
    duration_desc = ""
    reason = "Paused via Telegram"

    if clean_args:
        full_str = " ".join(clean_args).lower().strip()
        m = re.match(
            r"^(\d+(?:\.\d+)?)\s*(m|min|mins|menit|minutes?|h|hr|hrs|jam|hours?|d|hari|days?)(?:\s+(.*))?$",
            full_str,
        )
        if m:
            val = float(m.group(1))
            unit = m.group(2).lower()
            rem_reason = (m.group(3) or "").strip()
            if unit.startswith("m"):
                duration_hours = val / 60.0
                duration_desc = f"{val:.0f} min"
            elif unit.startswith("d") or unit == "hari":
                duration_hours = val * 24.0
                duration_desc = f"{val:.0f} days"
            else:
                duration_hours = val
                duration_desc = f"{val:g} hours"
            reason = rem_reason if rem_reason else f"Timed pause ({duration_desc})"
        else:
            reason = " ".join(clean_args)

    uid = update.effective_user.id if update.effective_user else 0
    if not ctx.args or ("-y" not in ctx.args and "--force" not in ctx.args):
        nonce = store_nonce(
            bot,
            user_id=uid,
            payload={
                "action": "pause",
                "reason": reason,
                "duration_hours": duration_hours,
                "duration_desc": duration_desc,
            },
        )
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Confirm Pause", callback_data=f"pause:confirm:{nonce}"),
                    InlineKeyboardButton("Cancel", callback_data="cancel"),
                ]
            ]
        )
        dur_line = f"• Duration: <code>{html.escape(duration_desc)}</code> (auto-resume)\n" if duration_desc else ""
        await update.message.reply_text(
            f"<b>▲ CONFIRMATION REQUIRED · PAUSE TRADING</b>\n\n"
            f"• Reason: {html.escape(reason)}\n{dur_line}"
            "Pause all new trade executions?",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        return

    from monika.application.services.telegram_command_service import TelegramCommandService

    await TelegramCommandService.pause_trading(
        settings=bot.settings,
        execution_service=getattr(bot, "execution_service", None),
        reason=reason,
        duration_hours=duration_hours,
    )
    dur_msg = f"\n• Duration: <code>{html.escape(duration_desc)}</code> (auto-resume active)" if duration_desc else ""
    await update.message.reply_text(
        f"<b>● TRADING PAUSED</b>\n• Reason: {html.escape(reason)}{dur_msg}",
        parse_mode=ParseMode.HTML,
    )


@authorized_admin_only
async def cmd_resume(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    from monika.application.services.telegram_command_service import TelegramCommandService

    await TelegramCommandService.resume_trading(
        settings=bot.settings,
        execution_service=getattr(bot, "execution_service", None),
    )
    await update.message.reply_text(
        "<b>● TRADING RESUMED</b>\nTrading and AI budget resumed (all pause and kill flags cleared).",
        parse_mode=ParseMode.HTML,
    )


@authorized_admin_only
async def cmd_suspend(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    from monika.application.services.telegram_command_service import TelegramCommandService

    if not ctx.args:
        suspended = await TelegramCommandService.get_suspended_symbols(bot.settings)
        if suspended:
            items_str = ", ".join(f"<code>{html.escape(s)}</code>" for s in suspended)
            msg = f"<b>● SUSPENDED SYMBOLS ({len(suspended)})</b>\n{items_str}\n\n"
        else:
            msg = "No symbols are currently suspended.\n\n"
        msg += (
            "<b>Usage:</b>\n"
            "• <code>/suspend &lt;symbol&gt; &lt;duration&gt; [reason]</code>\n"
            "  Example: <code>/suspend EURUSD 24h market spike</code>\n"
            "  Example: <code>/suspend XAUUSD 3d NFP week</code>\n"
            "• <code>/unsuspend &lt;symbol&gt;</code> to lift suspension."
        )
        await update.message.reply_text(msg, parse_mode=ParseMode.HTML)
        return

    target_sym = ctx.args[0].strip().upper().replace("/", "")
    dur_str = ctx.args[1].lower().strip() if len(ctx.args) > 1 else "24h"
    dur_hours = 24.0
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(m|min|mins|minutes?|h|hr|hrs|hours?|d|days?)$", dur_str)
    if m:
        val = float(m.group(1))
        unit = m.group(2).lower()
        dur_hours = val / 60.0 if unit.startswith("m") else (val * 24.0 if unit.startswith("d") else val)
        reason_tokens = ctx.args[2:]
    else:
        reason_tokens = ctx.args[1:]

    reason = " ".join(reason_tokens) if reason_tokens else "Manual suspension via Telegram"
    res = await TelegramCommandService.suspend_symbol(
        settings=bot.settings,
        symbol=target_sym,
        duration_hours=dur_hours,
        reason=reason,
    )
    await update.message.reply_text(
        f"<b>● SYMBOL SUSPENDED · {html.escape(target_sym)}</b>\n"
        f"• Duration: <code>{dur_hours:g}h</code>\n"
        f"• Expires: <code>{html.escape(str(res.get('until', '-')))}</code>\n"
        f"• Reason: {html.escape(reason)}",
        parse_mode=ParseMode.HTML,
    )


@authorized_admin_only
async def cmd_unsuspend(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args:
        await update.message.reply_text(
            "Usage: <code>/unsuspend &lt;symbol&gt;</code> or <code>/unsuspend all</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    target = ctx.args[0].strip().upper()
    from monika.application.services.telegram_command_service import TelegramCommandService

    if target == "ALL":
        uid = update.effective_user.id if update.effective_user else 0
        if "-y" not in ctx.args and "--force" not in ctx.args:
            nonce = store_nonce(bot, user_id=uid, payload={"action": "unsuspend_all"})
            keyboard = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("Confirm Unsuspend All", callback_data=f"unsuspend_all:confirm:{nonce}"),
                        InlineKeyboardButton("Cancel", callback_data="cancel"),
                    ]
                ]
            )
            await update.message.reply_text(
                "<b>▲ CONFIRMATION REQUIRED · UNSUSPEND ALL</b>\n\nLift trading suspension on all instruments?",
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
            )
            return

        cleared = await TelegramCommandService.unsuspend_all(settings=bot.settings)
        if cleared:
            await update.message.reply_text(
                f"Cleared trading suspensions for: <code>{html.escape(', '.join(cleared))}</code>",
                parse_mode=ParseMode.HTML,
            )
        else:
            await update.message.reply_text("No symbols are currently suspended.", parse_mode=ParseMode.HTML)
    else:
        ok = await TelegramCommandService.unsuspend_symbol(settings=bot.settings, symbol=target)
        if ok:
            await update.message.reply_text(
                f"Trading suspension lifted for <b>{html.escape(target)}</b>.", parse_mode=ParseMode.HTML
            )
        else:
            await update.message.reply_text(
                f"Symbol <b>{html.escape(target)}</b> was not found in the suspension list.",
                parse_mode=ParseMode.HTML,
            )


@authorized_admin_only
async def cmd_kill(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    uid = update.effective_user.id if update.effective_user else 0
    nonce = store_nonce(bot, user_id=uid, payload={"action": "killswitch"})
    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Confirm Close All & Kill", callback_data=f"killswitch:confirm:{nonce}"),
                InlineKeyboardButton("Cancel", callback_data="cancel"),
            ]
        ]
    )
    await update.message.reply_text(
        "<b>● CRITICAL · EMERGENCY KILL SWITCH</b>\n\n"
        "This action will immediately close ALL open positions and halt new trading.\n\n"
        "Confirm execution?",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


@authorized_admin_only
async def cmd_emergency(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.reply_text("EMERGENCY CLOSE INITIATED — NO CONFIRMATION REQUIRED")
    from monika.application.services.onboarding_service import OnboardingService
    from monika.application.services.risk_control_service import RiskControlService

    outcome = await RiskControlService.emergency_kill(
        reason="EMERGENCY TELEGRAM COMMAND - INSTANT",
        actor="telegram_admin",
        session_factory=OnboardingService.get_session,
        execution_service=getattr(bot, "execution_service", None),
    )
    if outcome.executed:
        liq = outcome.liquidation_result
        await update.message.reply_text(
            f"Emergency close complete: {liq.get('closed', 0)}/{liq.get('total', 0)} positions closed."
        )
    elif outcome.timed_out:
        await update.message.reply_text(
            "ESTOP + kill_switch.flag activated, but broker liquidation timed out (15s). Check MT5 immediately!"
        )
    else:
        await update.message.reply_text("ESTOP + kill_switch.flag activated, but ExecutionService is not connected.")
