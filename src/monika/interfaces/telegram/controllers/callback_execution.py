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
            await query.answer("[AKSES DITOLAK] Close position command only permitted for Admin.", show_alert=True)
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
            await query.edit_message_text("[GAGAL] Parameter penutupan posisi tidak valid (Fail-Closed).")
            return True
        if bot.execution_service:
            result = await bot.execution_service.close_position_by_ticket(
                ticket, requested_by="telegram_admin", reason="Manual close", volume=volume, lots=volume
            )
            if result.get("success"):
                vol_txt = f" ({volume} lot)" if volume else ""
                await query.edit_message_text(
                    f"[BERHASIL] Posisi #{ticket}{vol_txt} ditutup.\nProfit: {result.get('profit', 'N/A')}"
                )
            else:
                await query.edit_message_text(f"[GAGAL] Gagal tutup: {result.get('error')}")
        else:
            await query.edit_message_text("[PERINGATAN] ExecutionService tidak terhubung.")
        return True

    if data.startswith("be:"):
        if not bot._is_admin(update):
            await query.answer("[AKSES DITOLAK] Hanya Admin yang dapat memindahkan SL ke breakeven.", show_alert=True)
            return True
        ticket = int(data.split(":", 1)[1])
        await query.edit_message_text(f"[MEMPROSES] Menggeser Stop Loss #{ticket} ke breakeven...")
        from monika.application.bootstrap import resolve_shared_execution_service

        sync = getattr(bot, "execution_service", None) or resolve_shared_execution_service(settings=bot.settings)
        res = await sync.apply_immediate_breakeven(ticket=ticket)
        if res.get("status") == "success":
            await query.edit_message_text(f"[BERHASIL] SL #{ticket} dipindahkan ke breakeven.")
        else:
            await query.edit_message_text(f"[GAGAL] Gagal breakeven #{ticket}: {res.get('message', 'Unknown')}")
        return True

    if data == "bulk_be":
        if not bot._is_admin(update):
            await query.answer("[AKSES DITOLAK] Hanya Admin yang dapat memindahkan SL ke breakeven.", show_alert=True)
            return True
        await query.edit_message_text("[MEMPROSES] Menggeser seluruh posisi profit ke breakeven...")
        from monika.application.bootstrap import resolve_shared_execution_service

        sync = getattr(bot, "execution_service", None) or resolve_shared_execution_service(settings=bot.settings)
        res = await sync.apply_immediate_breakeven(only_profit=True)
        await query.edit_message_text(
            f"[BERHASIL] Bulk Breakeven diterapkan pada {res.get('breakeven_count', 0)} posisi."
        )
        return True

    return False


async def handle_approval_callback(bot: Any, update: Update, query: Any, user_id: int, data: str) -> bool:
    if data.startswith("appr_yes:"):
        if not bot._is_admin(update):
            await query.answer("[AKSES DITOLAK] Approval hanya diizinkan untuk Admin.", show_alert=True)
            return True
        token = data.split(":", 1)[1]
        from monika.domain.risk.approval_hub import ApprovalHub

        success, msg = await ApprovalHub.get_instance().approve(token, operator=f"tg_{user_id}")
        icon = "✅ [DISETUJUI]" if success else "⚠️ [GAGAL]"
        await query.edit_message_text(f"{icon} {msg}")
        return True

    if data.startswith("appr_no:"):
        if not bot._is_admin(update):
            await query.answer("[AKSES DITOLAK] Penolakan hanya diizinkan untuk Admin.", show_alert=True)
            return True
        token = data.split(":", 1)[1]
        from monika.domain.risk.approval_hub import ApprovalHub

        await ApprovalHub.get_instance().reject(token, operator=f"tg_{user_id}", reason="Ditolak via tombol Telegram")
        await query.edit_message_text(f"❌ [DITOLAK] Permintaan approval #{token[:8]} dibatalkan.")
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
                await query.edit_message_text(f"[BERHASIL] Posisi #{ticket} ({symbol}) berhasil ditutup.")
            else:
                await query.edit_message_text(f"[GAGAL] Gagal menutup #{ticket}: {res.get('error', 'Unknown error')}")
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
                await query.edit_message_text(f"[BERHASIL] Ditutup {len(closed)} posisi untuk {symbol}.")
            elif failed:
                await query.edit_message_text(f"[GAGAL] Gagal menutup posisi: {res.get('errors')}")
            else:
                await query.edit_message_text(f"[INFO] Tidak ada posisi terbuka untuk {symbol}.")
        return

    direction = action_type
    if direction not in ("buy", "sell"):
        await query.edit_message_text(f"[GAGAL] Action type '{action_type}' tidak valid untuk eksekusi order.")
        return
    if not math.isfinite(lots) or lots <= 0:
        await query.edit_message_text(
            "[DITOLAK] Volume lot tidak valid atau tidak ditentukan pada proposal order. Eksekusi dibatalkan."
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
            "[DITOLAK] Stop Loss (SL > 0) wajib ditentukan pada proposal voice order (Fail-Closed)."
        )
        return
    if tp is not None and (not math.isfinite(tp) or tp <= 0.0):
        await query.edit_message_text("[DITOLAK] Take Profit harus berupa angka finite positif (Fail-Closed).")
        return
    if tp is not None:
        if direction == "buy" and tp <= sl:
            await query.edit_message_text(
                "[DITOLAK] Pelanggaran geometri BUY: TP harus lebih tinggi dari SL (Fail-Closed)."
            )
            return
        if direction == "sell" and tp >= sl:
            await query.edit_message_text(
                "[DITOLAK] Pelanggaran geometri SELL: TP harus lebih rendah dari SL (Fail-Closed)."
            )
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
            f"[BERHASIL] Order {res.decision.upper()} {res.executed_lots} lot {res.symbol} berhasil dieksekusi!\n"
            f"Harga: {res.executed_price} | Ticket: #{res.mt5_ticket}"
        )
    else:
        reasons = "; ".join(res.risk_rejection_reasons) or res.mt5_error or "Ditolak RiskGate"
        await query.edit_message_text(f"[GAGAL] Order diblokir RiskGate: {reasons}")


