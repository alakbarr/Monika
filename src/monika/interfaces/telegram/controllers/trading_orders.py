"""
Trading Order Execution, Close, Cancel, Reconcile, and Approval Controllers for Telegram.
"""

from __future__ import annotations

import asyncio
import html
import logging
import math
from typing import Any, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.core.streaming.markup_sanitizer import sanitize_telegram_html
from monika.interfaces.telegram.command_router import CommandRouter
from monika.interfaces.telegram.controllers.common import (
    authorized_admin_only,
    record_command_reply_outbound,
    store_nonce,
)

logger = logging.getLogger(__name__)


@authorized_admin_only
async def cmd_approvals(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    from monika.domain.risk.approval_hub import ApprovalHub
    from monika.interfaces.telegram.message_formatter import format_approvals_slip

    try:
        from monika.application.agent.chat.pending_actions import list_active_persisted_pending_actions

        open_reqs: list[Any] = list(ApprovalHub.get_instance().get_open_requests())
        seen_tokens: set[str] = {
            str(getattr(r, "token", None) or (r.get("id") if isinstance(r, dict) else "")) for r in open_reqs
        }
        for persisted in await list_active_persisted_pending_actions():
            if persisted.action_id not in seen_tokens:
                seen_tokens.add(persisted.action_id)
                open_reqs.append(
                    {
                        "id": persisted.action_id,
                        "action_id": persisted.action_id,
                        "symbol": str(persisted.params.get("symbol") or "ALL"),
                        "action_type": persisted.action_type,
                        "description": persisted.description,
                    }
                )
        safe_text = sanitize_telegram_html(format_approvals_slip(open_reqs))
        kb = []
        for req in open_reqs:
            token = str(
                (req.get("id") or req.get("action_id") or "")
                if isinstance(req, dict)
                else getattr(req, "token", getattr(req, "request_id", ""))
            )
            short_id = token[:6]
            kb.append(
                [
                    InlineKeyboardButton(f"Approve #{short_id}", callback_data=f"appr_yes:{token}"),
                    InlineKeyboardButton(f"Reject #{short_id}", callback_data=f"appr_no:{token}"),
                ]
            )
        await update.message.reply_text(
            safe_text,
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(kb) if kb else None,
        )
    except Exception as e:
        await update.message.reply_text(
            f"Error loading pending approvals: {html.escape(str(e))}", parse_mode=ParseMode.HTML
        )


@authorized_admin_only
async def cmd_reconcile(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_reconcile_text()
    await update.message.reply_text(sanitize_telegram_html(text), parse_mode=ParseMode.HTML)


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
        await update.message.reply_text("No active pending orders on MT5 broker.", parse_mode=ParseMode.HTML)
        return

    lines = ["<b>● ACTIVE MT5 PENDING ORDERS</b>\n"]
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
            f"• <b>#{ticket}</b> · <code>{sym}</code> {direction} {vol} L\n"
            f"  Open: <code>{price_open}</code> · SL: <code>{sl}</code> · TP: <code>{tp}</code>"
        )
        if ticket:
            kb.append(
                [InlineKeyboardButton(f"Cancel #{ticket} ({o.get('symbol', '')})", callback_data=f"cancel:{ticket}")]
            )

    orders_text = "\n\n".join(lines)
    await update.message.reply_text(
        orders_text,
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(kb) if kb else None,
    )
    await record_command_reply_outbound(update, command="orders", text=orders_text, category="position_alert")


@authorized_admin_only
async def cmd_close(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args:
        await update.message.reply_text(
            "Usage: <code>/close &lt;ticket&gt; [volume|percentage%]</code>\n"
            "Examples: <code>/close 12345</code>, <code>/close 12345 50%</code>, or <code>/close 12345 0.05</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    try:
        ticket = int(ctx.args[0].replace("#", ""))
    except ValueError:
        await update.message.reply_text("Ticket must be a valid integer.")
        return

    volume: Optional[float] = None
    if len(ctx.args) > 1:
        vol_arg = ctx.args[1].strip()
        if vol_arg.endswith("%"):
            try:
                pct_val = float(vol_arg.rstrip("%"))
            except ValueError:
                await update.message.reply_text("Invalid partial-close percentage format (fail-closed).")
                return
            if not math.isfinite(pct_val) or pct_val <= 0.0 or pct_val > 100.0:
                await update.message.reply_text("Partial-close percentage must be between 1% and 100%.")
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
                await update.message.reply_text(f"Failed to verify partial-close volume (fail-closed): {db_err}")
                return
        else:
            try:
                parsed_vol = float(vol_arg)
            except ValueError:
                await update.message.reply_text("Volume must be a valid positive number (fail-closed).")
                return
            if not math.isfinite(parsed_vol) or parsed_vol <= 0.0:
                await update.message.reply_text("Volume must be a finite number > 0 (fail-closed).")
                return
            volume = parsed_vol

    keyboard = CommandRouter.build_close_keyboard(ticket, volume=volume)
    vol_desc = f" ({volume} L)" if volume is not None else ""
    await update.message.reply_text(
        f"<b>▲ CONFIRM POSITION CLOSE</b>\nClose position <b>#{ticket}</b>{html.escape(vol_desc)}?",
        parse_mode=ParseMode.HTML,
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
                    lines = ["<b>● PENDING ORDERS</b>"]
                    for o in orders:
                        lines.append(
                            f"• Ticket <code>#{o.get('ticket')}</code>: <b>{html.escape(str(o.get('symbol', '')))}</b> "
                            f"{html.escape(str(o.get('type_str', '')).upper())} "
                            f"{o.get('volume_initial', o.get('volume'))} L @ <code>{o.get('price_open')}</code>"
                        )
                    lines.append("\nType <code>/cancel &lt;ticket&gt;</code> to cancel an order.")
                    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
                    return
                await update.message.reply_text("No active pending orders at this time.")
                return
            except Exception as exc:
                logger.debug("Pending order list fallback during /cancel usage check: %s", exc)
        await update.message.reply_text("Usage: <code>/cancel &lt;ticket&gt;</code>", parse_mode=ParseMode.HTML)
        return

    ticket_str = ctx.args[0].strip().replace("#", "")
    if not ticket_str.isdigit():
        await update.message.reply_text("Ticket must be a valid integer.")
        return

    ticket = int(ticket_str)
    if not bot.execution_service or not hasattr(bot.execution_service, "mt5"):
        await update.message.reply_text("MT5 ExecutionService is not connected.")
        return

    res = await bot.execution_service.mt5.cancel_order(ticket)
    if res.get("success"):
        await update.message.reply_text(
            f"Pending order <code>#{ticket}</code> has been cancelled.", parse_mode=ParseMode.HTML
        )
    else:
        await update.message.reply_text(
            f"Failed to cancel order <code>#{ticket}</code>: {html.escape(str(res.get('error', 'Unknown error')))}",
            parse_mode=ParseMode.HTML,
        )


@authorized_admin_only
async def cmd_closeall(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot.execution_service:
        await update.message.reply_text("ExecutionService is not connected.")
        return

    if not ctx.args or ("-y" not in ctx.args and "--force" not in ctx.args):
        uid = update.effective_user.id if update.effective_user else 0
        nonce = store_nonce(bot, user_id=uid, payload={"action": "closeall"})
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Confirm Close All", callback_data=f"closeall:confirm:{nonce}"),
                    InlineKeyboardButton("Cancel", callback_data="cancel"),
                ]
            ]
        )
        await update.message.reply_text(
            "<b>▲ CONFIRMATION REQUIRED · CLOSE ALL POSITIONS</b>\n\n"
            "Are you sure you want to close ALL active open positions immediately?",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        return

    await update.message.reply_text("Closing all open positions...")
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
            f"<b>● CLOSE ALL COMPLETE</b>: {closed}/{total} positions closed.",
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        await update.message.reply_text(f"Failed to close all positions: {e}")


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
        await update.message.reply_text("analysis_id must be a valid integer.")
        return
    if not bot.execution_service:
        await update.message.reply_text("ExecutionService is not connected.")
        return

    await update.message.reply_text(f"Executing analysis #{analysis_id}...")
    try:
        result = await bot.execution_service.execute_by_analysis_id(analysis_id)
        try:
            from monika.domain.risk.approval_hub import ApprovalHub

            user_id = update.effective_user.id if update.effective_user else "unknown"
            await ApprovalHub.get_instance().approve(str(analysis_id), operator=f"telegram:{user_id}")
        except Exception as exc:
            logger.debug("ApprovalHub approve sync skipped for %s: %s", analysis_id, exc)
        await update.message.reply_text(result.summary() if hasattr(result, "summary") else str(result))
    except Exception as e:
        await update.message.reply_text(f"Execution failed: {e}")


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
    except Exception as exc:
        logger.debug("ApprovalHub reject sync skipped for %s: %s", analysis_id_str, exc)

    from monika.application.services.telegram_command_service import TelegramCommandService

    await TelegramCommandService.reject_trade_proposal(
        str(analysis_id_str),
        description=f"Trade proposal #{analysis_id_str} REJECTED by admin via Telegram",
    )
    await update.message.reply_text(f"Analysis #{analysis_id_str} has been rejected and will not be executed.")
