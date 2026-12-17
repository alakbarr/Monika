"""
Trading Override, Manual Cycle Run, Steer Directive, and Trailing Stop Controllers for Telegram.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import html
import json
import logging
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.core.streaming.markup_sanitizer import sanitize_telegram_html
from monika.interfaces.telegram.controllers.common import (
    authorized_admin_only,
    check_authorized_and_admin,
    store_nonce,
    track_task,
)

logger = logging.getLogger(__name__)


@authorized_admin_only
async def cmd_override(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args or len(ctx.args) < 2:
        help_text = (
            "<b>● /override USAGE</b>\n"
            "• <code>/override max_risk &lt;0.1-5.0&gt;</code> — Risk per trade (%)\n"
            "• <code>/override max_daily_dd &lt;0.5-20.0&gt;</code> — Max daily drawdown (%)\n"
            "• <code>/override max_positions &lt;1-20&gt;</code> — Max concurrent positions\n"
            "• <code>/override auto_execute &lt;true|false&gt;</code> — Auto execution mode\n"
            "• <code>/override reset</code> — Reset all overrides"
        )
        await update.message.reply_text(help_text, parse_mode=ParseMode.HTML)
        return

    param = ctx.args[0].lower().strip()
    val_str = ctx.args[1].lower().strip()
    field_map = {
        "max_risk": "risk_percent_per_trade",
        "risk": "risk_percent_per_trade",
        "max_daily_dd": "max_daily_drawdown_percent",
        "daily_dd": "max_daily_drawdown_percent",
        "max_positions": "max_concurrent_positions",
        "positions": "max_concurrent_positions",
        "auto_execute": "auto_execute",
    }

    from monika.application.services.risk_control_service import RiskControlService

    updated_fields: dict[str, Any] = {}
    if param == "reset":
        updated_fields = {}
    elif param in field_map:
        key = field_map[param]
        try:
            if key == "auto_execute":
                updated_fields[key] = val_str in ("true", "1", "yes")
            elif key == "max_concurrent_positions":
                updated_fields[key] = int(val_str)
            else:
                updated_fields[key] = float(val_str)
            updated_fields = RiskControlService.validate_risk_override_fields(
                updated_fields,
                base_settings=getattr(bot, "settings", None)
                if isinstance(getattr(bot, "settings", None), dict)
                else None,
            )
        except Exception as val_err:
            await update.message.reply_text(
                f"Invalid or unsafe value for <code>{html.escape(param)}</code>: {html.escape(str(val_err))}",
                parse_mode=ParseMode.HTML,
            )
            return
    else:
        await update.message.reply_text(
            f"Unknown parameter <code>{html.escape(param)}</code>. Type <code>/override</code> for options.",
            parse_mode=ParseMode.HTML,
        )
        return

    uid = update.effective_user.id if update.effective_user else 0
    if "-y" not in ctx.args and "--force" not in ctx.args:
        nonce = store_nonce(
            bot,
            user_id=uid,
            payload={"action": "override", "param": param, "val_str": val_str, "updated_fields": updated_fields},
        )
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Confirm Override", callback_data=f"override:confirm:{nonce}"),
                    InlineKeyboardButton("Cancel", callback_data="cancel"),
                ]
            ]
        )
        fields_repr = html.escape(str(updated_fields if param != "reset" else "RESET ALL"))
        await update.message.reply_text(
            f"<b>▲ CONFIRMATION REQUIRED · RISK OVERRIDE</b>\n\n"
            f"• Parameter: <code>{html.escape(param)}</code>\n"
            f"• New Value: <code>{html.escape(val_str)}</code>\n"
            f"• Fields: <code>{fields_repr}</code>\n\n"
            "Apply this dynamic risk parameter change?",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        return

    from monika.application.services.telegram_command_service import TelegramCommandService

    res = await TelegramCommandService.apply_risk_override(
        payload_dict=updated_fields,
        reason=f"Risk override via Telegram: {updated_fields if param != 'reset' else 'RESET'}",
        settings=bot.settings if isinstance(getattr(bot, "settings", None), dict) else None,
        reset=(param == "reset"),
    )
    current_cfg = res.get("current_overrides", {})
    try:
        from monika.core.streaming.live_event_hub import broadcast_live_event

        await broadcast_live_event(
            "risk_override_updated",
            {"updated_fields": current_cfg, "timestamp": datetime.now(timezone.utc).isoformat()},
        )
    except Exception as exc:
        logger.debug("Audit log write skipped for risk override update: %s", exc)
    await update.message.reply_text(
        f"<b>● RISK OVERRIDE APPLIED</b>\n<pre>{html.escape(json.dumps(current_cfg, indent=2))}</pre>",
        parse_mode=ParseMode.HTML,
    )


@authorized_admin_only
async def cmd_run(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.reply_text("Running manual analysis cycle...")
    if bot.cycle_scheduler:
        coro = (
            bot._run_cycle_and_notify(update)
            if hasattr(bot, "_run_cycle_and_notify")
            else run_cycle_and_notify(bot, update)
        )
        track_task(bot, asyncio.create_task(coro))
    else:
        await update.message.reply_text("Scheduler is not connected.")


async def run_cycle_and_notify(bot: Any, update: Update) -> None:
    if not bot.cycle_scheduler or not update.message:
        return
    try:
        summary = await bot.cycle_scheduler.run_once(forced=True)
        pa = summary.get("per_asset", {})
        lines = ["<b>● ANALYSIS CYCLE COMPLETE</b>"]
        for sym, r in pa.items():
            decision = (r.get("decision") or "N/A").upper()
            conf = r.get("confidence") or 0
            lines.append(f"• {html.escape(str(sym))}: <code>{html.escape(decision)}</code> ({conf:.0%})")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        await update.message.reply_text(f"Cycle execution failed: {e}")


@authorized_admin_only
async def cmd_steer(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Mid-stream in-flight steer directive synchronized across Telegram, WS, and TUI."""
    if not update.message:
        return
    if not ctx.args or len(ctx.args) < 2:
        await update.message.reply_text(
            "Usage: <code>/steer &lt;symbol&gt; &lt;instruction&gt;</code>\nExample: <code>/steer EURUSD prioritize bearish sweep reclaim</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    symbol = ctx.args[0].upper().strip()
    instruction = " ".join(ctx.args[1:]).strip()
    from monika.domain.risk.approval_hub import ApprovalHub

    try:
        hub = ApprovalHub.get_instance()
        uid = update.effective_user.id if update.effective_user else "unknown"
        directive = await hub.steer(symbol=symbol, instruction=instruction, operator=f"tg:{uid}")
        directive_id = f"{directive.get('symbol', symbol)}@{int(float(directive.get('timestamp', 0)))}"
        await update.message.reply_text(
            sanitize_telegram_html(
                f"<b>● STEER DIRECTIVE DISPATCHED</b>\n"
                f"• Symbol: <code>{html.escape(symbol)}</code>\n"
                f"• ID: <code>{html.escape(directive_id)}</code>\n"
                f"• Instruction: <i>{html.escape(instruction)}</i>"
            ),
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        await update.message.reply_text(f"Steer dispatch error: {exc}")


async def cmd_trailing(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    if not ctx.args:
        text = await bot._build_trailing_text()
        await update.message.reply_text(sanitize_telegram_html(text), parse_mode=ParseMode.HTML)
        return

    if not await check_authorized_and_admin(bot, update):
        return

    from monika.application.services.telegram_command_service import TelegramCommandService

    ticket_str = ctx.args[0].strip().replace("#", "")
    if not ticket_str.isdigit():
        await update.message.reply_text(
            "<b>Usage:</b>\n"
            "• <code>/trailing</code> — View trailing status for all open positions\n"
            "• <code>/trailing &lt;ticket&gt; &lt;trail_mult&gt; [be_mult]</code> — Set custom trailing multiples\n"
            "• <code>/trailing &lt;ticket&gt; disable</code> — Disable trailing for this ticket\n"
            "• <code>/trailing &lt;ticket&gt; reset</code> — Restore global default",
            parse_mode=ParseMode.HTML,
        )
        return

    ticket_num = int(ticket_str)
    arg_action = ctx.args[1].lower().strip() if len(ctx.args) > 1 else ""
    if arg_action in ("reset", "default", "clear"):
        res = await TelegramCommandService.set_trailing_override(
            ticket_num=ticket_num, reset_to_default=True, actor="telegram_admin"
        )
        msg = (
            f"Trailing override for ticket #{ticket_num} ({res.get('symbol', '')}) has been reset to global defaults."
            if res.get("success")
            else f"Active position with ticket #{ticket_num} was not found."
        )
        await update.message.reply_text(msg)
        return

    if arg_action in ("off", "disable", "disabled", "stop"):
        res = await TelegramCommandService.set_trailing_override(
            ticket_num=ticket_num, params={"disabled": True, "enabled": False}, actor="telegram_admin"
        )
        msg = (
            f"Trailing stop for ticket #{ticket_num} ({res.get('symbol', '')}) has been disabled."
            if res.get("success")
            else f"Active position with ticket #{ticket_num} was not found."
        )
        await update.message.reply_text(msg)
        return

    try:
        trail_val = float(arg_action)
        be_val = float(ctx.args[2]) if len(ctx.args) > 2 else 1.0
        res = await TelegramCommandService.set_trailing_override(
            ticket_num=ticket_num,
            params={"trail_atr_multiple": trail_val, "breakeven_atr_multiple": be_val, "enabled": True},
            actor="telegram_admin",
        )
        if not res.get("success"):
            await update.message.reply_text(f"Active position with ticket #{ticket_num} was not found.")
            return
        await update.message.reply_text(
            f"<b>● TRAILING OVERRIDE ACTIVE · #{ticket_num} ({html.escape(str(res.get('symbol', '')))})</b>\n"
            f"• Trail ATR Multiple: <code>{trail_val}x</code>\n"
            f"• Breakeven ATR Multiple: <code>{be_val}x</code>",
            parse_mode=ParseMode.HTML,
        )
    except Exception as err:
        await update.message.reply_text(
            f"Invalid or unsafe trailing value '{html.escape(arg_action)}': {html.escape(str(err))}",
            parse_mode=ParseMode.HTML,
        )
