"""Trigger execution handlers, invalidation checking, and reanalysis routing."""

import asyncio
import json
import logging
import math
from datetime import datetime, timezone
from typing import Any, Optional

from monika.core.config.strategy_profiles import is_classic_stage2_disabled
from monika.core.primitives.decision_primitives import parse_noul_bool
from monika.domain.ports.notification_port import NotificationPort

logger = logging.getLogger("TradingAgent.TriggerChecker")


async def validate_non_exit_trigger_with_decision_model(checker: Any, trigger: Any, store: Any) -> bool:
    """Return True if trigger remains valid (or Decision Model validation bypassed), False if invalidated."""
    from monika.application.scheduler import trigger_checker as _tc

    tid = getattr(trigger, "id", None)
    trigger_key = tid if tid is not None else id(trigger)
    uncertain_ids = getattr(checker, "_uncertain_trigger_ids", None)
    if isinstance(uncertain_ids, set):
        uncertain_ids.discard(trigger_key)

    try:
        resolved_sym = getattr(getattr(trigger, "analysis", None), "symbol", None) or getattr(trigger, "symbol", None)
        cur_px = None
        if resolved_sym:
            try:
                from monika.application.services.market_snapshot_service import MarketSnapshotService

                snap = MarketSnapshotService.get_instance().get_snapshot(
                    resolved_sym, "M15"
                ) or MarketSnapshotService.get_instance().get_snapshot(resolved_sym, "H1")
                snap_close = getattr(snap, "close", None) if snap else None
                if snap_close is not None:
                    cur_px = float(snap_close)
            except Exception as exc:
                logger.debug("TriggerAction MarketSnapshot close probe skipped for %s: %s", resolved_sym, exc)
            if cur_px is None:
                try:
                    from monika.domain.market.candle_ring_buffer import RingBufferHub

                    hub = RingBufferHub.get_instance()
                    candles = hub.get_latest_candles(resolved_sym, "M15", 1) or hub.get_latest_candles(
                        resolved_sym, "H1", 1
                    )
                    if candles and "close" in candles[-1]:
                        cur_px = float(candles[-1]["close"])
                except Exception as exc:
                    logger.debug("TriggerAction MT5 M5 candle close probe skipped for %s: %s", resolved_sym, exc)
            if cur_px is None:
                try:
                    async with _tc.get_session() as s_px:
                        lb: Any = await store.get_latest_price_bar(
                            symbols=[resolved_sym],
                            tx=s_px,
                        )
                        if lb and getattr(lb, "close", None) is not None:
                            cur_px = float(lb.close)
                except Exception as exc:
                    logger.debug("TriggerAction DB OHLCV close probe skipped for %s: %s", resolved_sym, exc)
        macro_ctx = getattr(getattr(trigger, "analysis", None), "rationale", None) or ""
        decision_val = await checker.validate_trigger_with_decision_model(
            trigger, symbol=resolved_sym, current_price=cur_px, macro_context=macro_ctx
        )
        if (
            decision_val
            and not parse_noul_bool(decision_val.get("is_still_valid"), default=True)
            and (decision_val.get("invalidation_risk") or 0) >= 3
        ):
            logger.info(
                f"Trigger {trigger.id} price condition met, but invalidated by Decision Model check (risk={decision_val.get('invalidation_risk')})"
            )
            async with _tc.get_session() as session:
                await store.update_trigger_status(trigger_id=trigger.id, status="invalid", tx=session)
                await _tc.safe_commit(session, label="trigger_decision_invalidated")
            return False
        if decision_val and bool(decision_val.get("invalidation_risk_uncertain")):
            if not isinstance(uncertain_ids, set):
                uncertain_ids = set()
                checker._uncertain_trigger_ids = uncertain_ids
            uncertain_ids.add(trigger_key)
            return True
    except Exception as decision_err:
        logger.debug(f"Trigger Decision Model pre-fire validation bypassed: {decision_err}")
    return True