async def handle_trade_action_callback(bot: Any, update: Update, query: Any, user_id: int, data: str) -> bool:
    if data.startswith("confirm:") or data.startswith("approve:"):
        if not bot._is_admin(update):
            await query.answer("[AKSES DITOLAK] Action confirmation only permitted for Admin.", show_alert=True)
            return True
        action_id = data.split(":", 1)[1]
        from monika.domain.risk.approval_hub import ApprovalHub

        hub = ApprovalHub.get_instance()
        req = hub.get_request(action_id)
        if req:
            await query.edit_message_text(f"[MEMPROSES] Mengeksekusi via ApprovalHub [{action_id}]...")
            success, msg = await hub.approve(action_id, operator=f"tg_{user_id}")
            if success and req.request_type == "trade_proposal" and bot.execution_service:
                try:
                    await _execute_voice_proposal(bot, query, user_id, req)
                except Exception as exec_err:
                    logger.error(f"[Bot] Failed to execute approved voice order: {exec_err}", exc_info=True)
                    await query.edit_message_text(f"[PERINGATAN] Approval sukses tetapi eksekusi gagal: {exec_err}")
            else:
                await query.edit_message_text(f"{'[BERHASIL]' if success else '[GAGAL]'} {msg}")
            return True

        agent = await bot._resolve_action_agent(user_id, action_id, query)
        if not agent:
            if action_id.isdigit() and bot.execution_service:
                await query.edit_message_text(f"[MEMPROSES] Mengeksekusi analisis #{action_id}...")
                try:
                    res = await bot.execution_service.execute_by_analysis_id(int(action_id))
                    await query.edit_message_text(
                        f"[BERHASIL] {res.summary() if hasattr(res, 'summary') else str(res)}"
                    )
                except Exception as exec_err:
                    await query.edit_message_text(f"[GAGAL] Gagal eksekusi #{action_id}: {exec_err}")
                return True
            await query.edit_message_text("[GAGAL] Sesi tidak ditemukan.")
            return True
        await query.edit_message_text("[MEMPROSES] Mengeksekusi...")
        _success, msg = await agent.confirm_action(action_id)
        await query.edit_message_text(msg)
        return True

    if data.startswith("allow_session:"):
        if not bot._is_admin(update):
            await query.answer("[AKSES DITOLAK] Session authorization only permitted for Admin.", show_alert=True)
            return True
        action_id = data.split(":", 1)[1]
        agent = await bot._resolve_action_agent(user_id, action_id, query)
        if not agent:
            if action_id.isdigit() and bot.execution_service:
                await query.edit_message_text(f"[MEMPROSES] Mengeksekusi analisis #{action_id}...")
                try:
                    res = await bot.execution_service.execute_by_analysis_id(int(action_id))
                    await query.edit_message_text(
                        f"[BERHASIL] {res.summary() if hasattr(res, 'summary') else str(res)}"
                    )
                except Exception as exec_err:
                    await query.edit_message_text(f"[GAGAL] Gagal eksekusi #{action_id}: {exec_err}")
                return True
            await query.edit_message_text("[GAGAL] Sesi tidak ditemukan.")
            return True
        await query.edit_message_text("[MEMPROSES] Mengeksekusi dan mengaktifkan izin sesi (4h)...")
        _success, msg = await agent.approve_for_session(action_id)
        await query.edit_message_text(msg)
        return True

    if data.startswith("reject:"):
        if not bot._is_admin(update):
            await query.answer("[AKSES DITOLAK] Action rejection only permitted for Admin.", show_alert=True)
            return True
        action_id = data.split(":", 1)[1]
        from monika.domain.risk.approval_hub import ApprovalHub

        hub = ApprovalHub.get_instance()
        if hub.get_request(action_id):
            await hub.reject(action_id, operator=f"tg_{user_id}", reason="Dibatalkan via Telegram")
            await query.edit_message_text(f"[GAGAL] Permintaan [{action_id}] telah dibatalkan.")
            return True

        agent = await bot._resolve_action_agent(user_id, action_id, query)
        if not agent:
            if action_id.isdigit():
                from monika.application.services.telegram_command_service import TelegramCommandService

                await TelegramCommandService.reject_trade_proposal(
                    action_id,
                    description=f"Trade proposal #{action_id} REJECTED by admin via Telegram inline button",
                )
                await query.edit_message_text(f"[GAGAL] Analisis #{action_id} ditolak.")
                return True
            await query.edit_message_text("[GAGAL] Sesi tidak ditemukan.")
            return True
        msg = await agent.reject_action(action_id)
        await query.edit_message_text(f"[GAGAL] {msg}")
        return True

    return False
