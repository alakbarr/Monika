# ==============================================================================
# File: application/agent/chat/_action_execution_helpers.py
# ==============================================================================

"""Handler implementations and helpers decomposed from ActionExecutionComponent."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any, Awaitable, Callable, Dict, Optional


def _parse_int_field(raw_val: Any, *, missing_msg: str, invalid_prefix: str) -> tuple[Optional[int], Optional[str]]:
    if raw_val is None or raw_val == "":
        return None, missing_msg
    try:
        return int(raw_val), None
    except ValueError:
        return None, f"{invalid_prefix}: {raw_val}"


async def _journal_trade_event(
    ae_mod: Any,
    agent: Any,
    payload: Dict[str, Any],
    *,
    err_label: str,
    append_links: bool,
) -> str:
    try:
        j_res = await ae_mod._get_chat_runtime().record_trade_to_workspace(agent.settings, payload)
        if not append_links:
            return ""
        suffix = ""
        if j_res.obsidian_path:
            suffix += f"\n Obsidian: `{j_res.obsidian_path}`"
        if j_res.excel_path:
            suffix += f"\n[LAPORAN] Spreadsheet: `{j_res.excel_path}`"
        return suffix
    except Exception as je:
        ae_mod.logger.debug(f"[WorkspaceJournal] {err_label}: {je}")
        return ""


async def _validate_market_slippage(
    executor: Any, symbol: str, proposed_entry: Any, curr_price: float, params: Dict[str, Any]
) -> Optional[str]:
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
    return None


def _validate_pending_limit_or_stop(
    order_type: str, direction: str, proposed_entry: Any, curr_price: float
) -> Optional[str]:
    if proposed_entry is None:
        return f"[GAGAL] Pending order ({order_type}) wajib menyertakan entry_price."
    entry_val = float(proposed_entry)
    if order_type in ("limit", "buy_limit", "sell_limit"):
        if direction == "buy" and entry_val >= curr_price:
            return f"[GAGAL] Buy Limit entry ({entry_val:.5f}) harus berada di bawah harga pasar saat ini ({curr_price:.5f})."
        if direction == "sell" and entry_val <= curr_price:
            return f"[GAGAL] Sell Limit entry ({entry_val:.5f}) harus berada di atas harga pasar saat ini ({curr_price:.5f})."
        return None
    is_buy_stop = order_type == "buy_stop" or (order_type == "stop" and direction == "buy")
    is_sell_stop = order_type == "sell_stop" or (order_type == "stop" and direction == "sell")
    if is_buy_stop and entry_val <= curr_price:
        return f"[GAGAL] Buy Stop entry ({entry_val:.5f}) harus berada di atas harga pasar saat ini ({curr_price:.5f})."
    if is_sell_stop and entry_val >= curr_price:
        return (
            f"[GAGAL] Sell Stop entry ({entry_val:.5f}) harus berada di bawah harga pasar saat ini ({curr_price:.5f})."
        )
    return None


async def execute_place_order(ae_mod: Any, agent: Any, svc: Any, params: Dict[str, Any]) -> str:
    symbol = str(params.get("symbol") or "")
    direction = str(params.get("direction") or "")
    if not symbol or not direction:
        return "[GAGAL] Order ditolak: parameter 'symbol' dan 'direction' wajib diisi."

    async with ae_mod.get_session() as session:
        from monika.application.analysis.tools.tool_executor import ToolExecutor

        executor = ToolExecutor(session, settings=agent.settings)
        agent._instrument_executor(executor)
        val_errs = await executor._validate_manual_order_structural(
            symbol=symbol,
            direction=direction,
            entry_price=params.get("entry_price"),
            stop_loss=params.get("stop_loss"),
            take_profit=params.get("take_profit"),
        )
        if val_errs:
            return "[GAGAL] Order ditolak oleh validasi struktural (ADR-band/R:R/SL-TP alignment):\n" + "\n".join(
                f"• {err}" for err in val_errs
            )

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
            slip_err = await _validate_market_slippage(executor, symbol, proposed_entry, curr_price, params)
            if slip_err is not None:
                return slip_err
        elif order_type in ("limit", "buy_limit", "sell_limit", "stop", "buy_stop", "sell_stop"):
            pend_err = _validate_pending_limit_or_stop(order_type, direction, proposed_entry, curr_price)
            if pend_err is not None:
                return pend_err

        sl_val = params.get("stop_loss")
        tp_val = params.get("take_profit")
        analysis = await ae_mod._get_chat_store().create_manual_order_analysis(
            tx=session,
            symbol=symbol,
            direction=direction,
            generated_at=datetime.now(timezone.utc),
            confidence=float(params.get("confidence", 0.7)),
            entry_zone_json=json.dumps(
                {"type": params.get("order_type", "market"), "price": params.get("entry_price")}
            ),
            stop_loss=float(sl_val) if sl_val is not None else None,
            take_profit=float(tp_val) if tp_val is not None else None,
            rationale=str(params.get("rationale", "Proposed via Telegram chat (Structural Validation Passed)")),
            reevaluation_trigger_json=json.dumps({"type": "time", "detail": "Re-evaluate in 6h"}),
        )
        result = await svc.execute_analysis(session, analysis, account_equity=None)

    if result.executed:
        msg = (
            f"[OK] Order placed!\n"
            f"Symbol: {result.symbol}\n"
            f"Direction: {result.decision.upper()}\n"
            f"Lots: {result.executed_lots}\n"
            f"Price: {result.executed_price}\n"
            f"Ticket: {result.mt5_ticket}"
        )
        msg += await _journal_trade_event(
            ae_mod,
            agent,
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
            err_label="auto-journal failed",
            append_links=True,
        )
        return msg
    reasons = "; ".join(result.risk_rejection_reasons) or result.mt5_error or "Unknown"
    return f"[GAGAL] Order blocked: {reasons}"


async def execute_close_position(ae_mod: Any, agent: Any, svc: Any, params: Dict[str, Any]) -> str:
    ticket, parse_err = _parse_int_field(
        params.get("ticket"),
        missing_msg="[ERROR] Ticket number missing for close_position.",
        invalid_prefix="[ERROR] Invalid ticket format",
    )
    if parse_err is not None or ticket is None:
        return parse_err or "[ERROR] Invalid ticket"
    vol_val = params.get("volume") or params.get("lots")
    vol_f = float(vol_val) if vol_val is not None else None
    result = await svc.close_position_by_ticket(
        ticket, requested_by="telegram_user", reason=params.get("reason", ""), volume=vol_f
    )
    if result.get("success"):
        msg = f"[OK] Position #{ticket} closed. Profit: {result.get('profit', 'N/A')}"
        msg += await _journal_trade_event(
            ae_mod,
            agent,
            {
                "symbol": params.get("symbol", "POSITION"),
                "action": "CLOSE",
                "ticket": ticket,
                "exit_price": result.get("price"),
                "profit": result.get("profit"),
                "status": "CLOSED",
                "thesis": params.get("reason", "Manual close via Telegram"),
            },
            err_label="auto-journal failed",
            append_links=True,
        )
        return msg
    return f"[ERROR] Close failed: {result.get('error')}"


async def execute_close_all_positions(_ae_mod: Any, _agent: Any, svc: Any, params: Dict[str, Any]) -> str:
    reason = params.get("reason", "Close all positions requested via Chat")
    filter_type = params.get("filter_type") or params.get("filter") or "all"
    if filter_type == "profit":
        filter_type = "profit_only"
    elif filter_type == "loss":
        filter_type = "loss_only"
    try:
        if hasattr(svc, "close_positions_batch"):
            res = await svc.close_positions_batch(filter_type=filter_type, requested_by="chat_user", reason=reason)
            return f"[OK] Closed {res.get('closed_count', 0)} positions (filter={filter_type}, failed={res.get('failed_count', 0)}). Summary: {res.get('closed_tickets')}"
        res = await svc.kill_switch(reason=reason)
        return f"[STOP] [OK] Closed all positions via kill switch. Summary: {res}"
    except Exception as e:
        return f"[ERROR] Failed to execute close positions: {e}"


async def execute_cancel_order(_ae_mod: Any, _agent: Any, svc: Any, params: Dict[str, Any]) -> str:
    raw_ticket = params.get("ticket") or params.get("order_id") or params.get("id")
    ticket, parse_err = _parse_int_field(
        raw_ticket,
        missing_msg="[ERROR] Order ticket number missing for cancel_order.",
        invalid_prefix="[ERROR] Invalid ticket format",
    )
    if parse_err is not None or ticket is None:
        return parse_err or "[ERROR] Invalid ticket"
    if getattr(svc, "mt5", None):
        try:
            success = await svc.mt5.cancel_order(ticket)
            if success:
                return f"[OK] [OK] Pending order #{ticket} successfully cancelled."
            return f"[GAGAL] [ERROR] Failed to cancel pending order #{ticket} on MT5 terminal."
        except Exception as e:
            return f"[ERROR] Error cancelling order #{ticket}: {e}"
    return "[ERROR] MT5 execution client unavailable."


def _parse_optional_trade_id(ae_mod: Any, trade_id: Any) -> Optional[int]:
    if not trade_id:
        return None
    try:
        return int(trade_id)
    except ValueError:
        ae_mod.logger.debug("Invalid paper trade_id=%r; ignoring numeric filter", trade_id)
        return None


async def execute_close_paper_trade(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    import monika.core.primitives.clock as clock
    from monika.application.analytics.paper_tracker import PaperTracker

    trade_id = params.get("trade_id") or params.get("ticket") or params.get("id")
    symbol = params.get("symbol")
    parsed_trade_id = _parse_optional_trade_id(ae_mod, trade_id)
    async with ae_mod.get_session() as session:
        store = ae_mod._get_chat_store()
        closed = await store.close_open_paper_trade(
            tx=session,
            trade_id=parsed_trade_id,
            symbol=None if trade_id else (str(symbol) if symbol else None),
            closed_at=clock.now(),
        )
        if closed is None:
            return f"[ERROR] Open paper trade not found for id={trade_id} / symbol={symbol}."

        tracker = PaperTracker(agent.settings)
        await tracker._close_linked_position(session, closed.record)
        await store.commit_tx(tx=session)
        msg = f"[OK] Paper trade #{closed.trade_id} ({closed.symbol}) closed manually @ {closed.exit_price:.5f}. Realized PnL: {closed.pnl_pct:+.2f}%"
        await _journal_trade_event(
            ae_mod,
            agent,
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
            err_label="paper auto-journal failed",
            append_links=False,
        )
        return msg


async def execute_modify_paper_sl_tp(ae_mod: Any, _agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    trade_id = params.get("trade_id") or params.get("id")
    symbol = params.get("symbol")
    sl, tp = params.get("sl"), params.get("tp")
    parsed_trade_id = _parse_optional_trade_id(ae_mod, trade_id)
    async with ae_mod.get_session() as session:
        modified = await ae_mod._get_chat_store().modify_open_paper_trade_sl_tp(
            tx=session,
            trade_id=parsed_trade_id,
            symbol=None if trade_id else (str(symbol) if symbol else None),
            stop_loss=float(sl) if sl is not None else None,
            take_profit=float(tp) if tp is not None else None,
        )
        if modified is None:
            return "[ERROR] Open paper trade not found."
        return f"[OK] Paper trade #{modified.trade_id} ({modified.symbol}) modified: SL={modified.stop_loss}, TP={modified.take_profit}"


async def execute_cancel_trigger(ae_mod: Any, _agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    trigger_id = params.get("trigger_id") or params.get("id")
    trig_id_int, parse_err = _parse_int_field(
        trigger_id if trigger_id else None,
        missing_msg="[ERROR] Trigger ID required.",
        invalid_prefix="[ERROR] Invalid trigger ID format",
    )
    if parse_err is not None or trig_id_int is None:
        return parse_err or "[ERROR] Invalid trigger ID"
    async with ae_mod.get_session() as session:
        cancelled_id = await ae_mod._get_chat_store().cancel_trade_trigger(tx=session, trigger_id=trig_id_int)
        if cancelled_id is None:
            return f"[ERROR] Trigger #{trigger_id} not found."
        return f"[OK] Trigger #{cancelled_id} cancelled."


async def execute_pause_trading(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    from monika.core.container import resolve_shared_risk_gate

    dur_raw = params.get("duration") or params.get("duration_hours") or params.get("duration_str")
    duration_hours: Optional[float] = None
    if dur_raw:
        s = str(dur_raw).lower().strip()
        m = re.match(r"^(\d+(?:\.\d+)?)\s*(m|min|mins|menit|minutes?|h|hr|hrs|jam|hours?|d|hari|days?)$", s)
        if m:
            val, unit = float(m.group(1)), m.group(2)
            duration_hours = (
                (val / 60.0)
                if unit.startswith("m")
                else (val * 24.0 if (unit.startswith("d") or unit == "hari") else val)
            )
        else:
            try:
                duration_hours = float(s)
            except ValueError as exc:
                ae_mod.logger.debug("Ignoring invalid pause duration hours %r: %s", s, exc)
    elif "besok" in str(params.get("reason", "")).lower():
        duration_hours = 12.0

    reason = params.get("reason", "Paused via Telegram chat")
    async with ae_mod.get_session() as session:
        gate = resolve_shared_risk_gate(agent.settings)
        await gate.pause_trading(session, reason, duration_hours=duration_hours)
    if duration_hours:
        return f"[PAUSED] Trading paused for {duration_hours:g} hours. Auto-unpause scheduled."
    return "[PAUSED] Trading paused."


async def execute_resume_trading(ae_mod: Any, agent: Any, _svc: Any, _params: Dict[str, Any]) -> str:
    from monika.core.container import resolve_shared_risk_gate

    async with ae_mod.get_session() as session:
        gate = resolve_shared_risk_gate(agent.settings)
        await gate.resume_trading(session, allow_clear_emergency=False, clear_disk_flag=False)
    return "[RESUMED] Trading resumed."


async def execute_modify_sl_tp(_ae_mod: Any, _agent: Any, svc: Any, params: Dict[str, Any]) -> str:
    ticket, parse_err = _parse_int_field(
        params.get("ticket"),
        missing_msg="[ERROR] Ticket number missing for modify_sl_tp.",
        invalid_prefix="[ERROR] Invalid ticket format",
    )
    if parse_err is not None or ticket is None:
        return parse_err or "[ERROR] Invalid ticket"
    sl, tp = params.get("sl"), params.get("tp")
    result = await svc.modify_position_sl_tp(ticket, sl=sl, tp=tp, requested_by="telegram_chat")
    if result.get("success"):
        return f"[OK] Position #{ticket} modified: SL={sl}, TP={tp}"
    return f"[ERROR] Modify failed: {result.get('error')}"


async def execute_save_market_intelligence(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    from monika.application.analysis.tools.tool_executor import ToolExecutor

    async with ae_mod.get_session() as session:
        executor = ToolExecutor(session, settings=agent.settings)
        agent._instrument_executor(executor)
        res = await executor._tool_save_market_intelligence(params)
        if res.get("status") == "success":
            return f"[OK] Market Intelligence berhasil disimpan!\nID: #{res.get('intel_id')}\nJudul: {res.get('title')}\nDirective: {res.get('directive')}"
        return f"[GAGAL] Gagal menyimpan Market Intelligence: {res.get('error')}"


async def execute_secure_positions(_ae_mod: Any, _agent: Any, svc: Any, params: Dict[str, Any]) -> str:
    only_profit, symbol = params.get("only_profit", True), params.get("symbol")
    if hasattr(svc, "apply_immediate_breakeven"):
        res = await svc.apply_immediate_breakeven(only_profit=only_profit, symbol=symbol, requested_by="telegram_chat")
        return f"[KEAMANAN] [OK] {res.get('message', 'Positions secured to Breakeven.')}\nUpdated: {res.get('updated_count', 0)}, Skipped: {res.get('skipped_count', 0)}"
    return "[ERROR] Execution service does not support bulk breakeven."


async def execute_cancel_stale_pending_orders(_ae_mod: Any, _agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    from monika.application.analysis.tools.handlers.trade_intel import handle_cancel_stale_pending_orders

    res = await handle_cancel_stale_pending_orders({"max_age_hours": float(params.get("max_age_hours", 24))})
    if res.get("status") == "success":
        return f"[OK] Stale orders cancelled: {res.get('canceled_count', 0)} cancelled, {res.get('failed_count', 0)} failed."
    return f"[ERROR] Failed to cancel stale orders: {res.get('error')}"


async def execute_set_trailing_stop(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    from monika.application.analysis.tools.handlers.position_mgmt import handle_set_trailing_stop

    async with ae_mod.get_session() as session:
        res = await handle_set_trailing_stop(params, session=session, settings=agent.settings)
        if res.get("success"):
            return f"[OK] Trailing stop configured: updated {res.get('updated_count', 0)} positions ({res.get('updated_tickets', [])})."
        return f"[ERROR] Failed to set trailing stop: {res.get('error') or res.get('message')}"


async def execute_update_config(ae_mod: Any, agent: Any, svc: Any, params: Dict[str, Any]) -> str:
    if not getattr(agent, "is_admin", False):
        return "[GAGAL] Akses Ditolak: Perubahan konfigurasi hanya diizinkan untuk Admin."
    key = params.get("key") or params.get("parameter")
    value = params.get("value")
    if not key or value is None:
        return "[ERROR] Parameter 'key' and 'value' required for update_config."
    async with ae_mod.get_session() as session:
        await ae_mod._get_chat_store().upsert_system_config_value(tx=session, key=str(key), value=str(value))
        try:
            from monika.core.container import resolve_shared_risk_gate

            gate = getattr(svc, "risk_gate", None) or resolve_shared_risk_gate(agent.settings)
            if hasattr(gate, "update_parameters"):
                gate.update_parameters({str(key): value})
        except Exception as exc:
            ae_mod.logger.debug("RiskGate hot parameter update notification skipped for %s: %s", key, exc)
        return f"[OK] Configuration '{key}' updated to '{value}'."


async def execute_update_user_preference(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    user_id = str(agent.user_id)
    cat = str(params.get("category") or "general")
    key = str(params.get("key") or "preference")
    val = params.get("value")
    val_json = json.dumps(val) if not isinstance(val, str) else val
    async with ae_mod.get_session() as session:
        await ae_mod._get_chat_store().upsert_user_preference(
            tx=session, user_id=user_id, category=cat, key=key, value_json=val_json
        )
        return f"[OK] User preference updated: [{cat}] {key} = {val_json}"


async def execute_terminal_command(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    return await _execute_admin_executor_tool(
        ae_mod,
        agent,
        "[GAGAL] Akses Ditolak: Perintah terminal hanya diizinkan untuk Admin.",
        "terminal",
        params,
        "TERMINAL OUTPUT",
    )


async def execute_desktop_gui_action(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    return await _execute_admin_executor_tool(
        ae_mod,
        agent,
        "[GAGAL] Akses Ditolak: Aksi desktop GUI hanya diizinkan untuk Admin.",
        "computer_use",
        params,
        "GUI ACTION RESULT",
    )


async def _execute_admin_executor_tool(
    ae_mod: Any, agent: Any, denied_msg: str, tool_name: str, params: Dict[str, Any], header: str
) -> str:
    if not getattr(agent, "is_admin", False):
        return denied_msg
    from monika.application.analysis.tools.tool_executor import ToolExecutor

    async with ae_mod.get_session() as session:
        executor = ToolExecutor(session, settings=agent.settings)
        res = await executor.execute(tool_name, params)
        return f"[{header}]\n{res}"


async def _execute_validated_admin_tool(
    ae_mod: Any,
    agent: Any,
    *,
    denied_msg: str,
    invalid_name_msg: str,
    invalid_args_msg: str,
    header: str,
    is_valid_name: Callable[[str], bool],
    params: Dict[str, Any],
) -> str:
    if not getattr(agent, "is_admin", False):
        return denied_msg
    tool_name = str(params.get("tool_name") or "")
    tool_args = params.get("args") or {}
    if not is_valid_name(tool_name):
        return invalid_name_msg
    if not isinstance(tool_args, dict):
        return invalid_args_msg
    from monika.application.analysis.tools.tool_executor import ToolExecutor

    async with ae_mod.get_session() as session:
        executor = ToolExecutor(session, settings=agent.settings)
        res = await executor.execute(tool_name, tool_args)
        return f"[{header}]\n{res}"


async def execute_mcp_write(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    return await _execute_validated_admin_tool(
        ae_mod,
        agent,
        denied_msg="[GAGAL] Akses Ditolak: MCP write hanya diizinkan untuk Admin.",
        invalid_name_msg="[ERROR] MCP write proposal is missing a valid MCP tool name.",
        invalid_args_msg="[ERROR] MCP write proposal args must be an object.",
        header="MCP WRITE OUTPUT",
        is_valid_name=lambda n: n.startswith("mcp_"),
        params=params,
    )


async def execute_file_write(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    from monika.core.security.tool_classification import FILE_WRITE_TOOLS

    return await _execute_validated_admin_tool(
        ae_mod,
        agent,
        denied_msg="[GAGAL] Akses Ditolak: File write hanya diizinkan untuk Admin.",
        invalid_name_msg="[ERROR] File write proposal is missing a valid file tool name.",
        invalid_args_msg="[ERROR] File write proposal args must be an object.",
        header="FILE WRITE OUTPUT",
        is_valid_name=lambda n: n in FILE_WRITE_TOOLS,
        params=params,
    )


def _check_hitl_tool_guards(agent: Any, tool_name: str, tool_args: Dict[str, Any]) -> Optional[str]:
    from monika.core.security.terminal_guard import (
        SecurityViolationError,
        assert_safe_write_path,
        is_hardline_blocked_command,
    )

    if tool_name == "terminal_interactive_send":
        raw_input = str(tool_args.get("input_text") or "")
        blocked, reason = is_hardline_blocked_command(raw_input)
        if blocked:
            return f"[GAGAL] Diblokir oleh TerminalGuard: {reason}"
        sid = str(tool_args.get("session_id") or "default")
        buffers: Dict[str, str] = getattr(agent, "_pty_stdin_buffers", {})
        if not isinstance(buffers, dict):
            buffers = {}
        accumulated = (buffers.get(sid, "") + raw_input)[-4096:]
        blocked_acc, reason_acc = is_hardline_blocked_command(accumulated)
        if blocked_acc:
            buffers[sid] = ""
            agent._pty_stdin_buffers = buffers
            return f"[GAGAL] Diblokir oleh TerminalGuard (akumulasi stdin): {reason_acc}"
        buffers[sid] = "" if (tool_args.get("submit", True) or "\n" in raw_input or "\r" in raw_input) else accumulated
        agent._pty_stdin_buffers = buffers
        return None
    if tool_name == "terminal_interactive_close":
        sid = str(tool_args.get("session_id") or "")
        if sid:
            buffers_close: Dict[str, str] = getattr(agent, "_pty_stdin_buffers", {})
            if isinstance(buffers_close, dict):
                buffers_close.pop(sid, None)
        return None
    if tool_name in ("save_script", "create_skill"):
        raw_name = str(tool_args.get("filename") or tool_args.get("name") or tool_args.get("path") or "").strip()
        if raw_name:
            try:
                assert_safe_write_path(raw_name)
            except SecurityViolationError as sec_err:
                return f"[GAGAL] Path tidak diizinkan oleh SafetyFortress: {sec_err}"
    return None


async def execute_hitl_tool_execution(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    if not getattr(agent, "is_admin", False):
        return "[GAGAL] Akses Ditolak: Eksekusi tool terproteksi hanya diizinkan untuk Admin."
    from monika.application.analysis.tools.tool_executor import ToolExecutor
    from monika.core.security.tool_classification import HITL_TOOL_EXECUTION_ALLOWLIST

    tool_name = str(params.get("tool_name") or "").strip().lower()
    tool_args = params.get("args") or {}
    if tool_name not in HITL_TOOL_EXECUTION_ALLOWLIST:
        return f"[ERROR] Tool '{tool_name}' tidak termasuk dalam allowlist HITL execution."
    if not isinstance(tool_args, dict):
        return "[ERROR] HITL tool execution args must be an object."

    guard_err = _check_hitl_tool_guards(agent, tool_name, tool_args)
    if guard_err is not None:
        return guard_err

    async with ae_mod.get_session() as session:
        executor = ToolExecutor(session, settings=agent.settings)
        executor.is_admin = True
        settings_p = getattr(agent, "settings_path", None)
        if settings_p is not None:
            executor.settings_path = settings_p
        reload_fn = getattr(agent, "reload_llm_settings", None)
        if callable(reload_fn):
            executor.reload_llm_settings = reload_fn
        res = await executor.execute(tool_name, tool_args)
        return f"[HITL TOOL OUTPUT]\n{res}"


async def execute_exit_plan_mode(ae_mod: Any, agent: Any, _svc: Any, params: Dict[str, Any]) -> str:
    if not getattr(agent, "is_admin", False):
        return "[GAGAL] Akses Ditolak: exit_plan_mode hanya diizinkan untuk Admin."
    raw_args = params.get("args")
    tool_args: Dict[str, Any] = dict(raw_args) if isinstance(raw_args, dict) else {}
    async with ae_mod.get_session() as session:
        guard_obj = getattr(getattr(agent, "guardrail_controller", None), "plan_mode", None)
        exec_ctx: Dict[str, Any] = {"operator_approved": True}
        if guard_obj is not None:
            exec_ctx["plan_mode_guard"] = guard_obj
        from monika.application.analysis.tools.unified_registry import unified_tool_registry

        res = await unified_tool_registry.dispatch(
            "exit_plan_mode", {"approved": True, **tool_args}, context=exec_ctx, session=session
        )
        return f"[PLAN MODE EXITED]\n{res}"


async def execute_partial_close_and_breakeven(ae_mod: Any, _agent: Any, svc: Any, params: Dict[str, Any]) -> str:
    ticket, parse_err = _parse_int_field(
        params.get("ticket"),
        missing_msg="[ERROR] Ticket number missing for partial_close_and_breakeven.",
        invalid_prefix="[ERROR] Invalid ticket format",
    )
    if parse_err is not None or ticket is None:
        return parse_err or "[ERROR] Invalid ticket"
    vol_val = params.get("volume") or params.get("lots")
    if vol_val is None:
        return "[ERROR] Volume to close is required for partial_close_and_breakeven."
    vol_f = float(vol_val)

    close_res = await svc.close_position_by_ticket(
        ticket, requested_by="telegram_user", reason=params.get("reason", "Partial profit take"), volume=vol_f
    )
    if not close_res.get("success"):
        return f"[ERROR] Partial close failed: {close_res.get('error')}"

    async with ae_mod.get_session() as session:
        entry_price = await ae_mod._get_chat_store().get_position_entry_price_by_ticket(
            tx=session, broker_ticket=ticket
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
        return f"[OK] Partial close of {vol_f} lots on #{ticket} succeeded, but moving SL to Breakeven returned: {mod_res.get('error')}"
    return f"[OK] Partial close of {vol_f} lots on #{ticket} succeeded (Profit: {close_res.get('profit', 'N/A')}), but open position not found to set BE."


ActionHandler = Callable[[Any, Any, Any, Dict[str, Any]], Awaitable[str]]

ACTION_DISPATCH_TABLE: dict[str, ActionHandler] = {
    "place_order": execute_place_order,
    "close_position": execute_close_position,
    "close_all_positions": execute_close_all_positions,
    "cancel_order": execute_cancel_order,
    "close_paper_trade": execute_close_paper_trade,
    "modify_paper_sl_tp": execute_modify_paper_sl_tp,
    "cancel_trigger": execute_cancel_trigger,
    "pause_trading": execute_pause_trading,
    "resume_trading": execute_resume_trading,
    "modify_sl_tp": execute_modify_sl_tp,
    "save_market_intelligence": execute_save_market_intelligence,
    "secure_positions": execute_secure_positions,
    "bulk_breakeven": execute_secure_positions,
    "cancel_stale_pending_orders": execute_cancel_stale_pending_orders,
    "set_trailing_stop": execute_set_trailing_stop,
    "update_config": execute_update_config,
    "update_user_preference": execute_update_user_preference,
    "execute_terminal_command": execute_terminal_command,
    "desktop_gui_action": execute_desktop_gui_action,
    "mcp_write": execute_mcp_write,
    "file_write": execute_file_write,
    "hitl_tool_execution": execute_hitl_tool_execution,
    "exit_plan_mode": execute_exit_plan_mode,
    "partial_close_and_breakeven": execute_partial_close_and_breakeven,
}