async def dispatch_fired_trigger_actions(
    checker: Any,
    trigger: Any,
    symbol: Optional[str],
    store: Any,
    reanalyzed: list[str],
) -> None:
    """Handle notifications, preplanned order execution, and Stage 2 reanalysis after trigger firing."""
    from monika.application.scheduler import trigger_checker as _tc

    trigger_cond = trigger.condition_json if isinstance(trigger.condition_json, dict) else {}
    if isinstance(trigger.condition_json, str):
        try:
            trigger_cond = json.loads(trigger.condition_json)
        except Exception:
            trigger_cond = {}

    if getattr(trigger, "trigger_type", "") == "event_rule":
        from monika.application.scheduler._condition_event_rules import dispatch_event_rule_action

        await dispatch_event_rule_action(checker, trigger, store, reanalyzed)
        return

    if trigger_cond.get("pre_news_shield"):
        try:
            from monika.core.container import resolve_port

            event_title = trigger_cond.get("event_title") or trigger_cond.get("note") or "High-Impact News"
            lead_mins = int(float(trigger_cond.get("lead_minutes") or 30))
            raw_ev_time = trigger_cond.get("event_time") or trigger_cond.get("time")
            if raw_ev_time:
                try:
                    ev_dt = datetime.fromisoformat(str(raw_ev_time).replace("Z", "+00:00"))
                    if ev_dt.tzinfo is None:
                        ev_dt = ev_dt.replace(tzinfo=timezone.utc)
                    now_dt = _tc.clock.now()
                    if now_dt.tzinfo is None:
                        now_dt = now_dt.replace(tzinfo=timezone.utc)
                    lead_mins = max(0, int((ev_dt - now_dt).total_seconds() // 60))
                except (TypeError, ValueError) as parse_err:
                    logger.debug(f"Pre-news event time parse fallback: {parse_err}")
            shield_msg = (
                f"🛡️ <b>Peringatan Pre-News Shield</b>\n\n"
                f"<b>Agenda:</b> {event_title}\n"
                f"<b>Hitung Mundur:</b> {lead_mins} menit lagi\n"
                f"<b>Rekomendasi 1-Tap:</b> Pertimbangkan <code>secure_positions</code> atau <code>pause_trading</code> sebelum volatilitas rilis."
            )
            notifier_alert: Any = resolve_port("notification_port", NotificationPort).create_notifier()
            await notifier_alert.send_message(shield_msg)
            logger.info(f"Pre-news shield notification sent for trigger #{trigger.id} ({event_title})")
        except Exception as shield_notify_err:
            logger.error(f"Failed to send pre-news shield notification: {shield_notify_err}")
    elif trigger_cond.get("is_user_alert"):
        try:
            from monika.core.container import resolve_port

            p_level = trigger_cond.get("price") or trigger_cond.get("target_price")
            cond_dir = trigger_cond.get("direction") or trigger_cond.get("condition", "")
            note_text = trigger_cond.get("note", "")
            alert_msg = f" <b>Price Alert Triggered!</b>\n\n<b>Symbol:</b> {symbol}\n<b>Condition:</b> Price reached {cond_dir} {p_level}"
            if note_text:
                alert_msg += f"\n<b>Note:</b> {note_text}"
            notifier_alert: Any = resolve_port("notification_port", NotificationPort).create_notifier()
            await notifier_alert.send_message(alert_msg)
            logger.info(f"User price alert notification sent for trigger #{trigger.id} ({symbol})")
        except Exception as alert_notify_err:
            logger.error(f"Failed to send user alert notification: {alert_notify_err}")

        if trigger_cond.get("trigger_reanalysis") and symbol and checker._per_asset:
            logger.info(f"User alert #{trigger.id} requested background re-analysis for {symbol}")
            checker._spawn_background_reanalysis(symbol)

    preplanned_order = trigger_cond.get("preplanned_order") if isinstance(trigger_cond, dict) else None
    tid = getattr(trigger, "id", None)
    trigger_key = tid if tid is not None else id(trigger)
    uncertain_ids = getattr(checker, "_uncertain_trigger_ids", None)
    if isinstance(uncertain_ids, set) and trigger_key in uncertain_ids:
        uncertain_ids.discard(trigger_key)
        logger.info(
            f"Trigger {trigger.id} invalidation risk uncertain -> suppressing preplanned order and routing reanalysis for {symbol}"
        )
        if symbol and checker._per_asset:
            checker._spawn_background_reanalysis(symbol)
            reanalyzed.append(symbol)
        return

    if preplanned_order and checker._execution_service:
        logger.info(f"Trigger {trigger.id} fired -> Executing preplanned order deterministically for {symbol}")
        try:
            async with _tc.get_session() as session:
                exec_res = await checker._execution_service.execute_preplanned_order(
                    session=session,
                    symbol=symbol,
                    order_plan=preplanned_order,
                    trigger_id=trigger.id,
                    analysis_id=trigger.asset_analysis_id,
                )
                logger.info(
                    f"Preplanned order result for {symbol}: {exec_res.summary() if hasattr(exec_res, 'summary') else exec_res}"
                )
                try:
                    await store.emit_trading_event(
                        event_type="trigger.price_level",
                        payload={"symbol": symbol, "trigger_id": trigger.id, "preplanned": True},
                        correlation_id=f"trigger_{trigger.id}",
                        actor="trigger_checker",
                        tx=session,
                    )
                except Exception as exc:
                    logger.debug("TriggerAction execution audit log persist skipped: %s", exc)
        except Exception as exec_err:
            logger.error(f"Execution of preplanned order failed for {symbol}: {exec_err}")
        if symbol is not None:
            reanalyzed.append(symbol)
        if symbol and checker._per_asset:
            checker._spawn_background_reanalysis(symbol)
    elif symbol and checker._per_asset:
        if is_classic_stage2_disabled(getattr(checker, "settings", None)):
            logger.info(
                f"[TriggerChecker] Trigger {trigger.id} fired for {symbol}; "
                "classic Stage 2 reanalysis skipped under active profile/engine."
            )
            return
        per_asset = checker._per_asset
        logger.info(f"Trigger {trigger.id} fired -> triggering re-analysis for {symbol}")
        cycle_lock = getattr(checker._cycle_scheduler, "_cycle_lock", None) if checker._cycle_scheduler else None

        async def _execute_trigger_reanalysis():
            from monika.application.agent.turn_lease_manager import SymbolTurnLeaseManager

            lease_mgr = SymbolTurnLeaseManager.get_instance()
            holder_id = f"trigger_{trigger.id}"
            async with lease_mgr.hold_lease(symbol, holder_id=holder_id, track_mode="ai") as acquired:
                if not acquired:
                    await lease_mgr.coalesce_event(
                        symbol,
                        event_text=f"Price trigger {trigger.id} fired for {symbol}.",
                        sender=holder_id,
                        track_mode="ai",
                    )
                    logger.info(f"[TriggerChecker] Skipping duplicate reanalysis for {symbol}; active AI lease held.")
                    return
                async with _tc.get_session() as session:
                    analysis_res = await per_asset.run_one(session, symbol, bypass_prescreen=True, skip_cooldown=True)
                    reanalyzed.append(symbol)

                    dec = analysis_res.get("decision", "").lower() if isinstance(analysis_res, dict) else ""
                    if dec in ("buy", "sell") and analysis_res.get("analysis_id"):
                        auto_exec = bool((checker.settings or {}).get("trading", {}).get("auto_execute", False))
                        if auto_exec:
                            try:
                                from monika.application.graph.reactive_graph import get_reactive_graph

                                reactive_graph = get_reactive_graph()
                                curr_price = analysis_res.get("current_price") or analysis_res.get("entry_price")
                                reactive_state = {
                                    "symbols": [symbol],
                                    "event_type": "price_trigger",
                                    "event_data": {
                                        "trigger_id": trigger.id,
                                        "analysis_id": analysis_res.get("analysis_id"),
                                        "symbol": symbol,
                                        "current_price": curr_price,
                                    },
                                    "actionable_trades": [(symbol, analysis_res)],
                                    "market_regime": "normal",
                                    "summary": {},
                                    "errors": [],
                                    "should_pause": False,
                                }
                                config = {"configurable": {"scheduler": checker._cycle_scheduler or checker}}
                                logger.info(
                                    f"Routing trigger re-analysis for {symbol} through LangGraph ReactiveStateGraph..."
                                )
                                await reactive_graph.ainvoke(reactive_state, config=config)
                            except Exception as e:
                                logger.error(
                                    f"LangGraph reactive trigger execution failed for {symbol}: {e}",
                                    exc_info=True,
                                )
                        else:
                            logger.info(
                                f"auto_execute=false — sending trade proposal for {symbol} (analysis #{analysis_res.get('analysis_id')}) from trigger re-analysis"
                            )
                        try:
                            from monika.core.container import resolve_port

                            notif_port = resolve_port("notification_port", NotificationPort)
                            notifier: Any = notif_port.create_notifier()
                            notifier_cls: Any = notif_port.get_notifier_factory()
                            ana_id = analysis_res.get("analysis_id")
                            dec = analysis_res.get("decision", "").upper()
                            conf = analysis_res.get("confidence", 0.0)
                            sl = analysis_res.get("stop_loss", "N/A")
                            tp = analysis_res.get("take_profit", "N/A")

                            keyboard = None
                            try:
                                keyboard = notifier_cls.build_trade_proposal_keyboard(str(ana_id))
                            except Exception as kb_err:
                                logger.debug(f"Could not build inline keyboard for trade proposal: {kb_err}")

                            await notifier.send_proposal(
                                f"[TARGET] <b>Trade Proposal from Trigger</b>\n\n"
                                f"<b>Symbol:</b> {symbol}\n"
                                f"<b>Action:</b> {dec}\n"
                                f"<b>Confidence:</b> {conf:.2f}\n"
                                f"<b>SL:</b> {sl} | <b>TP:</b> {tp}\n\n"
                                f"Gunakan tombol di bawah untuk memutuskan.",
                                reply_markup=keyboard,
                            )
                        except Exception as notify_err:
                            logger.error(
                                f"Failed to send trade proposal notification for trigger {symbol}: {notify_err}"
                            )

        if cycle_lock:
            async with cycle_lock:
                await _execute_trigger_reanalysis()
        else:
            await _execute_trigger_reanalysis()


async def check_invalidation_conditions(checker: Any) -> list[dict]:
    from monika.application.scheduler import trigger_checker as _tc

    alerts = []
    store = _tc._trigger_store()

    async with _tc.get_session() as session:
        open_positions: list[Any] = await store.list_open_positions(
            is_paper=bool(checker.dry_run),
            status="open",
            tx=session,
        )

        for pos in open_positions:
            analysis: Any = await store.get_latest_actionable_analysis_before(
                symbol=pos.symbol,
                opened_at=pos.opened_at,
                tx=session,
            )

            if not analysis:
                continue

            current_price = None
            mt5_inst = getattr(checker._execution_service, "mt5", getattr(checker._execution_service, "_mt5", None))
            if mt5_inst:
                try:
                    tick = await asyncio.wait_for(mt5_inst.get_tick(pos.symbol), timeout=5.0)
                    if tick:
                        px_key = "ask" if (getattr(pos, "direction", "") or "").lower() == "sell" else "bid"
                        raw_px = tick.get(px_key) or tick.get("bid")
                        if raw_px:
                            current_price = float(raw_px)
                except Exception as tick_err:
                    logger.debug(f"Failed to fetch live tick for {pos.symbol}: {tick_err}")

            if current_price is None:
                last_bar: Any = await store.get_latest_price_bar(
                    symbols=[pos.symbol],
                    timeframes=["H1", "H4", "M15"],
                    tx=session,
                )
                if not last_bar:
                    continue

                bar_time = (
                    last_bar.timestamp.replace(tzinfo=timezone.utc)
                    if last_bar.timestamp.tzinfo is None
                    else last_bar.timestamp
                )
                if (_tc.clock.now() - bar_time).total_seconds() > 86400:
                    logger.warning(
                        f"[TriggerChecker] Stale price data for {pos.symbol} ({last_bar.timestamp}). Skipping invalidation check."
                    )
                    continue
                current_price = last_bar.close
                if not current_price or not math.isfinite(float(current_price)) or float(current_price) <= 0.0:
                    continue

            invalidation_triggered = False
            trigger_desc = ""

            if analysis.invalidation_price is not None and analysis.invalidation_direction:
                inv_price = float(analysis.invalidation_price)
                if not math.isfinite(inv_price) or inv_price <= 0.0:
                    continue
                inv_dir = analysis.invalidation_direction

                if inv_dir == "above" and current_price > inv_price:
                    invalidation_triggered = True
                    trigger_desc = (
                        f"Price ({current_price:.5f}) is ABOVE invalidation level {inv_price:.5f} "
                        f"[structured field detection]"
                    )
                elif inv_dir == "below" and current_price < inv_price:
                    invalidation_triggered = True
                    trigger_desc = (
                        f"Price ({current_price:.5f}) is BELOW invalidation level {inv_price:.5f} "
                        f"[structured field detection]"
                    )

            elif analysis.invalidation and not analysis.invalidation_price:
                invalidation_text = analysis.invalidation.lower()
                import re

                above_match = re.search(r"(?:close[s]?\s+)?above\s+([\d,]+(?:\.\d+)?)", invalidation_text)
                below_match = re.search(r"(?:close[s]?\s+)?below\s+([\d,]+(?:\.\d+)?)", invalidation_text)

                matched_price = None
                matched_dir = None

                if pos.direction == "buy" and below_match:
                    try:
                        level = float(below_match.group(1).replace(",", ""))
                        if abs(level - current_price) / current_price < 0.20:
                            matched_price = level
                            matched_dir = "below"
                    except ValueError as exc:
                        logger.debug("TriggerAction invalid below invalidation float: %s", exc)
                elif pos.direction == "sell" and above_match:
                    try:
                        level = float(above_match.group(1).replace(",", ""))
                        if abs(level - current_price) / current_price < 0.20:
                            matched_price = level
                            matched_dir = "above"
                    except ValueError as exc:
                        logger.debug("TriggerAction invalid above invalidation float: %s", exc)

                if matched_price and matched_dir:
                    if matched_dir == "above" and current_price > matched_price:
                        invalidation_triggered = True
                        trigger_desc = (
                            f"Price ({current_price:.5f}) above text-parsed level {matched_price} [text fallback]"
                        )
                    elif matched_dir == "below" and current_price < matched_price:
                        invalidation_triggered = True
                        trigger_desc = (
                            f"Price ({current_price:.5f}) below text-parsed level {matched_price} [text fallback]"
                        )
                else:
                    logger.debug(
                        f"[InvalidationMonitor] Cannot parse invalidation for {pos.symbol}: "
                        f"no structured fields or direction mismatch in text parsing."
                    )

            if not invalidation_triggered:
                continue

            alert_key = f"invalidation_alerted_{pos.id}"
            last_alert_val = await store.get_system_config_value(key=alert_key, tx=session)
            now_str = datetime.now(timezone.utc).isoformat()

            should_alert = True
            if last_alert_val:
                try:
                    last_time = datetime.fromisoformat(last_alert_val)
                    if last_time.tzinfo is None:
                        last_time = last_time.replace(tzinfo=timezone.utc)
                    if (datetime.now(timezone.utc) - last_time).total_seconds() < 14400:
                        should_alert = False
                except Exception as dt_err:
                    logger.debug(f"Failed to parse last_alert timestamp: {dt_err}")

            if should_alert:
                alert_msg = (
                    f"[PERINGATAN] <b>Invalidation Alert — {pos.symbol}</b>\n\n"
                    f"Position: {pos.direction.upper()} {pos.volume}L @ {pos.entry_price} | ticket={pos.mt5_ticket}\n\n"
                    f"Condition Triggered: {trigger_desc}\n"
                    f"Original invalidation: <i>{(analysis.invalidation or 'N/A')[:150]}</i>\n\n"
                    f"Consider closing position manually."
                )
                await store.upsert_system_config(key=alert_key, value=now_str, tx=session, commit=True)

                try:
                    from monika.core.container import resolve_port

                    await resolve_port("notification_port", NotificationPort).send_warning(alert_msg)
                    logger.warning(f"Invalidation alert sent for {pos.symbol} position {pos.id}")
                except Exception as e:
                    logger.error(f"Failed to send invalidation alert (state saved, no resend): {e}")

            auto_close_enabled = checker.settings.get("trading", {}).get("position_review", {}).get(
                "auto_close_on_invalidation", False
            ) or checker.settings.get("trading", {}).get("trigger_checker", {}).get("auto_close_on_invalidation", False)
            if checker._execution_service and auto_close_enabled:
                logger.warning(
                    f"Auto-closing position {pos.mt5_ticket} due to invalidation (auto_close_on_invalidation=True)."
                )
                try:
                    await checker._execution_service.close_position_by_ticket(
                        ticket=pos.mt5_ticket,
                        requested_by="TriggerChecker",
                        reason=f"Invalidation hit: {trigger_desc}",
                    )
                except Exception as close_err:
                    logger.error(f"Failed to auto-close {pos.symbol} ticket {pos.mt5_ticket}: {close_err}")
            elif not auto_close_enabled:
                logger.info(
                    f"Position {pos.mt5_ticket} invalidation triggered but auto-close is disabled in settings. Notification sent."
                )

            alerts.append(
                {
                    "symbol": pos.symbol,
                    "ticket": pos.mt5_ticket,
                    "trigger_desc": trigger_desc,
                    "invalidation_text": analysis.invalidation,
                }
            )

    return alerts


async def handle_force_close(checker: Any, trigger: Any) -> bool:
    """Execute time-based force close and return True only when broker and paper state are closed."""
    from monika.application.scheduler import trigger_checker as _tc
    from monika.domain.market.instrument_identity import symbol_query_aliases
    from monika.domain.risk.position_math import validated_stop_distance

    now_utc = _tc.clock.now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    store = _tc._trigger_store()
    async with _tc.get_session() as session:
        open_positions: list[Any] = await store.list_open_positions(
            analysis_id=trigger.asset_analysis_id,
            status="open",
            tx=session,
        )
        open_papers: list[Any] = (
            await store.list_paper_trades_for_analysis(
                analysis_id=int(trigger.asset_analysis_id),
                status="open",
                tx=session,
            )
            if trigger.asset_analysis_id is not None
            else []
        )

        if not open_positions and not open_papers:
            return True

        closed_paper_analysis_ids: set[int] = set()
        for pos in open_positions:
            is_paper_pos = bool(getattr(pos, "is_paper", False))
            if pos.mt5_ticket:
                if not checker._execution_service:
                    if not is_paper_pos:
                        return False
                else:
                    try:
                        close_res = await checker._execution_service.close_position_by_ticket(
                            pos.mt5_ticket,
                            requested_by="edge_time_exit",
                            reason="max_hold_minutes reached",
                        )
                        if isinstance(close_res, dict) and close_res.get("success") is False:
                            logger.warning(
                                f"[TriggerChecker] force_close unsuccessful for {pos.symbol} "
                                f"ticket={pos.mt5_ticket}: {close_res.get('error')}"
                            )
                            return False
                        ana_id = getattr(pos, "analysis_id", None)
                        if (
                            is_paper_pos
                            and isinstance(close_res, dict)
                            and close_res.get("paper_record_id") is not None
                            and isinstance(ana_id, int)
                            and not isinstance(ana_id, bool)
                        ):
                            closed_paper_analysis_ids.add(int(ana_id))
                        logger.info(
                            f"[TriggerChecker] Force-closed {pos.symbol} ticket={pos.mt5_ticket} (edge max-hold)"
                        )
                    except Exception as e:
                        logger.error(f"[TriggerChecker] force_close failed for ticket {pos.mt5_ticket}: {e}")
                        return False
            elif not is_paper_pos and not checker._execution_service:
                return False

            if is_paper_pos:
                pos.status = "closed"
                pos.closed_at = now_utc

        closed_papers_by_aid: dict[int, Any] = {}
        for pt in open_papers:
            if pt.analysis_id is not None and int(pt.analysis_id) in closed_paper_analysis_ids:
                continue
            exit_px = None
            sym_aliases = symbol_query_aliases(pt.symbol)
            for tf in ("M15", "H1", "H4", "D1"):
                bar: Any = await store.get_latest_price_bar(
                    symbols=sym_aliases,
                    timeframes=[tf],
                    before_or_at=now_utc,
                    tx=session,
                )
                if bar and getattr(bar, "close", None):
                    exit_px = float(bar.close)
                    break

            init_sl = pt.initial_stop_loss if pt.initial_stop_loss is not None else pt.stop_loss
            sl_dist = validated_stop_distance(pt.direction, pt.entry_price, init_sl)
            risk_pct = pt.initial_risk_pct if pt.initial_risk_pct is not None else pt.risk_pct
            if exit_px is not None and sl_dist and risk_pct and float(risk_pct) > 0:
                move = exit_px - float(pt.entry_price) if pt.direction == "buy" else float(pt.entry_price) - exit_px
                pt.pnl_pct = round((move / sl_dist) * float(risk_pct), 4)
                pt.accounting_status = "ok"
            else:
                pt.pnl_pct = None
                pt.accounting_status = "invalid_exit_price" if exit_px is None else "invalid_initial_stop"
            pt.status = "closed"
            pt.closed_at = now_utc
            pt.exit_price = exit_px
            pt.exit_reason = "edge_max_hold"
            if pt.analysis_id is not None:
                closed_papers_by_aid[int(pt.analysis_id)] = pt
            logger.info(f"[TriggerChecker] Force-closed PaperTradeRecord #{pt.id} ({pt.symbol})")

        from monika.core.config.settings import get_paper_trading_config
        from monika.domain.risk.position_math import compute_paper_position_pnl_usd
        from monika.domain.risk.position_sizing import get_instrument_spec

        init_bal = float(
            get_paper_trading_config(getattr(checker, "settings", None) or {}).get("initial_balance", 10000.0)
        )
        for pos in open_positions:
            if not getattr(pos, "is_paper", False):
                continue
            linked_pt = (
                closed_papers_by_aid.get(int(pos.analysis_id))
                if getattr(pos, "analysis_id", None) is not None
                else None
            )
            pos_exit_px = getattr(linked_pt, "exit_price", None) if linked_pt is not None else None
            if pos_exit_px is None:
                for tf in ("M15", "H1", "H4", "D1"):
                    bar_p: Any = await store.get_latest_price_bar(
                        symbols=symbol_query_aliases(pos.symbol),
                        timeframes=[tf],
                        before_or_at=now_utc,
                        tx=session,
                    )
                    if bar_p and getattr(bar_p, "close", None):
                        pos_exit_px = float(bar_p.close)
                        break
            spec = get_instrument_spec(pos.symbol)
            usd_pnl = compute_paper_position_pnl_usd(
                direction=getattr(pos, "direction", "buy"),
                entry_price=getattr(pos, "entry_price", None),
                exit_price=pos_exit_px,
                volume=getattr(pos, "volume", None),
                pip_size=spec.pip_size if spec else None,
                pip_value_per_lot=spec.pip_value_per_lot if spec else None,
                pnl_pct=getattr(linked_pt, "pnl_pct", None) if linked_pt is not None else None,
                initial_balance=init_bal,
            )
            if pos_exit_px is not None and hasattr(pos, "exit_price"):
                pos.exit_price = float(pos_exit_px)
            if hasattr(pos, "exit_reason"):
                pos.exit_reason = "edge_max_hold"
            if usd_pnl is not None:
                pos.pnl = usd_pnl
                if hasattr(pos, "accounting_status"):
                    pos.accounting_status = "ok"
            elif hasattr(pos, "accounting_status"):
                pos.accounting_status = "invalid_exit_price" if pos_exit_px is None else "unreconciled_missing_deal"

        await _tc.safe_commit(session, label="force_close_positions")
        return True


async def handle_cancel_pending_order(checker: Any, trigger: Any) -> bool:
    """Batalkan pending live order atau pending paper trade yang telah melewati TTL."""
    from monika.application.scheduler import trigger_checker as _tc

    all_cancelled = True
    store = _tc._trigger_store()
    async with _tc.get_session() as session:
        pending_pos: list[Any] = await store.list_open_positions(
            analysis_id=trigger.asset_analysis_id,
            status="pending",
            tx=session,
        )
        for p in pending_pos:
            broker_cancelled = True
            if p.mt5_ticket and not getattr(p, "is_paper", False):
                broker_cancelled = False
                if checker._execution_service:
                    try:
                        adapter = (
                            getattr(checker._execution_service, "broker_adapter", None)
                            or getattr(checker._execution_service, "_broker", None)
                            or getattr(checker._execution_service, "broker", None)
                        )
                        if adapter and hasattr(adapter, "cancel_order"):
                            res = await adapter.cancel_order(p.mt5_ticket)
                            broker_cancelled = bool(res.get("success", False) if isinstance(res, dict) else res)
                    except Exception as e:
                        logger.error(f"[TriggerChecker] Failed to cancel broker order {p.mt5_ticket}: {e}")
                        broker_cancelled = False
            if broker_cancelled:
                p.status = "cancelled"
                p.closed_at = _tc.clock.now()
            else:
                all_cancelled = False

        pending_paper: list[Any] = (
            await store.list_paper_trades_for_analysis(
                analysis_id=int(trigger.asset_analysis_id),
                status="pending",
                tx=session,
            )
            if trigger.asset_analysis_id is not None
            else []
        )
        for pt in pending_paper:
            pt.status = "cancelled"
            pt.exit_reason = "Cancelled: TTL expired"
            pt.closed_at = _tc.clock.now()

        await _tc.safe_commit(session, label="cancel_pending_ttl")
        if all_cancelled:
            logger.info(
                f"[TriggerChecker] Cancelled pending orders for analysis_id={trigger.asset_analysis_id} (TTL expired)"
            )
        else:
            logger.warning(
                f"[TriggerChecker] Some pending orders could not be cancelled for analysis_id={trigger.asset_analysis_id}"
            )
        return all_cancelled


async def fire_trigger(session: Any, trigger: Any) -> Optional[str]:
    """Update status menjadi 'fired' & log ke activity_log."""
    from monika.application.scheduler import trigger_checker as _tc

    now = datetime.now(timezone.utc)
    store = _tc._trigger_store()

    await store.update_trigger_status(trigger_id=trigger.id, status="fired", fired_at=now, tx=session)

    analysis: Any = (
        await store.get_asset_analysis_by_id(analysis_id=int(trigger.asset_analysis_id), tx=session)
        if trigger.asset_analysis_id
        else None
    )
    symbol = analysis.symbol if analysis else None
    if not symbol:
        try:
            cond_dict = json.loads(trigger.condition_json) if trigger.condition_json else {}
            symbol = cond_dict.get("symbol")
        except Exception as exc:
            logger.debug("TriggerAction condition_json parse skipped: %s", exc)

    condition = {}
    try:
        condition = json.loads(trigger.condition_json) if trigger.condition_json else {}
    except Exception as json_err:
        logger.debug(f"Failed to parse trigger {trigger.id} condition_json for activity log: {json_err}")

    await store.log_activity(
        category="trading",
        description=(
            f"Trigger FIRED: id={trigger.id} type={trigger.trigger_type} "
            f"symbol={symbol} condition={json.dumps(condition)[:200]}"
        ),
        related_id=trigger.id,
        actor="trigger_checker",
        tx=session,
    )
    await _tc.safe_commit(session, label="fire_trigger")
    logger.info(f"Trigger {trigger.id} fired: {trigger.trigger_type} for {symbol}")
    return symbol
