# ==============================================================================
# File: execution/service/_position_breakeven_reconciler.py
# ==============================================================================

"""Immediate breakeven protection and crash-recovery in-flight order reconciliation helpers."""

import asyncio
from datetime import datetime, timezone
import json
from typing import Any, Optional

from monika.domain.entities.payload_contracts import (
    BreakevenActionResult,
    BreakevenSkippedItem,
    BreakevenUpdatedItem,
)


async def apply_immediate_breakeven(
    synchronizer: Any,
    only_profit: bool = True,
    symbol: Optional[str] = None,
    requested_by: str = "user_chat",
    ticket: Optional[int] = None,
) -> BreakevenActionResult:
    """Moves Stop Loss to entry price (Breakeven) on open positions."""
    from monika.application.execution.service import position_synchronizer as _ps

    sync_store = _ps.resolve_port("execution_sync_store", _ps.ExecutionSyncStorePort)
    order_store = _ps.resolve_port("execution_order_store", _ps.ExecutionOrderStorePort)
    async with _ps.get_session() as session:
        positions = await sync_store.list_open_positions(
            symbol=symbol,
            broker_ticket_or_id=ticket,
            tx=session,
        )

        if not positions:
            return {"success": True, "updated_count": 0, "message": "No open positions found to secure."}

        updated: list[BreakevenUpdatedItem] = []
        skipped: list[BreakevenSkippedItem] = []

        for pos in positions:
            entry = float(pos.entry_price or 0.0)
            current_sl = float(pos.sl or 0.0) if pos.sl is not None else None
            direction = (pos.direction or "").lower()

            quote = None
            if hasattr(synchronizer.mt5, "get_current_price"):
                try:
                    quote = await synchronizer.mt5.get_current_price(pos.symbol)
                except Exception:
                    quote = None
            current_price = (
                float(quote.get("bid" if direction == "buy" else "ask", entry))
                if quote and isinstance(quote, dict)
                else entry
            )

            is_in_profit = False
            if direction == "buy":
                is_in_profit = current_price > entry
            elif direction == "sell":
                is_in_profit = current_price < entry

            if only_profit and not is_in_profit:
                skipped.append({"ticket": pos.mt5_ticket or pos.id, "symbol": pos.symbol, "reason": "Not in profit"})
                continue

            if current_sl is not None:
                if direction == "buy" and current_sl >= entry:
                    skipped.append(
                        {
                            "ticket": pos.mt5_ticket or pos.id,
                            "symbol": pos.symbol,
                            "reason": "SL already at/above BE",
                        }
                    )
                    continue
                elif direction == "sell" and current_sl <= entry:
                    skipped.append(
                        {
                            "ticket": pos.mt5_ticket or pos.id,
                            "symbol": pos.symbol,
                            "reason": "SL already at/below BE",
                        }
                    )
                    continue

            ticket_id = pos.mt5_ticket or pos.id
            spec = _ps.get_instrument_spec(pos.symbol)
            raw_tick = float(getattr(spec, "tick_size", 0.0) or 0.0) if spec is not None else 0.0
            eff_digits = int(spec.digits) if spec is not None and spec.digits >= 0 else 5
            eff_be_price = (
                _ps.quantize_price(
                    entry,
                    tick_size=raw_tick if raw_tick > 0 else 0.0,
                    digits=eff_digits,
                )
                if entry > 0
                else entry
            )
            from monika.application.execution.service._ticket_lock_bridge import acquire_ticket_lock

            be_lock_cm = (
                acquire_ticket_lock(synchronizer, int(ticket_id), is_paper=bool(getattr(pos, "is_paper", False)))
                if ticket_id is not None
                else asyncio.Lock()
            )
            async with be_lock_cm:
                if hasattr(synchronizer, "_closing_tickets") and ticket_id in synchronizer._closing_tickets:
                    skipped.append({"ticket": ticket_id, "symbol": pos.symbol, "reason": "Position close in progress"})
                    continue

                # RC-35: Re-read fresh Position SL inside ticket_lock and enforce Monotonic SL
                # so breakeven never widens a trailing profit lock backward to entry!
                fresh_pos = pos
                if pos.mt5_ticket is not None and hasattr(sync_store, "get_position_by_ticket"):
                    reloaded = await sync_store.get_position_by_ticket(pos.mt5_ticket, tx=session)
                    if reloaded is not None:
                        fresh_pos = reloaded
                if getattr(fresh_pos, "status", "open") != "open":
                    skipped.append({"ticket": ticket_id, "symbol": pos.symbol, "reason": "Position already closed"})
                    continue
                raw_sl = getattr(fresh_pos, "sl", None)
                fresh_sl = float(raw_sl) if raw_sl is not None else None
                if fresh_sl is not None:
                    if direction == "buy" and fresh_sl >= eff_be_price:
                        skipped.append(
                            {
                                "ticket": ticket_id,
                                "symbol": pos.symbol,
                                "reason": "SL already at/above BE",
                            }
                        )
                        continue
                    if direction == "sell" and fresh_sl <= eff_be_price:
                        skipped.append(
                            {
                                "ticket": ticket_id,
                                "symbol": pos.symbol,
                                "reason": "SL already at/below BE",
                            }
                        )
                        continue
                pos = fresh_pos

                if getattr(pos, "is_paper", False):
                    pos.sl = eff_be_price
                    ana_id = getattr(pos, "analysis_id", None)
                    if isinstance(ana_id, int) and not isinstance(ana_id, bool):
                        from monika.application.analytics.paper_tracker import PaperTracker

                        await PaperTracker(synchronizer.settings).update_paper_trade_sl(session, ana_id, eff_be_price)
                    be_entry: BreakevenUpdatedItem = {
                        "ticket": ticket_id,
                        "symbol": pos.symbol,
                        "new_sl": eff_be_price,
                        "mode": "paper",
                    }
                    updated.append(be_entry)
                    sync_store.add_order_log(
                        action="breakeven",
                        symbol=pos.symbol,
                        params_json=json.dumps(
                            {"ticket": ticket_id, "sl": eff_be_price, "tp": pos.tp, "mode": "paper"}
                        ),
                        requested_by=requested_by,
                        approved_by="execution_service",
                        result_json=json.dumps({"success": True, **be_entry}),
                        tx=session,
                    )
                else:
                    throttler = getattr(synchronizer, "rate_throttler", None)
                    if throttler is not None:
                        throttle_verdict = await throttler.acquire()
                        if not throttle_verdict.allowed:
                            err_res: BreakevenSkippedItem = {
                                "ticket": pos.mt5_ticket,
                                "symbol": pos.symbol,
                                "reason": f"Rate throttled: {throttle_verdict.reason}",
                            }
                            skipped.append(err_res)
                            sync_store.add_order_log(
                                action="breakeven",
                                symbol=pos.symbol,
                                params_json=json.dumps(
                                    {"ticket": pos.mt5_ticket, "sl": eff_be_price, "tp": pos.tp, "mode": "live"}
                                ),
                                requested_by=requested_by,
                                approved_by="REJECTED",
                                result_json=json.dumps({"success": False, **err_res}),
                                tx=session,
                            )
                            continue
                    adapter = getattr(synchronizer, "broker_adapter", None)
                    if adapter is not None and hasattr(adapter, "modify_position"):
                        res = await asyncio.wait_for(
                            adapter.modify_position(pos.mt5_ticket, sl=eff_be_price, tp=pos.tp),
                            timeout=10.0,
                        )
                    else:
                        res = await asyncio.wait_for(
                            synchronizer.mt5.modify_position(pos.mt5_ticket, sl=eff_be_price, tp=pos.tp),
                            timeout=10.0,
                        )
                    if isinstance(res, dict) and res.get("success"):
                        pos.sl = eff_be_price
                        updated.append(
                            {"ticket": pos.mt5_ticket, "symbol": pos.symbol, "new_sl": eff_be_price, "mode": "live"}
                        )
                    else:
                        err_txt = (
                            res.get("error", "MT5 modify failed") if isinstance(res, dict) else "MT5 modify failed"
                        )
                        skipped.append(
                            {
                                "ticket": pos.mt5_ticket,
                                "symbol": pos.symbol,
                                "reason": err_txt,
                            }
                        )
                    sync_store.add_order_log(
                        action="breakeven",
                        symbol=pos.symbol,
                        params_json=json.dumps(
                            {"ticket": pos.mt5_ticket, "sl": eff_be_price, "tp": pos.tp, "mode": "live"}
                        ),
                        requested_by=requested_by,
                        approved_by="execution_service"
                        if (isinstance(res, dict) and res.get("success"))
                        else "REJECTED",
                        result_json=json.dumps(res if isinstance(res, dict) else {"success": bool(res)}),
                        tx=session,
                    )

        await order_store.commit_tx(tx=session)

        return {
            "success": True,
            "updated_count": len(updated),
            "skipped_count": len(skipped),
            "updated": updated,
            "skipped": skipped,
            "message": f"Secured {len(updated)} position(s) to Breakeven.",
        }


