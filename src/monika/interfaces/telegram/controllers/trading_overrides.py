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
            "[KONFIGURASI] *Penggunaan /override:*\n"
            "• `/override max_risk <0.1-5.0>` — Risk per trade (%)\n"
            "• `/override max_daily_dd <0.5-20.0>` — Max daily drawdown (%)\n"
            "• `/override max_positions <1-20>` — Max concurrent positions\n"
            "• `/override auto_execute <true|false>` — Auto execution mode\n"
            "• `/override reset` — Reset semua override"
        )
        await update.message.reply_text(help_text, parse_mode=ParseMode.MARKDOWN)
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
                f"[GAGAL] Nilai tidak valid atau di luar batas aman untuk `{param}`: {val_err}"
            )
            return
    else:
        await update.message.reply_text(f"[GAGAL] Parameter `{param}` tidak dikenali. Ketik `/override` untuk opsi.")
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
                    InlineKeyboardButton("[ CONFIRM OVERRIDE ]", callback_data=f"override:confirm:{nonce}"),
                    InlineKeyboardButton("[ CANCEL ]", callback_data="cancel"),
                ]
            ]
        )
        await update.message.reply_text(
            f"[KONFIGURASI] *CONFIRMATION REQUIRED: RISK OVERRIDE*\n\n"
            f"Parameter: `{param}`\nNew Value: `{val_str}`\n"
            f"Fields: `{updated_fields if param != 'reset' else 'RESET ALL'}`\n\n"
            "Apply this dynamic risk parameter change?",
            parse_mode=ParseMode.MARKDOWN,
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
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")
    await update.message.reply_text(
        f"[BERHASIL] *Risk Override Diterapkan:*\n`{json.dumps(current_cfg, indent=2)}`",
        parse_mode=ParseMode.MARKDOWN,
    )


@authorized_admin_only
async def cmd_run(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.reply_text("[SINKRONISASI] Menjalankan siklus analisis manual...")
    if bot.cycle_scheduler:
        coro = (
            bot._run_cycle_and_notify(update)
            if hasattr(bot, "_run_cycle_and_notify")
            else run_cycle_and_notify(bot, update)
        )
        track_task(bot, asyncio.create_task(coro))
    else:
        await update.message.reply_text("[PERINGATAN] Scheduler tidak terhubung.")


async def run_cycle_and_notify(bot: Any, update: Update) -> None:
    if not bot.cycle_scheduler or not update.message:
        return
    try:
        summary = await bot.cycle_scheduler.run_once(forced=True)
        pa = summary.get("per_asset", {})
        lines = ["[BERHASIL] *Siklus analisis selesai*"]
        for sym, r in pa.items():
            decision = (r.get("decision") or "N/A").upper()
            conf = r.get("confidence") or 0
            lines.append(f"  {sym}: `{decision}` ({conf:.0%})")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        await update.message.reply_text(f"[GAGAL] Siklus gagal: {e}")


@authorized_admin_only
async def cmd_steer(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Mid-stream in-flight steer directive synchronized across Telegram, WS, and TUI."""
    if not update.message:
        return
    if not ctx.args or len(ctx.args) < 2:
        await update.message.reply_text(
            "Usage: `/steer <symbol> <instruction>`\nContoh: `/steer EURUSD prioritize bearish sweep reclaim`",
            parse_mode=ParseMode.MARKDOWN,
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
                f"🧭 <b>Steer Directive Dispatched</b>\n"
                f"• Symbol: <code>{symbol}</code>\n"
                f"• ID: <code>{directive_id}</code>\n"
                f"• Instruction: <i>{instruction}</i>"
            ),
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        await update.message.reply_text(f"[GAGAL] Steer dispatch error: {exc}")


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
            "Penggunaan:\n"
            "- <code>/trailing</code> : Lihat status trailing semua posisi\n"
            "- <code>/trailing &lt;ticket&gt; &lt;trail_mult&gt; [be_mult]</code> : Atur trailing kustom\n"
            "- <code>/trailing &lt;ticket&gt; disable</code> : Matikan trailing tiket ini\n"
            "- <code>/trailing &lt;ticket&gt; reset</code> : Kembalikan ke default global",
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
            f"[BERHASIL] Trailing override untuk tiket #{ticket_num} ({res.get('symbol', '')}) di-reset ke default global."
            if res.get("success")
            else f"[PERINGATAN] Posisi aktif dengan ticket #{ticket_num} tidak ditemukan."
        )
        await update.message.reply_text(msg)
        return

    if arg_action in ("off", "disable", "disabled", "stop"):
        res = await TelegramCommandService.set_trailing_override(
            ticket_num=ticket_num, params={"disabled": True, "enabled": False}, actor="telegram_admin"
        )
        msg = (
            f"[BERHENTI] Trailing stop untuk tiket #{ticket_num} ({res.get('symbol', '')}) dinonaktifkan."
            if res.get("success")
            else f"[PERINGATAN] Posisi aktif dengan ticket #{ticket_num} tidak ditemukan."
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
            await update.message.reply_text(f"[PERINGATAN] Posisi aktif dengan ticket #{ticket_num} tidak ditemukan.")
            return
        await update.message.reply_text(
            f"[BERHASIL] Trailing stop override tiket #{ticket_num} ({res.get('symbol', '')}) aktif:\n"
            f"- Trail ATR Multiple: `{trail_val}x`\n- Breakeven ATR Multiple: `{be_val}x`",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception as err:
        await update.message.reply_text(
            f"[PERINGATAN] Nilai trailing '{html.escape(arg_action)}' tidak valid atau di luar batas aman: {html.escape(str(err))}",
            parse_mode=ParseMode.HTML,
        )
