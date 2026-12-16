# ==============================================================================
# File: application/agent/chat/action_execution.py
# ==============================================================================

"""
Trade action execution, order dispatcher, and database mutation execution.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, AsyncContextManager, Dict, Optional

from monika.application.agent.chat.base import _ChatAgentBase, _get_chat_runtime, _get_chat_store, logger
from monika.application.agent.chat.pending_actions import PendingAction


def get_session() -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via AgentChatStorePort."""
    return _get_chat_store().open_tx()


class ActionExecutionComponent(_ChatAgentBase):
    """Mixin handling action execution and database mutations."""

    async def _execute_action(self, action: PendingAction) -> str:
        """Meneruskan aksi yang dikonfirmasi ke ExecutionService."""
        from monika.application.bootstrap import resolve_shared_execution_service

        svc = getattr(self, "execution_service", None) or resolve_shared_execution_service(settings=self.settings)
        params = action.params

        if action.action_type == "place_order":
            # Build a minimal AssetAnalysis-like object for ExecutionService
            symbol = str(params.get("symbol") or "")
            direction = str(params.get("direction") or "")
            if not symbol or not direction:
                return "[GAGAL] Order ditolak: parameter 'symbol' dan 'direction' wajib diisi."

            async with get_session() as session:
                from monika.application.analysis.tools.tool_executor import ToolExecutor

                executor = ToolExecutor(session, settings=self.settings)
                self._instrument_executor(executor)
                val_errs = await executor._validate_manual_order_structural(
                    symbol=symbol,
                    direction=direction,
                    entry_price=params.get("entry_price"),
                    stop_loss=params.get("stop_loss"),
                    take_profit=params.get("take_profit"),
                )
                if val_errs:
                    return (
                        f"[GAGAL] Order ditolak oleh validasi struktural (ADR-band/R:R/SL-TP alignment):\n"
                        + "\n".join(f"• {err}" for err in val_errs)
                    )

                # Slippage validation: Only apply price drift check to market orders. For limit/stop, validate entry side.
                order_type = str(params.get("order_type", "market")).lower()
                curr_price, is_stale, _ = await svc._get_current_price(symbol, direction)
                if is_stale:
                    return f"[GAGAL] Order ditolak: Data harga broker untuk {symbol} kedaluwarsa (stale price). Silakan periksa koneksi feed broker."
                if curr_price is None:
                    return f"[GAGAL] Order ditolak: Gagal mengambil harga pasar terkini untuk {symbol} dari broker."

                if params.get("_entry_snapshot_missing"):
                    return (
                        "[GAGAL] Order ditolak: Tidak ada snapshot harga entry terverifikasi saat proposal dibuat. "
                        "Silakan ajukan ulang proposal dengan harga pasar aktif."
                    )
                proposed_entry = params.get("entry_price")
                if order_type == "market":
                    if proposed_entry is None:
                        proposed_entry = curr_price
                        params["entry_price"] = curr_price
                    atr_res = await executor.execute("get_atr", {"symbol": symbol, "timeframe": "H1"})
                    atr_val = atr_res.get("atr_14") if isinstance(atr_res, dict) else None
                    if atr_val is None or float(atr_val) <= 0.0:
                        return f"[GAGAL] Order ditolak: Data ATR untuk {symbol} tidak tersedia. Silakan periksa koneksi feed broker."
                    atr = float(atr_val)
                    max_allowed_slippage = atr * 0.5
                    price_drift = abs(curr_price - proposed_entry)
                    if price_drift > max_allowed_slippage:
                        return f"[GAGAL] Order kedaluwarsa karena harga bergerak melebihi batas toleransi slippage (0.5 ATR / {price_drift:.5f} vs max {max_allowed_slippage:.5f}). Silakan ajukan ulang."
                elif order_type in ("limit", "buy_limit", "sell_limit", "stop", "buy_stop", "sell_stop"):
                    if proposed_entry is None:
                        return f"[GAGAL] Pending order ({order_type}) wajib menyertakan entry_price."
                    entry_val = float(proposed_entry)
                    if order_type in ("limit", "buy_limit", "sell_limit"):
                        if direction == "buy" and entry_val >= curr_price:
                            return f"[GAGAL] Buy Limit entry ({entry_val:.5f}) harus berada di bawah harga pasar saat ini ({curr_price:.5f})."
                        if direction == "sell" and entry_val <= curr_price:
                            return f"[GAGAL] Sell Limit entry ({entry_val:.5f}) harus berada di atas harga pasar saat ini ({curr_price:.5f})."
                    else:
                        is_buy_stop = order_type == "buy_stop" or (order_type == "stop" and direction == "buy")
                        is_sell_stop = order_type == "sell_stop" or (order_type == "stop" and direction == "sell")
                        if is_buy_stop and entry_val <= curr_price:
                            return f"[GAGAL] Buy Stop entry ({entry_val:.5f}) harus berada di atas harga pasar saat ini ({curr_price:.5f})."
                        if is_sell_stop and entry_val >= curr_price:
                            return f"[GAGAL] Sell Stop entry ({entry_val:.5f}) harus berada di bawah harga pasar saat ini ({curr_price:.5f})."

                sl_val = params.get("stop_loss")
                tp_val = params.get("take_profit")
                analysis = await _get_chat_store().create_manual_order_analysis(
                    tx=session,
                    symbol=symbol,
                    direction=direction,
                    generated_at=datetime.now(timezone.utc),
                    confidence=float(params.get("confidence", 0.7)),
                    entry_zone_json=json.dumps(
                        {
                            "type": params.get("order_type", "market"),
                            "price": params.get("entry_price"),
                        }
                    ),
                    stop_loss=float(sl_val) if sl_val is not None else None,
                    take_profit=float(tp_val) if tp_val is not None else None,
                    rationale=str(params.get("rationale", "Proposed via Telegram chat (Structural Validation Passed)")),
                    reevaluation_trigger_json=json.dumps({"type": "time", "detail": "Re-evaluate in 6h"}),
                )

                result = await svc.execute_analysis(
                    session,
                    analysis,
                    account_equity=None,
                )

            if result.executed:
                msg = (
                    f"[OK] Order placed!\n"
                    f"Symbol: {result.symbol}\n"
                    f"Direction: {result.decision.upper()}\n"
                    f"Lots: {result.executed_lots}\n"
                    f"Price: {result.executed_price}\n"
                    f"Ticket: {result.mt5_ticket}"
                )
                try:
                    j_res = await _get_chat_runtime().record_trade_to_workspace(
                        self.settings,
                        {
                            "symbol": result.symbol,
                            "action": result.decision.upper(),
                            "volume": result.executed_lots,
                            "price": result.executed_price,
                            "ticket": result.mt5_ticket,
                            "stop_loss": params.get("stop_loss"),
                            "take_profit": params.get("take_profit"),
                            "thesis": params.get("rationale", "Executed via Telegram confirmation"),
                            "status": "OPEN",
                        },
                    )
                    if j_res.obsidian_path:
                        msg += f"\n Obsidian: `{j_res.obsidian_path}`"
                    if j_res.excel_path:
                        msg += f"\n[LAPORAN] Spreadsheet: `{j_res.excel_path}`"
                except Exception as je:
                    logger.debug(f"[WorkspaceJournal] auto-journal failed: {je}")
                return msg
            else:
                reasons = "; ".join(result.risk_rejection_reasons) or result.mt5_error or "Unknown"
                return f"[GAGAL] Order blocked: {reasons}"

        elif action.action_type == "close_position":
            raw_ticket = params.get("ticket")
            if raw_ticket is None:
                return "[ERROR] Ticket number missing for close_position."
            try:
                ticket = int(raw_ticket)
            except ValueError:
                return f"[ERROR] Invalid ticket format: {raw_ticket}"
            vol_val = params.get("volume") or params.get("lots")
            vol_f = float(vol_val) if vol_val is not None else None
            result = await svc.close_position_by_ticket(
                ticket, requested_by="telegram_user", reason=params.get("reason", ""), volume=vol_f
            )
            if result.get("success"):
                msg = f"[OK] Position #{ticket} closed. Profit: {result.get('profit', 'N/A')}"
                try:
                    j_res = await _get_chat_runtime().record_trade_to_workspace(
                        self.settings,
                        {
                            "symbol": params.get("symbol", "POSITION"),
                            "action": "CLOSE",
                            "ticket": ticket,
                            "exit_price": result.get("price"),
                            "profit": result.get("profit"),
                            "status": "CLOSED",
                            "thesis": params.get("reason", "Manual close via Telegram"),
                        },
                    )
                    if j_res.obsidian_path:
                        msg += f"\n Obsidian: `{j_res.obsidian_path}`"
                    if j_res.excel_path:
                        msg += f"\n[LAPORAN] Spreadsheet: `{j_res.excel_path}`"
                except Exception as je:
                    logger.debug(f"[WorkspaceJournal] auto-journal failed: {je}")
                return msg
            return f"[ERROR] Close failed: {result.get('error')}"

        elif action.action_type == "close_all_positions":
            reason = params.get("reason", "Close all positions requested via Chat")
            filter_type = params.get("filter_type") or params.get("filter") or "all"
            if filter_type == "profit":
                filter_type = "profit_only"
            elif filter_type == "loss":
                filter_type = "loss_only"
            try:
                if hasattr(svc, "close_positions_batch"):
                    res = await svc.close_positions_batch(
                        filter_type=filter_type, requested_by="chat_user", reason=reason
                    )
                    closed_cnt = res.get("closed_count", 0)
                    failed_cnt = res.get("failed_count", 0)
                    return f"[OK] Closed {closed_cnt} positions (filter={filter_type}, failed={failed_cnt}). Summary: {res.get('closed_tickets')}"
                else:
                    res = await svc.kill_switch(reason=reason)
                    return f"[STOP] [OK] Closed all positions via kill switch. Summary: {res}"
            except Exception as e:
                return f"[ERROR] Failed to execute close positions: {e}"

        elif action.action_type == "cancel_order":
            raw_ticket = params.get("ticket") or params.get("order_id") or params.get("id")
            if raw_ticket is None:
                return "[ERROR] Order ticket number missing for cancel_order."
            try:
                ticket = int(raw_ticket)
            except ValueError:
                return f"[ERROR] Invalid ticket format: {raw_ticket}"
            if getattr(svc, "mt5", None):
                try:
                    success = await svc.mt5.cancel_order(ticket)
                    if success:
                        return f"[OK] [OK] Pending order #{ticket} successfully cancelled."
                    return f"[GAGAL] [ERROR] Failed to cancel pending order #{ticket} on MT5 terminal."
                except Exception as e:
                    return f"[ERROR] Error cancelling order #{ticket}: {e}"
            return "[ERROR] MT5 execution client unavailable."

        elif action.action_type == "close_paper_trade":
            import monika.core.primitives.clock as clock
            from monika.application.analytics.paper_tracker import PaperTracker

            trade_id = params.get("trade_id") or params.get("ticket") or params.get("id")
            symbol = params.get("symbol")
            parsed_trade_id: Optional[int] = None
            if trade_id:
                try:
                    parsed_trade_id = int(trade_id)
                except ValueError:
                    logger.debug("Invalid paper trade_id=%r; ignoring numeric filter", trade_id)
            async with get_session() as session:
                store = _get_chat_store()
                closed = await store.close_open_paper_trade(
                    tx=session,
                    trade_id=parsed_trade_id,
                    symbol=None if trade_id else (str(symbol) if symbol else None),
                    closed_at=clock.now(),
                )
                if closed is None:
                    return f"[ERROR] Open paper trade not found for id={trade_id} / symbol={symbol}."

                tracker = PaperTracker(self.settings)
                await tracker._close_linked_position(session, closed.record)
                await store.commit_tx(tx=session)
                msg = f"[OK] Paper trade #{closed.trade_id} ({closed.symbol}) closed manually @ {closed.exit_price:.5f}. Realized PnL: {closed.pnl_pct:+.2f}%"
                try:
                    await _get_chat_runtime().record_trade_to_workspace(
                        self.settings,
                        {
                            "symbol": closed.symbol,
                            "action": f"CLOSE_{closed.direction.upper()}",
                            "ticket": f"PAPER-{closed.trade_id}",
                            "volume": closed.lots,
                            "entry_price": closed.entry_price,
                            "price": closed.exit_price,
                            "pnl_pct": closed.pnl_pct,
                            "status": "CLOSED",
                            "thesis": f"Paper trade closed manually. Realized PnL: {closed.pnl_pct:+.2f}%",
                        },
                    )
                except Exception as je:
                    logger.debug(f"[WorkspaceJournal] paper auto-journal failed: {je}")
                return msg

        elif action.action_type == "modify_paper_sl_tp":
            trade_id = params.get("trade_id") or params.get("id")
            symbol = params.get("symbol")
            sl = params.get("sl")
            tp = params.get("tp")
            parsed_trade_id = None
            if trade_id:
                try:
                    parsed_trade_id = int(trade_id)
                except ValueError:
                    logger.debug("Invalid paper trade_id=%r; ignoring numeric filter", trade_id)
            async with get_session() as session:
                modified = await _get_chat_store().modify_open_paper_trade_sl_tp(
                    tx=session,
                    trade_id=parsed_trade_id,
                    symbol=None if trade_id else (str(symbol) if symbol else None),
                    stop_loss=float(sl) if sl is not None else None,
                    take_profit=float(tp) if tp is not None else None,
                )
                if modified is None:
                    return "[ERROR] Open paper trade not found."
                return f"[OK] Paper trade #{modified.trade_id} ({modified.symbol}) modified: SL={modified.stop_loss}, TP={modified.take_profit}"

        elif action.action_type == "cancel_trigger":
            trigger_id = params.get("trigger_id") or params.get("id")
            if not trigger_id:
                return "[ERROR] Trigger ID required."
            try:
                trig_id_int = int(trigger_id)
            except ValueError:
                return f"[ERROR] Invalid trigger ID format: {trigger_id}"
            async with get_session() as session:
                cancelled_id = await _get_chat_store().cancel_trade_trigger(tx=session, trigger_id=trig_id_int)
                if cancelled_id is None:
                    return f"[ERROR] Trigger #{trigger_id} not found."
                return f"[OK] Trigger #{cancelled_id} cancelled."

        elif action.action_type == "pause_trading":
            from monika.application.bootstrap import resolve_shared_risk_gate

            dur_raw = params.get("duration") or params.get("duration_hours") or params.get("duration_str")
            duration_hours = None
            if dur_raw:
                import re

                s = str(dur_raw).lower().strip()
                m = re.match(r"^(\d+(?:\.\d+)?)\s*(m|min|mins|menit|minutes?|h|hr|hrs|jam|hours?|d|hari|days?)$", s)
                if m:
                    val = float(m.group(1))
                    unit = m.group(2)
                    if unit.startswith("m"):
                        duration_hours = val / 60.0
                    elif unit.startswith("d") or unit == "hari":
                        duration_hours = val * 24.0
                    else:
                        duration_hours = val
                else:
                    try:
                        duration_hours = float(s)
                    except ValueError:
                        import logging as _logging

                        _logging.getLogger("monika.suppressed").debug("suppressed")
            elif "besok" in str(params.get("reason", "")).lower():
                duration_hours = 12.0

            reason = params.get("reason", "Paused via Telegram chat")
            async with get_session() as session:
                gate = resolve_shared_risk_gate(self.settings)
                await gate.pause_trading(session, reason, duration_hours=duration_hours)
            if duration_hours:
                return f"[PAUSED] Trading paused for {duration_hours:g} hours. Auto-unpause scheduled."
            return "[PAUSED] Trading paused."

        elif action.action_type == "resume_trading":
            from monika.application.bootstrap import resolve_shared_risk_gate

            async with get_session() as session:
                gate = resolve_shared_risk_gate(self.settings)
                await gate.resume_trading(session, allow_clear_emergency=False, clear_disk_flag=False)
            return "[RESUMED] Trading resumed."

        elif action.action_type == "modify_sl_tp":
            raw_ticket = params.get("ticket")
            if raw_ticket is None:
                return "[ERROR] Ticket number missing for modify_sl_tp."
            try:
                ticket = int(raw_ticket)
            except ValueError:
                return f"[ERROR] Invalid ticket format: {raw_ticket}"
            sl = params.get("sl")
            tp = params.get("tp")
            result = await svc.modify_position_sl_tp(ticket, sl=sl, tp=tp, requested_by="telegram_chat")
            if result.get("success"):
                return f"[OK] Position #{ticket} modified: SL={sl}, TP={tp}"
            return f"[ERROR] Modify failed: {result.get('error')}"

        elif action.action_type == "save_market_intelligence":
            from monika.application.analysis.tools.tool_executor import ToolExecutor

            async with get_session() as session:
                executor = ToolExecutor(session, settings=self.settings)
                self._instrument_executor(executor)
                res = await executor._tool_save_market_intelligence(params)
                if res.get("status") == "success":
                    return f"[OK] Market Intelligence berhasil disimpan!\nID: #{res.get('intel_id')}\nJudul: {res.get('title')}\nDirective: {res.get('directive')}"
                else:
                    return f"[GAGAL] Gagal menyimpan Market Intelligence: {res.get('error')}"

        elif action.action_type in ("secure_positions", "bulk_breakeven"):
            only_profit = params.get("only_profit", True)
            symbol = params.get("symbol")
            if hasattr(svc, "apply_immediate_breakeven"):
                res = await svc.apply_immediate_breakeven(
                    only_profit=only_profit, symbol=symbol, requested_by="telegram_chat"
                )
                return f"[KEAMANAN] [OK] {res.get('message', 'Positions secured to Breakeven.')}\nUpdated: {res.get('updated_count', 0)}, Skipped: {res.get('skipped_count', 0)}"
            return "[ERROR] Execution service does not support bulk breakeven."

        elif action.action_type == "cancel_stale_pending_orders":
            from monika.application.analysis.tools.handlers.trade_intel import handle_cancel_stale_pending_orders

            max_age = float(params.get("max_age_hours", 24))
            res = await handle_cancel_stale_pending_orders({"max_age_hours": max_age})
            if res.get("status") == "success":
                return f"[OK] Stale orders cancelled: {res.get('canceled_count', 0)} cancelled, {res.get('failed_count', 0)} failed."
            return f"[ERROR] Failed to cancel stale orders: {res.get('error')}"

        elif action.action_type == "set_trailing_stop":
            from monika.application.analysis.tools.handlers.position_mgmt import handle_set_trailing_stop

            async with get_session() as session:
                res = await handle_set_trailing_stop(params, session=session, settings=self.settings)
                if res.get("success"):
                    return f"[OK] Trailing stop configured: updated {res.get('updated_count', 0)} positions ({res.get('updated_tickets', [])})."
                return f"[ERROR] Failed to set trailing stop: {res.get('error') or res.get('message')}"

        elif action.action_type == "update_config":
            if not getattr(self, "is_admin", False):
                return "[GAGAL] Akses Ditolak: Perubahan konfigurasi hanya diizinkan untuk Admin."
            key = params.get("key") or params.get("parameter")
            value = params.get("value")
            if not key or value is None:
                return "[ERROR] Parameter 'key' and 'value' required for update_config."
            async with get_session() as session:
                await _get_chat_store().upsert_system_config_value(
                    tx=session,
                    key=str(key),
                    value=str(value),
                )
                try:
                    from monika.application.bootstrap import resolve_shared_risk_gate

                    gate = getattr(svc, "risk_gate", None) or resolve_shared_risk_gate(self.settings)
                    if hasattr(gate, "update_parameters"):
                        gate.update_parameters({str(key): value})
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")
                return f"[OK] Configuration '{key}' updated to '{value}'."

        elif action.action_type == "update_user_preference":
            user_id = str(self.user_id)
            cat = str(params.get("category") or "general")
            key = str(params.get("key") or "preference")
            val = params.get("value")
            val_json = json.dumps(val) if not isinstance(val, str) else val
            async with get_session() as session:
                await _get_chat_store().upsert_user_preference(
                    tx=session,
                    user_id=user_id,
                    category=cat,
                    key=key,
                    value_json=val_json,
                )
                return f"[OK] User preference updated: [{cat}] {key} = {val_json}"

        elif action.action_type == "db_mutation":
            return await self._execute_db_mutation(params)

        elif action.action_type == "execute_terminal_command":
            if not getattr(self, "is_admin", False):
                return "[GAGAL] Akses Ditolak: Perintah terminal hanya diizinkan untuk Admin."
            from monika.application.analysis.tools.tool_executor import ToolExecutor

            async with get_session() as session:
                executor = ToolExecutor(session, settings=self.settings)
                res = await executor.execute("terminal", params)
                return f"[TERMINAL OUTPUT]\n{res}"

        elif action.action_type == "desktop_gui_action":
            if not getattr(self, "is_admin", False):
                return "[GAGAL] Akses Ditolak: Aksi desktop GUI hanya diizinkan untuk Admin."
            from monika.application.analysis.tools.tool_executor import ToolExecutor

            async with get_session() as session:
                executor = ToolExecutor(session, settings=self.settings)
                res = await executor.execute("computer_use", params)
                return f"[GUI ACTION RESULT]\n{res}"

        elif action.action_type == "mcp_write":
            if not getattr(self, "is_admin", False):
                return "[GAGAL] Akses Ditolak: MCP write hanya diizinkan untuk Admin."
            tool_name = str(params.get("tool_name") or "")
            tool_args = params.get("args") or {}
            if not tool_name.startswith("mcp_"):
                return "[ERROR] MCP write proposal is missing a valid MCP tool name."
            if not isinstance(tool_args, dict):
                return "[ERROR] MCP write proposal args must be an object."
            from monika.application.analysis.tools.tool_executor import ToolExecutor

            async with get_session() as session:
                executor = ToolExecutor(session, settings=self.settings)
                res = await executor.execute(tool_name, tool_args)
                return f"[MCP WRITE OUTPUT]\n{res}"

        elif action.action_type == "file_write":
            if not getattr(self, "is_admin", False):
                return "[GAGAL] Akses Ditolak: File write hanya diizinkan untuk Admin."
            from monika.core.security.tool_classification import FILE_WRITE_TOOLS

            tool_name = str(params.get("tool_name") or "")
            tool_args = params.get("args") or {}
            if tool_name not in FILE_WRITE_TOOLS:
                return "[ERROR] File write proposal is missing a valid file tool name."
            if not isinstance(tool_args, dict):
                return "[ERROR] File write proposal args must be an object."
            from monika.application.analysis.tools.tool_executor import ToolExecutor

            async with get_session() as session:
                executor = ToolExecutor(session, settings=self.settings)
                res = await executor.execute(tool_name, tool_args)
                return f"[FILE WRITE OUTPUT]\n{res}"

        elif action.action_type == "hitl_tool_execution":
            if not getattr(self, "is_admin", False):
                return "[GAGAL] Akses Ditolak: Eksekusi tool terproteksi hanya diizinkan untuk Admin."
            from monika.application.analysis.tools.tool_executor import ToolExecutor
            from monika.core.security.terminal_guard import (
                SecurityViolationError,
                assert_safe_write_path,
                is_hardline_blocked_command,
            )
            from monika.core.security.tool_classification import HITL_TOOL_EXECUTION_ALLOWLIST

            tool_name = str(params.get("tool_name") or "").strip().lower()
            tool_args = params.get("args") or {}
            if tool_name not in HITL_TOOL_EXECUTION_ALLOWLIST:
                return f"[ERROR] Tool '{tool_name}' tidak termasuk dalam allowlist HITL execution."
            if not isinstance(tool_args, dict):
                return "[ERROR] HITL tool execution args must be an object."

            if tool_name == "terminal_interactive_send":
                raw_input = str(tool_args.get("input_text") or "")
                blocked, reason = is_hardline_blocked_command(raw_input)
                if blocked:
                    return f"[GAGAL] Diblokir oleh TerminalGuard: {reason}"
                sid = str(tool_args.get("session_id") or "default")
                buffers: Dict[str, str] = getattr(self, "_pty_stdin_buffers", {})
                if not isinstance(buffers, dict):
                    buffers = {}
                accumulated = (buffers.get(sid, "") + raw_input)[-4096:]
                blocked_acc, reason_acc = is_hardline_blocked_command(accumulated)
                if blocked_acc:
                    buffers[sid] = ""
                    self._pty_stdin_buffers = buffers
                    return f"[GAGAL] Diblokir oleh TerminalGuard (akumulasi stdin): {reason_acc}"
                if tool_args.get("submit", True) or "\n" in raw_input or "\r" in raw_input:
                    buffers[sid] = ""
                else:
                    buffers[sid] = accumulated
                self._pty_stdin_buffers = buffers
            elif tool_name in (
                "terminal_interactive_open",
                "terminal_interactive_signal",
                "terminal_interactive_close",
            ):
                sid = str(tool_args.get("session_id") or "")
                if tool_name == "terminal_interactive_close" and sid:
                    buffers_close: Dict[str, str] = getattr(self, "_pty_stdin_buffers", {})
                    if isinstance(buffers_close, dict):
                        buffers_close.pop(sid, None)
            elif tool_name in ("save_script", "create_skill"):
                raw_name = str(
                    tool_args.get("filename") or tool_args.get("name") or tool_args.get("path") or ""
                ).strip()
                if raw_name:
                    try:
                        assert_safe_write_path(raw_name)
                    except SecurityViolationError as sec_err:
                        return f"[GAGAL] Path tidak diizinkan oleh SafetyFortress: {sec_err}"

            async with get_session() as session:
                executor = ToolExecutor(session, settings=self.settings)
                executor.is_admin = True
                settings_p = getattr(self, "settings_path", None)
                if settings_p is not None:
                    executor.settings_path = settings_p
                reload_fn = getattr(self, "reload_llm_settings", None)
                if callable(reload_fn):
                    executor.reload_llm_settings = reload_fn
                res = await executor.execute(tool_name, tool_args)
                return f"[HITL TOOL OUTPUT]\n{res}"

        elif action.action_type == "exit_plan_mode":
            if not getattr(self, "is_admin", False):
                return "[GAGAL] Akses Ditolak: exit_plan_mode hanya diizinkan untuk Admin."
            from monika.application.analysis.tools.tool_executor import ToolExecutor

            raw_args = params.get("args")
            tool_args: Dict[str, Any] = dict(raw_args) if isinstance(raw_args, dict) else {}
            async with get_session() as session:
                executor = ToolExecutor(session, settings=self.settings)
                guard_obj = getattr(getattr(self, "guardrail_controller", None), "plan_mode", None)
                exec_ctx: Dict[str, Any] = {"operator_approved": True}
                if guard_obj is not None:
                    exec_ctx["plan_mode_guard"] = guard_obj
                from monika.application.analysis.tools.unified_registry import unified_tool_registry

                res = await unified_tool_registry.dispatch(
                    "exit_plan_mode",
                    {"approved": True, **tool_args},
                    context=exec_ctx,
                    session=session,
                )
                return f"[PLAN MODE EXITED]\n{res}"

        elif action.action_type == "partial_close_and_breakeven":
            raw_ticket = params.get("ticket")
            if raw_ticket is None:
                return "[ERROR] Ticket number missing for partial_close_and_breakeven."
            try:
                ticket = int(raw_ticket)
            except ValueError:
                return f"[ERROR] Invalid ticket format: {raw_ticket}"
            vol_val = params.get("volume") or params.get("lots")
            if vol_val is None:
                return "[ERROR] Volume to close is required for partial_close_and_breakeven."
            vol_f = float(vol_val)

            close_res = await svc.close_position_by_ticket(
                ticket, requested_by="telegram_user", reason=params.get("reason", "Partial profit take"), volume=vol_f
            )
            if not close_res.get("success"):
                return f"[ERROR] Partial close failed: {close_res.get('error')}"

            async with get_session() as session:
                entry_price = await _get_chat_store().get_position_entry_price_by_ticket(
                    tx=session,
                    broker_ticket=ticket,
                )
            if entry_price is None and hasattr(svc, "mt5") and svc.mt5:
                try:
                    mt5_positions = await svc.mt5.get_open_positions()
                except Exception as q_err:
                    return (
                        f"[OK] Partial close of {vol_f} lots on #{ticket} succeeded "
                        f"(Profit: {close_res.get('profit', 'N/A')}), but querying MT5 to set BE failed: {q_err}"
                    )
                for p in mt5_positions:
                    if getattr(p, "ticket", None) == ticket:
                        entry_price = getattr(p, "price_open", None)
                        break

            if entry_price is not None:
                mod_res = await svc.modify_position_sl_tp(ticket, sl=entry_price, requested_by="telegram_chat")
                if mod_res.get("success"):
                    return f"[OK] Partial close of {vol_f} lots on #{ticket} succeeded (Profit: {close_res.get('profit', 'N/A')}), and SL moved to Breakeven ({entry_price})."
                else:
                    return f"[OK] Partial close of {vol_f} lots on #{ticket} succeeded, but moving SL to Breakeven returned: {mod_res.get('error')}"
            return f"[OK] Partial close of {vol_f} lots on #{ticket} succeeded (Profit: {close_res.get('profit', 'N/A')}), but open position not found to set BE."

        elif action.action_type == "activate_strategy_profile":
            return await self._execute_activate_strategy_profile(params)

        elif action.action_type == "rollback_strategy_profile":
            return await self._execute_rollback_strategy_profile()

        return f"Unknown action type: {action.action_type}"

    async def _execute_activate_strategy_profile(self, params: dict[str, Any]) -> str:
        """Verify HMAC, check FR-5.3 graduation, apply profile, seed EvidenceStore & DecayMonitor, and reload."""
        if not getattr(self, "is_admin", False):
            return "[GAGAL] Akses Ditolak: Aktivasi profil strategi hanya diizinkan untuk Admin."
        profile_id = str(params.get("profile_id") or "").strip()
        if not profile_id:
            return "[GAGAL] Parameter 'profile_id' wajib diisi."

        from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor
        from monika.application.services.config_management_service import ConfigManagementService
        from monika.core.config.custom_strategy_profiles import (
            load_custom_profiles,
            verify_profile_certification_signature,
        )
        from monika.core.config.settings import load_settings
        from monika.core.config.strategy_profiles import StrategyProfileService
        from monika.domain.ports.risk_ports import get_default_evidence_store
        from monika.domain.risk._approval_models import _resolve_mandate_secret

        try:
            spec = StrategyProfileService.get_profile(profile_id)
        except Exception as exc:
            return f"[GAGAL] Profil strategi '{profile_id}' tidak ditemukan: {exc}"

        cert_ok = True
        if getattr(spec, "is_custom", False):
            custom_spec = load_custom_profiles().get(spec.profile_id)
            if custom_spec is None:
                return f"[GAGAL] Spesifikasi profil kustom '{spec.profile_id}' tidak ditemukan."
            active_sec, prev_sec, _ = _resolve_mandate_secret()
            cert_ok, cert_msg = verify_profile_certification_signature(
                custom_spec, active_secret=active_sec, previous_secret=prev_sec
            )
            if not cert_ok:
                return f"[GAGAL] Verifikasi sertifikasi HMAC profil '{spec.profile_id}' ditolak: {cert_msg}"

        from monika.core.config.trading_mode import resolve_trading_mode

        is_currently_live = not resolve_trading_mode(self.settings).is_paper
        grad_passed = False
        if is_currently_live:
            async with get_session() as session:
                grad_passed = bool(
                    (await ConfigManagementService.check_paper_graduation(session, self.settings)).passed
                )

        written = StrategyProfileService.apply_profile(
            spec.profile_id,
            preserve_paper_trading=True,
            preserve_live_if_graduated=True,
            account_fr53_graduated=grad_passed,
            certification_verified=cert_ok,
            publish_reload=True,
        )
        live_certified = bool(is_currently_live and grad_passed)
        decay_mon, ev_store = StrategyDecayMonitor.get_instance(), get_default_evidence_store()
        default_sym = spec.asset_universe[0] if spec.asset_universe else "XAUUSD"
        for sid in spec.custom_strategy_ids:
            decay_mon.seed_certified_strategy(sid, live_certified=live_certified)
            if ev_store is not None and hasattr(ev_store, "record_evidence"):
                ev_store.record_evidence(
                    strategy_id=sid,
                    symbol=default_sym,
                    timeframe="H1",
                    data_window_end=datetime.now(timezone.utc),
                    gross_return=float(params.get("gross_return", 0.15)),
                    total_trades=int(params.get("total_trades", 150)),
                )
        return f"[OK] Profil strategi '{spec.profile_id}' aktif ({'LIVE (FR-5.3 Graduated)' if live_certified else 'PAPER'}, reloaded={self._apply_reloaded_settings(load_settings(str(written)), ConfigManagementService)})."

    async def _execute_rollback_strategy_profile(self) -> str:
        """Roll back to previous_strategy_profile and reload runtime components."""
        if not getattr(self, "is_admin", False):
            return "[GAGAL] Akses Ditolak: Rollback profil strategi hanya diizinkan untuk Admin."
        from monika.application.services.config_management_service import ConfigManagementService
        from monika.core.config.settings import load_settings
        from monika.core.config.strategy_profiles import StrategyProfileService

        prev_pid, written = StrategyProfileService.rollback_previous_profile(publish_reload=True)
        return f"[OK] Profil strategi di-rollback ke '{prev_pid}' (reloaded={self._apply_reloaded_settings(load_settings(str(written)), ConfigManagementService)})."

    def _apply_reloaded_settings(self, updated_settings: dict[str, Any], cfg_svc: Any) -> bool:
        if isinstance(getattr(self, "settings", None), dict):
            self.settings.clear()
            self.settings.update(updated_settings)
        return bool(cfg_svc.reload_runtime_components(updated_settings))

    async def _execute_db_mutation(self, params: dict) -> str:
        """Eksekusi mutasi database terverifikasi (insert, update, delete) oleh Admin."""
        if not getattr(self, "is_admin", False):
            return "[GAGAL] Eksekusi ditolak: Hanya Admin yang dapat memodifikasi database."

        from monika.application.analysis.tools.handlers.db_tools import get_table_model_map
        from monika.application.analysis.tools.tool_guardrails import DATABASE_IMMUTABLE_TABLES

        table_name = str(params.get("table_name", "")).strip().lower()
        operation = str(params.get("operation", "")).strip().lower()
        target_id = params.get("target_id")
        data = params.get("data") or {}

        if table_name in DATABASE_IMMUTABLE_TABLES:
            return f"[GAGAL] Eksekusi dibatalkan: Tabel '{table_name}' bersifat audit-trail imutabel dan tidak boleh diubah/dihapus."

        table_map = get_table_model_map()
        if table_name not in table_map:
            return f"[GAGAL] Tabel '{table_name}' tidak ditemukan dalam skema database."

        model_cls = table_map[table_name]
        payload = data if isinstance(data, dict) else {}

        async with get_session() as session:
            outcome = await _get_chat_store().execute_admin_table_mutation(
                tx=session,
                table_name=table_name,
                operation=operation,
                target_id=target_id,
                data=payload,
                admin_user_id=str(self.user_id),
                model_cls=model_cls,
            )
            return outcome.message


ActionExecutionMixin = ActionExecutionComponent
