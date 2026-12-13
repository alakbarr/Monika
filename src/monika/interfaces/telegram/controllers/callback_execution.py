"""
Position Management, ApprovalHub, and Trade Action Callback Sub-Controllers for Telegram.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from telegram import Update

logger = logging.getLogger(__name__)


async def handle_position_callback(bot: Any, update: Update, query: Any, data: str) -> bool:
    if data.startswith("close:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Close position is restricted to Admins.", show_alert=True)
            return True
        parts = data.split(":")
        try:
            ticket = int(parts[1])
            if ticket <= 0:
                raise ValueError("ticket must be > 0")
            volume = float(parts[2]) if len(parts) > 2 and parts[2] != "None" else None
            if volume is not None and (not math.isfinite(volume) or volume <= 0.0):
                raise ValueError("volume must be finite > 0")
        except ValueError, IndexError:
            await query.edit_message_text("Invalid position close parameters (fail-closed).")
            return True
        if bot.execution_service:
            result = await bot.execution_service.close_position_by_ticket(
                ticket, requested_by="telegram_admin", reason="Manual close", volume=volume, lots=volume
            )
            if result.get("success"):
                vol_txt = f" ({volume} L)" if volume else ""
                await query.edit_message_text(
                    f"Position #{ticket}{vol_txt} closed.\nProfit: {result.get('profit', 'N/A')}"
                )
            else:
                await query.edit_message_text(f"Close failed: {result.get('error')}")
        else:
            await query.edit_message_text("ExecutionService is not connected.")
        return True

    if data.startswith("be:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Breakeven move is restricted to Admins.", show_alert=True)
            return True
        ticket = int(data.split(":", 1)[1])
        await query.edit_message_text(f"Moving Stop Loss #{ticket} to breakeven...")
        from monika.application.bootstrap import resolve_shared_execution_service

        sync = getattr(bot, "execution_service", None) or resolve_shared_execution_service(settings=bot.settings)
        res = await sync.apply_immediate_breakeven(ticket=ticket)
        is_ok = (res.get("status") == "success") or (
            bool(res.get("success")) and int(res.get("updated_count", 0) or 0) > 0
        )
        if is_ok:
            await query.edit_message_text(f"Stop Loss #{ticket} moved to breakeven.")
        else:
            skipped_list = res.get("skipped") if isinstance(res.get("skipped"), list) else []
            skip_reason = skipped_list[0].get("reason") if skipped_list and isinstance(skipped_list[0], dict) else None
            err_msg = res.get("message") or skip_reason or res.get("error") or "Unknown"
            await query.edit_message_text(f"Breakeven failed for #{ticket}: {err_msg}")
        return True

    if data == "bulk_be":
        if not bot._is_admin(update):
            await query.answer("Access denied: Bulk breakeven is restricted to Admins.", show_alert=True)
            return True
        await query.edit_message_text("Moving all profitable positions to breakeven...")
        from monika.application.bootstrap import resolve_shared_execution_service

        sync = getattr(bot, "execution_service", None) or resolve_shared_execution_service(settings=bot.settings)
        res = await sync.apply_immediate_breakeven(only_profit=True)
        be_count = res.get("updated_count") if res.get("updated_count") is not None else res.get("breakeven_count", 0)
        await query.edit_message_text(f"Bulk breakeven applied to {be_count} position(s).")
        return True

    return False


async def handle_approval_callback(bot: Any, update: Update, query: Any, user_id: int, data: str) -> bool:
    if data.startswith("appr_yes:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Approval is restricted to Admins.", show_alert=True)
            return True
        token = data.split(":", 1)[1]
        from monika.domain.risk.approval_hub import ApprovalHub

        hub = ApprovalHub.get_instance()
        if hub.get_request(token) is None and hasattr(bot, "_resolve_action_agent"):
            agent = await bot._resolve_action_agent(user_id, token, query)
            if agent is not None:
                success, msg = await agent.confirm_action(token)
                status = "Approved:" if success else "Approval failed:"
                await query.edit_message_text(f"{status} {msg}")
                return True
        success, msg = await hub.approve(token, operator=f"tg_{user_id}")
        status = "Approved:" if success else "Approval failed:"
        await query.edit_message_text(f"{status} {msg}")
        return True

    if data.startswith("appr_no:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Rejection is restricted to Admins.", show_alert=True)
            return True
        token = data.split(":", 1)[1]
        from monika.domain.risk.approval_hub import ApprovalHub

        hub = ApprovalHub.get_instance()
        if hub.get_request(token) is None and hasattr(bot, "_resolve_action_agent"):
            agent = await bot._resolve_action_agent(user_id, token, query)
            if agent is not None:
                rej_msg = await agent.reject_action(token)
                await query.edit_message_text(rej_msg)
                return True
        await hub.reject(token, operator=f"tg_{user_id}", reason="Rejected via Telegram button")
        await query.edit_message_text(f"Approval request #{token[:8]} rejected.")
        return True

    return False


async def _execute_voice_proposal(bot: Any, query: Any, user_id: int, req: Any) -> None:
    trade = req.details or {}
    symbol = req.symbol
    action_type = (req.action_type or "").lower().strip()
    lots = float(trade.get("lots") or trade.get("volume") or 0.0)

    if action_type in ("close", "close_position", "exit", "flat"):
        ticket = trade.get("ticket") or trade.get("mt5_ticket")
        if ticket:
            res = await bot.execution_service.close_position_by_ticket(
                ticket=int(ticket),
                requested_by=f"tg_{user_id}",
                reason=f"Voice approval close #{ticket}",
                lots=lots if lots > 0 else None,
            )
            if res.get("success"):
                await query.edit_message_text(f"Position #{ticket} ({symbol}) closed.")
            else:
                await query.edit_message_text(f"Failed to close #{ticket}: {res.get('error', 'Unknown error')}")
        else:
            res = await bot.execution_service.close_positions_batch(
                filter_type="all",
                requested_by=f"tg_{user_id}",
                reason=f"Voice approval close symbol {symbol}",
                symbol=symbol if symbol and symbol != "ALL" else None,
            )
            closed = res.get("closed_tickets", [])
            failed = res.get("failed_tickets", [])
            if closed:
                await query.edit_message_text(f"Closed {len(closed)} position(s) for {symbol}.")
            elif failed:
                await query.edit_message_text(f"Failed to close positions: {res.get('errors')}")
            else:
                await query.edit_message_text(f"No open positions found for {symbol}.")
        return

    direction = action_type
    if direction not in ("buy", "sell"):
        await query.edit_message_text(f"Invalid action type '{action_type}' for order execution.")
        return
    if not math.isfinite(lots) or lots <= 0:
        await query.edit_message_text(
            "Rejected: Invalid or missing lot volume on voice order proposal. Execution cancelled."
        )
        return

    try:
        sl = float(trade["stop_loss"]) if trade.get("stop_loss") is not None else None
        tp = float(trade["take_profit"]) if trade.get("take_profit") is not None else None
    except TypeError, ValueError:
        sl = None
        tp = None

    if sl is None or not math.isfinite(sl) or sl <= 0.0:
        await query.edit_message_text(
            "Rejected: Stop Loss (SL > 0) is mandatory on voice order proposals (fail-closed)."
        )
        return
    if tp is not None and (not math.isfinite(tp) or tp <= 0.0):
        await query.edit_message_text("Rejected: Take Profit must be a positive finite number (fail-closed).")
        return
    if tp is not None:
        if direction == "buy" and tp <= sl:
            await query.edit_message_text("Rejected: BUY geometry violation — TP must exceed SL (fail-closed).")
            return
        if direction == "sell" and tp >= sl:
            await query.edit_message_text("Rejected: SELL geometry violation — TP must be below SL (fail-closed).")
            return

    from monika.application.services.telegram_command_service import TelegramCommandService

    res = await TelegramCommandService.execute_voice_approved_analysis(
        symbol=symbol,
        direction=direction,
        sl=sl,
        tp=tp,
        effective_lots=lots,
        transcript=str(trade.get("transcript", "")),
        execution_service=bot.execution_service,
    )
    if res.executed:
        await query.edit_message_text(
            f"Order {res.decision.upper()} {res.executed_lots} L {res.symbol} executed.\n"
            f"Price: {res.executed_price} · Ticket: #{res.mt5_ticket}"
        )
    else:
        reasons = "; ".join(res.risk_rejection_reasons) or res.mt5_error or "Rejected by RiskGate"
        await query.edit_message_text(f"Order blocked by RiskGate: {reasons}")


async def handle_trade_action_callback(bot: Any, update: Update, query: Any, user_id: int, data: str) -> bool:
    if data.startswith("confirm:") or data.startswith("approve:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Action confirmation is restricted to Admins.", show_alert=True)
            return True
        action_id = data.split(":", 1)[1]
        from monika.domain.risk.approval_hub import ApprovalHub

        hub = ApprovalHub.get_instance()
        req = hub.get_request(action_id)
        if req:
            await query.edit_message_text(f"Executing via ApprovalHub [{action_id}]...")
            success, msg = await hub.approve(action_id, operator=f"tg_{user_id}")
            if success and req.request_type == "trade_proposal" and bot.execution_service:
                try:
                    await _execute_voice_proposal(bot, query, user_id, req)
                except Exception as exec_err:
                    logger.error(f"[Bot] Failed to execute approved voice order: {exec_err}", exc_info=True)
                    await query.edit_message_text(f"Approval succeeded, but execution failed: {exec_err}")
            else:
                await query.edit_message_text(f"{'Approved:' if success else 'Failed:'} {msg}")
            return True

        agent = await bot._resolve_action_agent(user_id, action_id, query)
        if not agent:
            if action_id.isdigit() and bot.execution_service:
                await query.edit_message_text(f"Executing analysis #{action_id}...")
                try:
                    res = await bot.execution_service.execute_by_analysis_id(int(action_id))
                    await query.edit_message_text(res.summary() if hasattr(res, "summary") else str(res))
                except Exception as exec_err:
                    await query.edit_message_text(f"Execution failed for #{action_id}: {exec_err}")
                return True
            await query.edit_message_text("Session not found.")
            return True
        await query.edit_message_text("Executing action...")
        _success, msg = await agent.confirm_action(action_id)
        await query.edit_message_text(msg)
        return True

    if data.startswith("allow_session:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Session authorization is restricted to Admins.", show_alert=True)
            return True
        action_id = data.split(":", 1)[1]
        agent = await bot._resolve_action_agent(user_id, action_id, query)
        if not agent:
            if action_id.isdigit() and bot.execution_service:
                await query.edit_message_text(f"Executing analysis #{action_id}...")
                try:
                    res = await bot.execution_service.execute_by_analysis_id(int(action_id))
                    await query.edit_message_text(res.summary() if hasattr(res, "summary") else str(res))
                except Exception as exec_err:
                    await query.edit_message_text(f"Execution failed for #{action_id}: {exec_err}")
                return True
            await query.edit_message_text("Session not found.")
            return True
        await query.edit_message_text("Executing action and enabling session approval (4h)...")
        _success, msg = await agent.approve_for_session(action_id)
        await query.edit_message_text(msg)
        return True

    if data.startswith("reject:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Action rejection is restricted to Admins.", show_alert=True)
            return True
        action_id = data.split(":", 1)[1]
        from monika.domain.risk.approval_hub import ApprovalHub

        hub = ApprovalHub.get_instance()
        if hub.get_request(action_id):
            await hub.reject(action_id, operator=f"tg_{user_id}", reason="Cancelled via Telegram")
            await query.edit_message_text(f"Request [{action_id}] cancelled.")
            return True

        agent = await bot._resolve_action_agent(user_id, action_id, query)
        if not agent:
            if action_id.isdigit():
                from monika.application.services.telegram_command_service import TelegramCommandService

                await TelegramCommandService.reject_trade_proposal(
                    action_id,
                    description=f"Trade proposal #{action_id} REJECTED by admin via Telegram inline button",
                )
                await query.edit_message_text(f"Analysis #{action_id} rejected.")
                return True
            await query.edit_message_text("Session not found.")
            return True
        msg = await agent.reject_action(action_id)
        await query.edit_message_text(f"Rejected: {msg}")
        return True

    return False