async def reconcile_inflight_orders(
    synchronizer: Any,
    *,
    cold_boot: bool = False,
    inflight_grace_seconds: float = 30.0,
) -> dict:
    """Reconcile in-flight orders stuck in INTENT_COMMITTED or SUBMITTED state (C-4 / RC-35)."""
    from monika.application.execution.service import position_synchronizer as _ps

    _ps.logger.info("[Recovery] Scanning for in-flight orders (INTENT_COMMITTED, SUBMITTED)...")
    reconciled_count = 0
    interrupted_count = 0
    pending_notifications: list[str] = []
    claimed_broker_tickets: set[int] = set()
    claimed_pending_tickets: set[int] = set()
    now_utc = datetime.now(timezone.utc)

    sync_store = _ps.resolve_port("execution_sync_store", _ps.ExecutionSyncStorePort)
    order_store = _ps.resolve_port("execution_order_store", _ps.ExecutionOrderStorePort)
    async with _ps.get_session() as session:
        inflight_orders = await sync_store.list_inflight_orders(tx=session)

        if not inflight_orders:
            _ps.logger.info("[Recovery] No in-flight orders found. Clean state.")
            return {"reconciled": 0, "interrupted": 0, "total": 0}

        _ps.logger.warning(f"[Recovery] Found {len(inflight_orders)} in-flight order(s) pending reconciliation.")

        broker_positions = []
        broker_orders = []
        broker_fetch_ok = False
        try:
            if hasattr(synchronizer, "broker_adapter") and synchronizer.broker_adapter:
                broker_positions = await synchronizer.broker_adapter.get_positions()
                if hasattr(synchronizer.broker_adapter, "get_orders"):
                    broker_orders = await synchronizer.broker_adapter.get_orders()
                broker_fetch_ok = True
            elif hasattr(synchronizer, "mt5") and synchronizer.mt5:
                broker_positions = await synchronizer.mt5.get_open_positions()
                if hasattr(synchronizer.mt5, "get_orders"):
                    broker_orders = await synchronizer.mt5.get_orders()
                broker_fetch_ok = True
        except Exception as e:
            _ps.logger.error(f"[Recovery] Failed to fetch broker positions/orders for in-flight reconciliation: {e}")

        if not broker_fetch_ok:
            _ps.logger.critical(
                "[Recovery] Aborting in-flight order termination: Broker position query failed! Preserving in-flight state."
            )
            return {
                "reconciled": 0,
                "interrupted": 0,
                "total": len(inflight_orders),
                "error": "broker_query_failed",
            }

        for order in inflight_orders:
            # RC-35: During runtime reconciliation, never terminate orders still inside grace window.
            if not cold_boot and inflight_grace_seconds > 0:
                created_ref = getattr(order, "updated_at", None) or getattr(order, "created_at", None)
                if created_ref is not None:
                    ref_utc = (
                        created_ref if created_ref.tzinfo is not None else created_ref.replace(tzinfo=timezone.utc)
                    )
                    if (now_utc - ref_utc).total_seconds() < float(inflight_grace_seconds):
                        _ps.logger.debug(
                            "[Recovery] Deferring recent in-flight order %s within grace window (%.1fs)",
                            order.client_order_id,
                            inflight_grace_seconds,
                        )
                        continue

            matched_pos = None
            order_dir = (order.direction or "").lower()
            order_vol = float(order.requested_volume or 0.0)

            order_cid = str(getattr(order, "client_order_id", "") or "").strip()
            if order_cid:
                for bp in broker_positions:
                    bp_ticket_raw = bp.get("ticket")
                    if bp_ticket_raw is not None and int(bp_ticket_raw) in claimed_broker_tickets:
                        continue
                    bp_cid = str(bp.get("client_order_id") or "").strip()
                    bp_comment = str(bp.get("comment") or "")
                    if bp_cid == order_cid or order_cid in bp_comment:
                        matched_pos = bp
                        break

            if matched_pos is None:
                for bp in broker_positions:
                    bp_ticket_raw = bp.get("ticket")
                    if bp_ticket_raw is not None and int(bp_ticket_raw) in claimed_broker_tickets:
                        continue
                    bp_sym = bp.get("symbol", "")
                    raw_type = bp.get("type")
                    bp_type = str(
                        bp.get("direction") or ("buy" if raw_type == 0 else "sell" if raw_type == 1 else raw_type or "")
                    ).lower()
                    bp_vol = float(bp.get("volume", 0.0))

                    if bp_sym == order.symbol and bp_type == order_dir and abs(bp_vol - order_vol) < 0.001:
                        matched_pos = bp
                        break

            if matched_pos and matched_pos.get("ticket") is not None:
                claimed_broker_tickets.add(int(matched_pos["ticket"]))

            if matched_pos:
                ticket = matched_pos.get("ticket")
                fill_price = float(
                    matched_pos.get("price_open") or matched_pos.get("open_price") or order.requested_price or 0.0
                )
                _ps.logger.critical(
                    f"[Recovery] In-flight order {order.client_order_id} ({order.symbol}) "
                    f"MATCHED broker position ticket={ticket} price={fill_price}. Settling as FILLED."
                )
                await _ps.OrderLifecycleService.transition_order_state(
                    session=session,
                    order=order,
                    new_status=_ps.OrderStatus.FILLED,
                    reason="Reconciled on restart: Found matching open position at broker",
                    details={"reconciled": True, "ticket": ticket, "price": fill_price},
                    executed_price=fill_price,
                    ticket=ticket,
                    filled_volume=order_vol,
                )
                order_sl = getattr(order, "stop_loss_price", None) or getattr(order, "sl", None)
                order_tp = getattr(order, "take_profit_price", None) or getattr(order, "tp", None)
                raw_params = getattr(order, "params_json", None)
                if (order_sl is None or order_tp is None) and raw_params:
                    try:
                        params = json.loads(raw_params) if isinstance(raw_params, str) else raw_params
                        if isinstance(params, dict):
                            order_sl = order_sl or params.get("sl") or params.get("stop_loss")
                            order_tp = order_tp or params.get("tp") or params.get("take_profit")
                    except Exception as exc:
                        _ps.logger.debug("Ignoring invalid params_json on reconciled order %s: %s", order.id, exc)

                created_pos = await sync_store.ensure_reconciled_position(
                    {
                        "order_id": order.id,
                        "analysis_id": order.analysis_id,
                        "mt5_ticket": ticket,
                        "symbol": order.symbol,
                        "direction": order_dir,
                        "volume": order_vol,
                        "entry_price": fill_price,
                        "sl": order_sl,
                        "tp": order_tp,
                        "opened_at": datetime.now(timezone.utc),
                        "status": "open",
                        "is_paper": bool(getattr(order, "is_paper", False)),
                        "source_strategy_id": getattr(order, "source_strategy_id", None),
                        "decision_source": getattr(order, "decision_source", None),
                    },
                    broker_ticket=ticket,
                    tx=session,
                )
                if created_pos:
                    _ps.logger.info(
                        f"[Recovery] Created and persisted Position record for ticket={ticket}, order={order.client_order_id}"
                    )

                reconciled_count += 1
                pending_notifications.append(
                    f"[PERINGATAN] <b>IN-FLIGHT ORDER RECONCILED</b>\n"
                    f"Order <code>{order.client_order_id}</code> ({order.symbol} {order_dir.upper()} {order_vol} lots)\n"
                    f"terbukti sudah dieksekusi di broker (Ticket: <code>{ticket}</code> @ {fill_price}).\n"
                    f"Status order disinkronkan ke FILLED."
                )
            else:
                matched_pending = None
                for bo in broker_orders:
                    bo_ticket_raw = bo.get("ticket")
                    if bo_ticket_raw is not None and int(bo_ticket_raw) in claimed_pending_tickets:
                        continue
                    bo_sym = bo.get("symbol", "")
                    bo_vol = float(bo.get("volume", 0.0) or bo.get("volume_initial", 0.0))
                    if bo_sym == order.symbol and abs(bo_vol - order_vol) < 0.001:
                        matched_pending = bo
                        break

                if matched_pending:
                    pending_ticket = matched_pending.get("ticket")
                    if pending_ticket is not None:
                        claimed_pending_tickets.add(int(pending_ticket))
                    _ps.logger.info(
                        f"[Recovery] In-flight order {order.client_order_id} ({order.symbol}) "
                        f"FOUND as pending order at broker (ticket={pending_ticket}). Retaining SUBMITTED status."
                    )
                    if pending_ticket and not getattr(order, "mt5_ticket", None):
                        order.mt5_ticket = pending_ticket
                    reconciled_count += 1
                else:
                    _ps.logger.warning(
                        f"[Recovery] In-flight order {order.client_order_id} ({order.symbol}) "
                        f"NOT found at broker. Marking as INTERRUPTED (replay_policy='never')."
                    )
                    await _ps.OrderLifecycleService.transition_order_state(
                        session=session,
                        order=order,
                        new_status=_ps.OrderStatus.INTERRUPTED,
                        reason=(
                            "Process crashed or restarted while order was in-flight. "
                            "Replay policy is 'never'. Order was NOT found at broker. Safely terminated."
                        ),
                        details={"reconciled": False, "replay_policy": order.replay_policy},
                    )
                    interrupted_count += 1
                    pending_notifications.append(
                        f" <b>IN-FLIGHT ORDER INTERRUPTED</b>\n"
                        f"Order <code>{order.client_order_id}</code> ({order.symbol} {order_dir.upper()})\n"
                        f"berada dalam status in-flight saat crash/restart.\n"
                        f"Tidak ditemukan di broker. Diberi status INTERRUPTED (tidak di-re-execute)."
                    )

        await order_store.commit_tx(tx=session)

    # RC-35: Dispatch Telegram alerts AFTER DB commit so network awaits never hold DB transactions.
    for msg in pending_notifications:
        try:
            notifier = _ps.AgentNotifier()
            await notifier.send_critical(msg)
        except Exception as exc:
            _ps.logger.debug("In-flight reconciliation notification failed: %s", exc)

    _ps.logger.info(
        f"[Recovery] In-flight reconciliation finished: "
        f"{reconciled_count} reconciled as filled, {interrupted_count} marked interrupted."
    )
    return {"reconciled": reconciled_count, "interrupted": interrupted_count, "total": len(inflight_orders)}
