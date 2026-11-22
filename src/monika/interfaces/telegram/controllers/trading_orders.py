"""
Trading Order Execution, Close, Cancel, Reconcile, and Approval Controllers for Telegram.
"""

from __future__ import annotations

import asyncio
import html
import math
from typing import Any, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.core.streaming.markup_sanitizer import sanitize_telegram_html
from monika.interfaces.telegram.command_router import CommandRouter
from monika.interfaces.telegram.controllers.common import authorized_admin_only, store_nonce


@authorized_admin_only
async def cmd_approvals(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    from monika.domain.risk.approval_hub import ApprovalHub
    from monika.interfaces.telegram.message_formatter import format_approvals_slip

    try:
        open_reqs = ApprovalHub.get_instance().get_open_requests()
        safe_text = sanitize_telegram_html(format_approvals_slip(open_reqs))
        kb = []
        for req in open_reqs:
            token = getattr(req, "token", getattr(req, "request_id", ""))
            short_id = token[:6]
            kb.append(
                [
                    InlineKeyboardButton(f"✅ Setujui #{short_id}", callback_data=f"appr_yes:{token}"),
                    InlineKeyboardButton(f"❌ Tolak #{short_id}", callback_data=f"appr_no:{token}"),
                ]
            )
        await update.message.reply_text(
            safe_text,
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(kb) if kb else None,
        )
    except Exception as e:
        await update.message.reply_text(
            f"[GAGAL] Error memuat approvals: {html.escape(str(e))}", parse_mode=ParseMode.HTML
        )


@authorized_admin_only
async def cmd_reconcile(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_reconcile_text()
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def cmd_orders(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Display pending limit/stop orders in MT5 (/orders)."""
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    try:
        from monika.application.services.telegram_command_service import TelegramCommandService

        orders = await asyncio.to_thread(TelegramCommandService.get_broker_pending_orders)
    except Exception:
        orders = []

    if not orders:
        await update.message.reply_text(
            "[ INFO ] Tidak ada pending order yang aktif di broker MT5.", parse_mode=ParseMode.HTML
        )
        return

    lines = ["📋 <b>DAFTAR PENDING ORDERS MT5</b>\n"]
    kb = []
    for o in orders:
        ticket = o.get("ticket")
        sym = html.escape(str(o.get("symbol", "")))
        direction = html.escape(str(o.get("direction", "")).upper())
        vol = o.get("volume", 0.0)
        price_open = o.get("price_open", 0.0)
        sl = o.get("sl") or "-"
        tp = o.get("tp") or "-"
        lines.append(
            f"• <b>#{ticket}</b> | <code>{sym}</code> {direction} {vol} lot\n"
            f"  Open: <code>{price_open}</code> | SL: <code>{sl}</code> | TP: <code>{tp}</code>"
        )
        if ticket:
            kb.append(
                [
                    InlineKeyboardButton(
                        f"❌ Batalkan #{ticket} ({o.get('symbol', '')})", callback_data=f"cancel:{ticket}"
                    )
                ]
            )

    await update.message.reply_text(
        "\n\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(kb) if kb else None,
    )


@authorized_admin_only
async def cmd_close(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args:
        await update.message.reply_text(
            "Usage: /close <ticket> [volume|percentage%]\n"
            "Contoh: `/close 12345` atau `/close 12345 50%` atau `/close 12345 0.05`",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    try:
        ticket = int(ctx.args[0].replace("#", ""))
    except ValueError:
        await update.message.reply_text("[GAGAL] Ticket harus berupa angka.")
        return

    volume: Optional[float] = None
    if len(ctx.args) > 1:
        vol_arg = ctx.args[1].strip()
        if vol_arg.endswith("%"):
            try:
                pct_val = float(vol_arg.rstrip("%"))
            except ValueError:
                await update.message.reply_text("[GAGAL] Format persentase partial close tidak valid (Fail-Closed).")
                return
            if not math.isfinite(pct_val) or pct_val <= 0.0 or pct_val > 100.0:
                await update.message.reply_text("[GAGAL] Persentase partial close harus antara 1% dan 100%.")
                return
            from monika.application.services.telegram_command_service import TelegramCommandService

            try:
                ok_vol, val_or_err = await TelegramCommandService.compute_partial_close_volume(
                    ticket=ticket, pct=pct_val / 100.0
                )
                if not ok_vol:
                    await update.message.reply_text(str(val_or_err))
                    return
                volume = float(val_or_err)
            except Exception as db_err:
                await update.message.reply_text(
                    f"[GAGAL] Gagal memverifikasi volume partial close (Fail-Closed): {db_err}"
                )
                return
        else:
            try:
                parsed_vol = float(vol_arg)
            except ValueError:
                await update.message.reply_text("[GAGAL] Volume harus berupa angka positif yang valid (Fail-Closed).")
                return
            if not math.isfinite(parsed_vol) or parsed_vol <= 0.0:
                await update.message.reply_text("[GAGAL] Volume harus bernilai finite > 0 (Fail-Closed).")
                return
            volume = parsed_vol

    keyboard = CommandRouter.build_close_keyboard(ticket, volume=volume)
    vol_desc = f" ({volume} lot)" if volume is not None else ""
    await update.message.reply_text(
        f"[PERINGATAN] Konfirmasi tutup posisi *#{ticket}*{vol_desc}?",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=keyboard,
    )


@authorized_admin_only
async def cmd_cancel(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args:
        if bot.execution_service and hasattr(bot.execution_service, "mt5"):
            try:
                orders = await bot.execution_service.mt5.get_pending_orders()
                if orders:
                    lines = ["[DATA] *Daftar Pending Order:*"]
                    for o in orders:
                        lines.append(
                            f"• Ticket `#{o.get('ticket')}`: *{o.get('symbol')}* {o.get('type_str', '').upper()} "
                            f"{o.get('volume_initial', o.get('volume'))} lot @ `{o.get('price_open')}`"
                        )
                    lines.append("\nKetik `/cancel <ticket>` untuk membatalkan.")
                    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
                    return
                await update.message.reply_text("[INFORMASI] Tidak ada pending order yang aktif saat ini.")
                return
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
        await update.message.reply_text("Penggunaan: `/cancel <ticket>`", parse_mode=ParseMode.MARKDOWN)
        return

    ticket_str = ctx.args[0].strip().replace("#", "")
    if not ticket_str.isdigit():
        await update.message.reply_text("[GAGAL] Ticket harus berupa angka.")
        return

    ticket = int(ticket_str)
    if not bot.execution_service or not hasattr(bot.execution_service, "mt5"):
        await update.message.reply_text("[PERINGATAN] ExecutionService MT5 tidak terhubung.")
        return

    res = await bot.execution_service.mt5.cancel_order(ticket)
    if res.get("success"):
        await update.message.reply_text(
            f"[BERHASIL] Pending order `#{ticket}` berhasil dibatalkan.", parse_mode=ParseMode.MARKDOWN
        )
    else:
        await update.message.reply_text(
            f"[GAGAL] Gagal membatalkan order `#{ticket}`: {res.get('error', 'Unknown error')}",
            parse_mode=ParseMode.MARKDOWN,
        )


@authorized_admin_only
async def cmd_closeall(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot.execution_service:
        await update.message.reply_text("[PERINGATAN] ExecutionService tidak terhubung.")
        return

    if not ctx.args or ("-y" not in ctx.args and "--force" not in ctx.args):
        uid = update.effective_user.id if update.effective_user else 0
        nonce = store_nonce(bot, user_id=uid, payload={"action": "closeall"})
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("[ [DARURAT] CONFIRM CLOSE ALL ]", callback_data=f"closeall:confirm:{nonce}"),
                    InlineKeyboardButton("[ CANCEL ]", callback_data="cancel"),
                ]
            ]
        )
        await update.message.reply_text(
            "[DARURAT] *CONFIRMATION REQUIRED: CLOSE ALL POSITIONS*\n\n"
            "Are you sure you want to close ALL active open positions immediately?",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=keyboard,
        )
        return

    await update.message.reply_text("[DARURAT] Memproses penutupan seluruh posisi terbuka...")
    try:
        if hasattr(bot.execution_service, "close_all_positions"):
            result = await bot.execution_service.close_all_positions(comment="TG:CloseAll")
        elif hasattr(bot.execution_service, "kill_switch"):
            result = await bot.execution_service.kill_switch("Telegram /closeall command")
        else:
            result = {"status": "error", "message": "Method close_all_positions not available"}
        closed = result.get("closed", 0)
        total = result.get("total", 0)
        await update.message.reply_text(
            f"[BERHASIL] *Close All Selesai*: {closed}/{total} posisi berhasil ditutup.",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception as e:
        await update.message.reply_text(f"[GAGAL] Gagal menutup semua posisi: {e}")


@authorized_admin_only
async def cmd_approve(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args:
        await update.message.reply_text("Usage: /approve <analysis_id>")
        return
    try:
        analysis_id = int(ctx.args[0])
    except ValueError:
        await update.message.reply_text("[GAGAL] analysis_id harus berupa angka.")
        return
    if not bot.execution_service:
        await update.message.reply_text("[PERINGATAN] ExecutionService tidak terhubung.")
        return

    await update.message.reply_text(f"[MEMPROSES] Mengeksekusi analisis #{analysis_id}...")
    try:
        result = await bot.execution_service.execute_by_analysis_id(analysis_id)
        try:
            from monika.domain.risk.approval_hub import ApprovalHub

            user_id = update.effective_user.id if update.effective_user else "unknown"
            await ApprovalHub.get_instance().approve(str(analysis_id), operator=f"telegram:{user_id}")
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")
        await update.message.reply_text(f"[BERHASIL] {result.summary()}" if hasattr(result, "summary") else str(result))
    except Exception as e:
        await update.message.reply_text(f"[GAGAL] Gagal: {e}")


@authorized_admin_only
async def cmd_reject(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args:
        await update.message.reply_text("Usage: /reject <analysis_id>")
        return
    analysis_id_str = ctx.args[0]
    try:
        from monika.domain.risk.approval_hub import ApprovalHub

        user_id = update.effective_user.id if update.effective_user else "unknown"
        await ApprovalHub.get_instance().reject(
            str(analysis_id_str), operator=f"telegram:{user_id}", reason="Rejected via Telegram by admin"
        )
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")

    from monika.application.services.telegram_command_service import TelegramCommandService

    await TelegramCommandService.reject_trade_proposal(
        str(analysis_id_str),
        description=f"Trade proposal #{analysis_id_str} REJECTED by admin via Telegram",
    )
    await update.message.reply_text(f"[GAGAL] Analisis #{analysis_id_str} ditolak dan tidak akan dieksekusi.")
