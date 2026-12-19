# ==============================================================================
# File: scheduler/_order_reconciler_helpers.py
# ==============================================================================

"""Missing terminal order resolution, position reconciliation, and cycle helpers for OrderReconciler."""

import asyncio
from datetime import timezone
import logging
from typing import Any, Dict, List, Mapping, Optional

from monika.domain.entities.payload_contracts import (
    OrderReconcileStats,
    PositionReconcileStats,
    ReconcilePassStats,
)

logger = logging.getLogger(__name__)


async def reconcile_missing_terminal_order(
    reconciler: Any,
    session: Any,
    store: Any,
    order: Any,
    t_ticket: Optional[int],
    stats: OrderReconcileStats | dict[str, Any],
) -> None:
    """Handle Case 3: DB order not present in terminal pending orders or open positions."""
    from monika.application.scheduler import order_reconciler as _or_mod

    now_dt = _or_mod.clock.now()
    order_created = order.created_at or order.updated_at or now_dt
    if order_created.tzinfo is None:
        order_created = order_created.replace(tzinfo=timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    order_age_sec = (now_dt - order_created).total_seconds()

    if order.status == _or_mod.OrderStatus.SUBMITTED and order_age_sec < reconciler.submitted_grace_seconds:
        _or_mod.logger.debug(
            f"[OrderReconciler] Order {order.id} ({order.symbol}) is SUBMITTED and within grace period "
            f"({order_age_sec:.1f}s < {reconciler.submitted_grace_seconds}s). Preserving."
        )
        return

    deals = []
    deal_fetch_failed = False
    if t_ticket:
        try:
            if reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_deal_history"):
                deals = await asyncio.wait_for(reconciler.broker_adapter.get_deal_history(t_ticket), timeout=10.0)
            elif reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_deals"):
                deals = await asyncio.wait_for(reconciler.broker_adapter.get_deals(t_ticket), timeout=10.0)
            elif reconciler.mt5_client and hasattr(reconciler.mt5_client, "get_deal_history"):
                deals = await asyncio.wait_for(reconciler.mt5_client.get_deal_history(t_ticket), timeout=10.0)
            elif reconciler.mt5_client and hasattr(reconciler.mt5_client, "_run"):
                from monika.core.container import resolve_port

                deals = await asyncio.wait_for(
                    resolve_port("broker_gateway_port", _or_mod.BrokerGatewayPort).fetch_terminal_deal_history(
                        reconciler.mt5_client, t_ticket
                    ),
                    timeout=10.0,
                )
        except Exception as deal_err:
            _or_mod.logger.error(
                "[OrderReconciler] Deal history fetch failed for Order %s (#%s) — preserving status (fail-closed): %s",
                order.id,
                t_ticket,
                deal_err,
            )
            deal_fetch_failed = True

    if deal_fetch_failed:
        return

    if deals:
        old_st = order.status.value
        deal_price = getattr(deals[0], "price", order.requested_price)
        evt = order.transition_to(
            _or_mod.OrderStatus.FILLED,
            reason=f"Order confirmed filled via deal history #{t_ticket}",
            executed_price=deal_price,
            ticket=t_ticket,
            allow_same_state=True,
        )
        session.add(evt)
        stats["orders_filled"] += 1

        deal_pnl = sum(getattr(d, "profit", 0.0) for d in deals)
        exit_deal = deals[-1]
        lookup_tickets = [int(t_ticket)] if t_ticket is not None else []
        existing_pos = await store.find_position_by_order_or_tickets(
            order_id=order.id,
            tickets=lookup_tickets,
            tx=session,
        )

        if existing_pos is None:
            ord_is_paper = getattr(order, "is_paper", None)
            closed_pos: Any = await store.create_position_record(
                order_id=order.id,
                analysis_id=order.analysis_id,
                broker_ticket=t_ticket,
                symbol=order.symbol,
                direction=order.direction.lower(),
                volume=float(getattr(deals[0], "volume", order.requested_volume)),
                entry_price=deal_price,
                sl=getattr(deals[0], "sl", None),
                tp=getattr(deals[0], "tp", None),
                opened_at=order.created_at or _or_mod.clock.now(),
                closed_at=_or_mod.clock.now(),
                status="closed",
                pnl=deal_pnl,
                is_paper=bool(ord_is_paper) if ord_is_paper is not None else reconciler.dry_run,
                source_strategy_id=getattr(order, "source_strategy_id", None),
                decision_source=getattr(order, "decision_source", None),
                tx=session,
                flush=True,
            )

            try:
                c_dt = closed_pos.closed_at
                o_dt = closed_pos.opened_at
                if c_dt is not None and o_dt is not None:
                    c_utc = c_dt if c_dt.tzinfo is not None else c_dt.replace(tzinfo=timezone.utc)
                    o_utc = o_dt if o_dt.tzinfo is not None else o_dt.replace(tzinfo=timezone.utc)
                    calc_holding = max(0.0, (c_utc - o_utc).total_seconds() / 3600.0)
                else:
                    calc_holding = 0.0
                await store.add_trade_outcome(
                    analysis_id=order.analysis_id,
                    position_id=closed_pos.id,
                    symbol=order.symbol,
                    direction=order.direction.lower(),
                    entry_price=deal_price,
                    exit_price=getattr(exit_deal, "price", deal_price),
                    stop_loss=closed_pos.sl,
                    take_profit=closed_pos.tp,
                    pnl_usd=deal_pnl,
                    opened_at=closed_pos.opened_at,
                    closed_at=closed_pos.closed_at,
                    holding_hours=calc_holding,
                    was_profitable=deal_pnl > 0,
                    exit_reason="external_terminal_deal_close",
                    source_strategy_id=getattr(order, "source_strategy_id", None),
                    tx=session,
                )
            except Exception as out_err:
                _or_mod.logger.debug(f"[OrderReconciler] TradeOutcome creation note: {out_err}")

            if reconciler.execution_service:
                try:
                    gate = getattr(reconciler.execution_service, "gate", None)
                    if gate and hasattr(gate, "update_risk_state"):
                        await gate.update_risk_state(session, pnl_delta=deal_pnl)
                except Exception as gate_err:
                    _or_mod.logger.debug(f"[OrderReconciler] Risk state update note: {gate_err}")

        await reconciler._publish_order_event(
            order,
            old_st,
            _or_mod.OrderStatus.FILLED.value,
            {"ticket": t_ticket, "price": deal_price, "source": "reconciler_deals"},
        )
        stats["delta_classification"][_or_mod.ReconciliationDeltaType.MATCHED.value] += 1
        return

    old_st = order.status.value
    terminal_reason = "Order removed or cancelled externally in terminal"
    new_state = _or_mod.OrderStatus.CANCELLED

    hist_found = False
    hist_fetch_failed = False
    if t_ticket:
        try:
            hist_orders = None
            if reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_order_history"):
                hist_orders = await asyncio.wait_for(
                    reconciler.broker_adapter.get_order_history(t_ticket), timeout=10.0
                )
            elif reconciler.mt5_client and hasattr(reconciler.mt5_client, "get_order_history"):
                hist_orders = await asyncio.wait_for(reconciler.mt5_client.get_order_history(t_ticket), timeout=10.0)
            if hist_orders:
                hist_found = True
                hist_state = getattr(hist_orders[0], "state", None)
                if hist_state is None and isinstance(hist_orders[0], dict):
                    hist_state = hist_orders[0].get("state")
                if hist_state == 5 or str(hist_state).lower() == "expired":
                    new_state = _or_mod.OrderStatus.EXPIRED
                    terminal_reason = "Order expired externally in terminal"
        except Exception as hist_err:
            _or_mod.logger.error(
                "[OrderReconciler] Order history fetch failed for Order %s (#%s) — preserving status (fail-closed): %s",
                order.id,
                t_ticket,
                hist_err,
            )
            hist_fetch_failed = True

    if hist_fetch_failed:
        return

    if order.status == _or_mod.OrderStatus.SUBMITTED and not hist_found:
        stats["delta_classification"][_or_mod.ReconciliationDeltaType.MID_ORDER_AMBIGUOUS.value] += 1
        _or_mod.logger.critical(
            f"[OrderReconciler] HALT TRIGGERED: MID_ORDER_AMBIGUOUS detected for Order {order.id} "
            f"({order.symbol} #{t_ticket}). Order submitted to broker but missing from all terminal feeds. "
            f"Preserving SUBMITTED status and arming ESTOP."
        )
        try:
            from monika.application.agent.estop import arm_estop

            arm_estop(
                reason=f"MID_ORDER_AMBIGUOUS on order {order.id} ({order.symbol} #{t_ticket})",
                actor="OrderReconciler",
            )
        except Exception as estop_err:
            _or_mod.logger.error(f"[OrderReconciler] Failed to arm ESTOP: {estop_err}")
        eg = getattr(reconciler.execution_service, "effect_gate", None) if reconciler.execution_service else None
        if eg is not None and hasattr(eg, "require_reconciliation"):
            eg.require_reconciliation(f"MID_ORDER_AMBIGUOUS on order {order.id} ({order.symbol} #{t_ticket})")
        return

    stats["delta_classification"][_or_mod.ReconciliationDeltaType.MATCHED.value] += 1
    evt = order.transition_to(
        new_state,
        reason=terminal_reason,
        allow_same_state=True,
    )
    session.add(evt)
    stats["orders_cancelled"] += 1
    _or_mod.logger.info(
        f"[OrderReconciler] Order {order.id} ({order.symbol} #{t_ticket}) "
        f"transitioned to {new_state.value} (not found in terminal)"
    )
    await reconciler._publish_order_event(
        order,
        old_st,
        new_state.value,
        {"ticket": t_ticket, "reason": terminal_reason, "source": "reconciler"},
    )


async def reconcile_positions(
    reconciler: Any,
    session: Any,
    terminal_positions: List[dict],
) -> PositionReconcileStats:
    """Reconcile open positions in DB against active terminal positions."""
    from monika.application.scheduler import order_reconciler as _or_mod

    stats: PositionReconcileStats = {
        "positions_checked": 0,
        "positions_closed": 0,
        "positions_modified": 0,
        "untracked_adopted": 0,
        "foreign_node_detected": 0,
        "delta_classification": {k.value: 0 for k in _or_mod.ReconciliationDeltaType},
    }

    term_positions_by_ticket: Dict[int, dict] = {}
    for p in terminal_positions:
        t = p.get("ticket")
        if t is not None:
            try:
                term_positions_by_ticket[int(t)] = p
            except (ValueError, TypeError) as exc:
                logger.debug("OrderReconciler helper skipping invalid ticket %r: %s", t, exc)

    store = _or_mod._trade_store()
    open_db_positions: list[Any] = await store.list_positions_by_status(
        statuses=["open"],
        is_paper=False,
        tx=session,
    )

    for db_pos in open_db_positions:
        if getattr(db_pos, "is_paper", False):
            continue

        stats["positions_checked"] += 1
        ticket = db_pos.mt5_ticket
        if ticket is None:
            continue

        if ticket not in term_positions_by_ticket:
            closing_active = hasattr(reconciler.execution_service, "_closing_tickets") and db_pos.mt5_ticket in getattr(
                reconciler.execution_service, "_closing_tickets", set()
            )
            if closing_active:
                continue
            db_pos.status = "closed"
            db_pos.closed_at = _or_mod.clock.now()
            stats["positions_closed"] += 1

            deals = []
            now_utc = _or_mod.clock.now()
            if now_utc.tzinfo is None:
                now_utc = now_utc.replace(tzinfo=timezone.utc)
            try:
                if reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_deal_history"):
                    deals = await asyncio.wait_for(reconciler.broker_adapter.get_deal_history(ticket), timeout=10.0)
                elif reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_deals"):
                    deals = await asyncio.wait_for(reconciler.broker_adapter.get_deals(ticket), timeout=10.0)
                elif reconciler.mt5_client and hasattr(reconciler.mt5_client, "_run"):
                    from monika.core.container import resolve_port

                    deals = await asyncio.wait_for(
                        resolve_port("broker_gateway_port", _or_mod.BrokerGatewayPort).fetch_terminal_deal_history(
                            reconciler.mt5_client, ticket
                        ),
                        timeout=10.0,
                    )
            except Exception:
                deals = []

            if not deals and getattr(db_pos, "symbol", None):
                try:
                    from datetime import timedelta

                    open_ref = getattr(db_pos, "opened_at", None) or db_pos.closed_at
                    if open_ref is not None and open_ref.tzinfo is None:
                        open_ref = open_ref.replace(tzinfo=timezone.utc)
                    since_dt = open_ref - timedelta(days=1) if open_ref is not None else None
                    until_dt = now_utc + timedelta(hours=1)
                    raw_sym_deals = None
                    if reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_deal_history"):
                        raw_sym_deals = await asyncio.wait_for(
                            reconciler.broker_adapter.get_deal_history(
                                symbol=db_pos.symbol, date_from=since_dt, date_to=until_dt
                            ),
                            timeout=10.0,
                        )
                    elif reconciler.mt5_client and hasattr(reconciler.mt5_client, "get_deal_history"):
                        raw_sym_deals = await asyncio.wait_for(
                            reconciler.mt5_client.get_deal_history(
                                symbol=db_pos.symbol, date_from=since_dt, date_to=until_dt
                            ),
                            timeout=10.0,
                        )
                    if raw_sym_deals:
                        deals = [
                            d
                            for d in raw_sym_deals
                            if getattr(d, "position_id", None) == ticket
                            or getattr(d, "order", None) == ticket
                            or (isinstance(d, dict) and (d.get("position_id") == ticket or d.get("order") == ticket))
                        ]
                except Exception as wide_err:
                    logger.debug("OrderReconciler wide-window deal fallback skipped for #%s: %s", ticket, wide_err)

            if deals:
                from monika.domain.risk.position_math import (
                    extract_mt5_close_deal_utc,
                    map_mt5_deal_reason,
                    summarize_mt5_close_deals,
                )

                broker_offset_sec = int(getattr(reconciler.mt5_client, "_broker_utc_offset_seconds", 0) or 0)
                deal_close_dt = extract_mt5_close_deal_utc(
                    deals, broker_offset_seconds=broker_offset_sec, now_utc=now_utc
                )
                if deal_close_dt is not None:
                    db_pos.closed_at = deal_close_dt
                deal_profit, deal_exit_px, deal_reason = summarize_mt5_close_deals(deals)
                if deal_profit is not None:
                    db_pos.pnl = deal_profit
                    if hasattr(db_pos, "accounting_status"):
                        db_pos.accounting_status = "ok"
                elif hasattr(db_pos, "accounting_status"):
                    db_pos.accounting_status = "unreconciled_missing_deal"
                setattr(db_pos, "_mt5_close_reason", deal_reason)
                if deal_exit_px is not None:
                    setattr(db_pos, "_mt5_exit_price", deal_exit_px)
                    if hasattr(db_pos, "exit_price"):
                        db_pos.exit_price = deal_exit_px
                if hasattr(db_pos, "exit_reason"):
                    db_pos.exit_reason = (
                        map_mt5_deal_reason(deal_reason) if deal_reason is not None else "external_terminal_close"
                    )
            else:
                if hasattr(db_pos, "accounting_status"):
                    db_pos.accounting_status = "unreconciled_missing_deal"
                if hasattr(db_pos, "exit_reason"):
                    db_pos.exit_reason = "external_terminal_close"

            equity = None
            try:
                if reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_account_info"):
                    acct = await reconciler.broker_adapter.get_account_info()
                    equity = acct.get("equity") if acct else None
                elif reconciler.mt5_client and hasattr(reconciler.mt5_client, "get_account_info"):
                    acct = await reconciler.mt5_client.get_account_info()
                    equity = acct.get("equity") if acct else None
            except Exception as exc:
                logger.debug("OrderReconciler helper equity lookup skipped: %s", exc)

            closing_active = hasattr(reconciler.execution_service, "_closing_tickets") and db_pos.mt5_ticket in getattr(
                reconciler.execution_service, "_closing_tickets", set()
            )
            # RC-32: Atomically claim open->closed transition before updating RiskState PnL/drawdown
            claimed_close = True
            if getattr(db_pos, "id", None) is not None and not closing_active:
                claim_fn = getattr(store, "claim_position_closed", None)
                if callable(claim_fn):
                    import inspect as _inspect

                    claim_res = claim_fn(
                        position_id=int(db_pos.id),
                        closed_at=db_pos.closed_at or now_utc,
                        exit_price=getattr(db_pos, "exit_price", None),
                        exit_reason=getattr(db_pos, "exit_reason", None),
                        pnl=getattr(db_pos, "pnl", None),
                        accounting_status=getattr(db_pos, "accounting_status", None),
                        tx=session,
                    )
                    claimed_close = bool(await claim_res if _inspect.isawaitable(claim_res) else claim_res)
            elif closing_active:
                claimed_close = False

            if db_pos.pnl is not None and reconciler.execution_service and claimed_close:
                try:
                    gate = getattr(reconciler.execution_service, "gate", None)
                    if gate and hasattr(gate, "update_risk_state"):
                        from monika.domain.market.session_info import get_trading_day_start

                        today_start = get_trading_day_start(getattr(reconciler, "settings", None), now=now_utc)
                        closed_ref = db_pos.closed_at or now_utc
                        if closed_ref.tzinfo is None:
                            closed_ref = closed_ref.replace(tzinfo=timezone.utc)
                        effective_delta = db_pos.pnl if closed_ref >= today_start else 0.0
                        await gate.update_risk_state(session, pnl_delta=effective_delta, equity=equity)
                except Exception as gate_err:
                    _or_mod.logger.debug(f"[OrderReconciler] Risk state update error: {gate_err}")

            try:
                has_outcome = await store.has_trade_outcome_for_position(position_id=int(db_pos.id), tx=session)

                if not has_outcome:
                    related_analysis: Any = None
                    if db_pos.analysis_id:
                        related_analysis = await store.get_asset_analysis_by_id(
                            analysis_id=int(db_pos.analysis_id),
                            tx=session,
                        )

                    exit_price = getattr(db_pos, "_mt5_exit_price", None) or (
                        db_pos.exit_price if hasattr(db_pos, "exit_price") else None
                    )
                    closed_at = db_pos.closed_at
                    opened_at = db_pos.opened_at
                    holding_duration = None
                    if closed_at is not None and opened_at is not None:
                        c_utc = closed_at if closed_at.tzinfo is not None else closed_at.replace(tzinfo=timezone.utc)
                        o_utc = opened_at if opened_at.tzinfo is not None else opened_at.replace(tzinfo=timezone.utc)
                        holding_duration = max(0.0, (c_utc - o_utc).total_seconds() / 3600.0)

                    await store.add_trade_outcome(
                        analysis_id=db_pos.analysis_id,
                        position_id=db_pos.id,
                        symbol=db_pos.symbol,
                        direction=db_pos.direction,
                        entry_price=db_pos.entry_price,
                        exit_price=exit_price,
                        stop_loss=db_pos.sl,
                        take_profit=db_pos.tp,
                        pnl_usd=db_pos.pnl,
                        confluence_score=getattr(related_analysis, "confluence_score", None),
                        priced_in_score=getattr(related_analysis, "priced_in_score", None),
                        analysis_confidence=getattr(related_analysis, "confidence", None),
                        opened_at=db_pos.opened_at,
                        closed_at=db_pos.closed_at,
                        holding_hours=holding_duration,
                        was_profitable=(db_pos.pnl > 0) if db_pos.pnl is not None else None,
                        exit_reason=getattr(db_pos, "exit_reason", None) or "external_terminal_close",
                        was_debate_modified=bool(getattr(related_analysis, "was_debate_modified", False)),
                        decision_source=getattr(related_analysis, "decision_source", None),
                        tx=session,
                    )

                    strat_id = getattr(related_analysis, "source_strategy_id", None) if related_analysis else None
                    if strat_id:
                        try:
                            from monika.application.analysis.strategies.decay_monitor import (
                                get_strategy_decay_monitor,
                            )

                            decay_mon = get_strategy_decay_monitor()
                            decay_mon.record_trade_outcome(
                                strategy_id=str(strat_id),
                                win=(db_pos.pnl or 0.0) > 0,
                            )
                            await decay_mon.save_to_db(session)
                        except Exception as decay_err:
                            _or_mod.logger.debug(f"[OrderReconciler] StrategyDecayMonitor record error: {decay_err}")
            except Exception as out_err:
                _or_mod.logger.debug(f"[OrderReconciler] TradeOutcome creation error: {out_err}")

            _or_mod.logger.info(
                f"[OrderReconciler] Position #{ticket} ({db_pos.symbol}) closed externally. PnL: {db_pos.pnl}"
            )
            continue

        term_pos = term_positions_by_ticket[ticket]
        modified = False

        new_sl = term_pos.get("sl")
        if new_sl is not None and (db_pos.sl is None or abs(float(db_pos.sl) - float(new_sl)) > 1e-5):
            db_pos.sl = float(new_sl)
            modified = True

        new_tp = term_pos.get("tp")
        if new_tp is not None and (db_pos.tp is None or abs(float(db_pos.tp) - float(new_tp)) > 1e-5):
            db_pos.tp = float(new_tp)
            modified = True

        new_vol = term_pos.get("volume")
        if new_vol is not None and (db_pos.volume is None or abs(float(db_pos.volume) - float(new_vol)) > 1e-5):
            db_pos.volume = float(new_vol)
            modified = True

        if modified:
            stats["positions_modified"] += 1
            _or_mod.logger.info(
                f"[OrderReconciler] Position #{ticket} ({db_pos.symbol}) modified externally: "
                f"SL={db_pos.sl}, TP={db_pos.tp}, Vol={db_pos.volume}"
            )

    known_tickets = {p.mt5_ticket for p in open_db_positions if p.mt5_ticket is not None}
    for t_ticket, t_pos in term_positions_by_ticket.items():
        if t_ticket not in known_tickets:
            foreign_tag = detect_foreign_node_tag(reconciler, t_pos)
            if foreign_tag is not None:
                await handle_foreign_node_detected(
                    reconciler,
                    session,
                    store,
                    ticket=t_ticket,
                    symbol=str(t_pos.get("symbol") or ""),
                    foreign_tag=foreign_tag,
                    item_kind="position",
                    stats=stats,
                )
                continue
            if _is_external_magic(reconciler, t_pos):
                continue
            existing_any = await store.find_position_by_ticket(broker_ticket=t_ticket, tx=session)

            if existing_any is None:
                raw_dir = t_pos.get("direction")
                raw_type = t_pos.get("type")
                if raw_dir in ("buy", "sell", "BUY", "SELL"):
                    adopted_dir = str(raw_dir).lower()
                elif raw_type == 0:
                    adopted_dir = "buy"
                elif raw_type == 1:
                    adopted_dir = "sell"
                else:
                    _or_mod.logger.error(
                        "[OrderReconciler] Refusing to adopt ticket #%s with unknown direction=%r type=%r (fail-closed)",
                        t_ticket,
                        raw_dir,
                        raw_type,
                    )
                    continue
                adopted_pos: Any = await store.create_position_record(
                    order_id=None,
                    analysis_id=None,
                    broker_ticket=t_ticket,
                    symbol=t_pos.get("symbol", ""),
                    direction=adopted_dir,
                    volume=float(t_pos.get("volume", 0.1)),
                    entry_price=float(t_pos.get("price_open", t_pos.get("open_price", 0.0))),
                    sl=t_pos.get("sl"),
                    tp=t_pos.get("tp"),
                    opened_at=t_pos.get("time") or _or_mod.clock.now(),
                    status="open",
                    is_paper=False,
                    tx=session,
                    flush=False,
                )
                stats["untracked_adopted"] += 1
                stats["delta_classification"][_or_mod.ReconciliationDeltaType.UNKNOWN_FILL.value] += 1
                _or_mod.logger.warning(
                    f"[OrderReconciler] Adopted untracked terminal position #{t_ticket} "
                    f"({adopted_pos.symbol} {adopted_pos.direction} {adopted_pos.volume} lots)"
                )

    return stats


def _is_external_magic(reconciler: Any, item: Mapping[str, Any]) -> bool:
    """Return True when a broker item explicitly carries a manual (`magic=0`), foreign-EA, or invalid magic."""
    raw_magic = item.get("magic")
    if raw_magic is None:
        return False
    try:
        magic_val = int(raw_magic)
    except TypeError, ValueError:
        return True
    return magic_val != int(getattr(reconciler, "expected_magic", 20250101))


def detect_foreign_node_tag(reconciler: Any, item: Mapping[str, Any]) -> Optional[str]:
    """Return offending 4-hex node tag when a matching-magic broker item belongs to another node."""
    from monika.core.security.device_tokens import parse_node_tag_from_comment

    raw_magic = item.get("magic")
    if raw_magic is None:
        return None
    try:
        magic_val = int(raw_magic)
    except TypeError, ValueError:
        return None
    if magic_val != int(getattr(reconciler, "expected_magic", 20250101)):
        return None
    other_tag = parse_node_tag_from_comment(item.get("comment"))
    local_tag = str(getattr(reconciler, "node_tag", "") or "").lower()
    if other_tag is not None and local_tag and other_tag != local_tag:
        return other_tag
    return None


async def handle_foreign_node_detected(
    reconciler: Any,
    session: Any,
    store: Any,
    *,
    ticket: int,
    symbol: str,
    foreign_tag: str,
    item_kind: str,
    stats: OrderReconcileStats | PositionReconcileStats | dict[str, Any],
) -> None:
    """Trigger fail-closed execution halt, activity log, EventBus, and critical alert for foreign-node fills."""
    from monika.application.scheduler import order_reconciler as _or_mod

    local_tag = str(getattr(reconciler, "node_tag", "") or "unknown")
    msg = (
        f"FOREIGN_NODE_DETECTED on {item_kind} #{ticket} ({symbol}): "
        f"tag 'N:{foreign_tag}|' belongs to another Monika node (local='N:{local_tag}|')."
    )
    reconciler._foreign_node_halted = True
    reconciler._foreign_node_reason = msg
    stats["foreign_node_detected"] = int(stats.get("foreign_node_detected", 0)) + 1
    stats["delta_classification"][_or_mod.ReconciliationDeltaType.FOREIGN_NODE_DETECTED.value] += 1
    _or_mod.logger.critical("[OrderReconciler] %s Halting local execution (fail-closed).", msg)

    eg = getattr(reconciler.execution_service, "effect_gate", None) if reconciler.execution_service else None
    if eg is not None and hasattr(eg, "require_reconciliation"):
        eg.require_reconciliation(msg)

    if hasattr(store, "log_activity"):
        try:
            await store.log_activity(
                category="risk",
                description=msg,
                actor=f"OrderReconciler:{local_tag}",
                tx=session,
                commit=False,
            )
        except Exception as log_err:
            _or_mod.logger.debug("[OrderReconciler] Foreign-node activity log note: %s", log_err)

    try:
        bus = _or_mod.get_event_bus()
        await bus.publish(
            _or_mod.CircuitBreakerEvent(
                component="OrderReconciler",
                reason=msg,
                is_active=True,
                cooldown_seconds=0,
            )
        )
    except Exception as bus_err:
        _or_mod.logger.debug("[OrderReconciler] Foreign-node CircuitBreakerEvent note: %s", bus_err)

    try:
        from monika.core.container import resolve_port
        from monika.domain.ports.notification_port import NotificationPort

        await resolve_port("notification_port", NotificationPort).send_critical(msg)
    except Exception as notif_err:
        _or_mod.logger.debug("[OrderReconciler] Foreign-node notification skipped: %s", notif_err)


async def reconcile_once(reconciler: Any, session: Optional[Any] = None) -> ReconcilePassStats:
    """Execute one full reconciliation cycle across orders and positions."""
    from monika.application.scheduler import order_reconciler as _or_mod

    async with reconciler._reconcile_lock:
        terminal_orders = await reconciler.get_terminal_orders()
        terminal_positions = await reconciler.get_terminal_positions()

        if terminal_orders is None or terminal_positions is None:
            _or_mod.logger.warning(
                f"[OrderReconciler] Terminal state unavailable (orders={terminal_orders is not None}, "
                f"positions={terminal_positions is not None}). Skipping reconciliation pass."
            )
            return {"skipped": True, "reason": "terminal_unavailable"}

        async def _reconcile_under_lock(tx_session: Any, *, commit: bool) -> ReconcilePassStats:
            async with _or_mod.transactional_advisory_lock(tx_session, "order_reconciler_pass") as acquired:
                if not acquired:
                    return {"skipped": True, "reason": "advisory_lock_unavailable"}
                order_stats = await reconciler.reconcile_orders(tx_session, terminal_orders, terminal_positions)
                pos_stats = await reconciler.reconcile_positions(tx_session, terminal_positions)
                if commit:
                    await tx_session.commit()
                else:
                    await tx_session.flush()
                combined: ReconcilePassStats = {
                    "orders_checked": order_stats.get("orders_checked", 0),
                    "orders_accepted": order_stats.get("orders_accepted", 0),
                    "orders_filled": order_stats.get("orders_filled", 0),
                    "orders_partially_filled": order_stats.get("orders_partially_filled", 0),
                    "orders_cancelled": order_stats.get("orders_cancelled", 0),
                    "positions_checked": pos_stats.get("positions_checked", 0),
                    "positions_closed": pos_stats.get("positions_closed", 0),
                    "positions_modified": pos_stats.get("positions_modified", 0),
                    "untracked_adopted": pos_stats.get("untracked_adopted", 0),
                    "foreign_node_detected": order_stats.get("foreign_node_detected", 0)
                    + pos_stats.get("foreign_node_detected", 0),
                    "delta_classification": {
                        **order_stats.get("delta_classification", {}),
                        **pos_stats.get("delta_classification", {}),
                    },
                }
                return combined

        if session is not None:
            merged = await _reconcile_under_lock(session, commit=False)
        else:
            async with _or_mod.get_session() as new_session:
                merged = await _reconcile_under_lock(new_session, commit=True)

        if merged.get("skipped"):
            return merged

    pam = getattr(reconciler.mt5_client, "pending_action_manager", None)
    if pam is not None and hasattr(pam, "reconcile_at_boot"):
        try:
            await pam.reconcile_at_boot(reconciler.mt5_client)
            if not pam.has_ambiguous_actions():
                eg = getattr(getattr(reconciler, "execution_service", None), "effect_gate", None)
                if eg is not None and hasattr(eg, "mark_reconciled"):
                    eg.mark_reconciled()
        except Exception as pam_err:
            _or_mod.logger.warning("[OrderReconciler] PendingAction reconciliation note: %s", pam_err)

    return merged
