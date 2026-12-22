# ==============================================================================
# File: application/execution/service/executors/tranche_executor.py
# ==============================================================================

"""
Tranche Order Execution Mixin.
Handles splitting orders into sequential or multi-target sub-legs (e.g. TP1/TP2 scaling).
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import math
import random
import uuid
from typing import Any, Dict, Optional, Tuple

import monika.core.primitives.clock as clock
from monika.core.container import resolve_port
from monika.application.execution.effect_gate import AbortRequested
from monika.application.execution.service.base import _ExecutionServiceBase
from monika.domain.entities.order_status import OrderStatus
from monika.domain.execution.order_creator import OrderCreator
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort
from monika.domain.risk.position_sizing import PositionSizer, get_instrument_spec

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")


class TrancheOrderComponent(_ExecutionServiceBase):
    """Mixin providing multi-target tranche order scaling."""

    async def execute_tranche_order(
        self,
        session: object,
        analysis: Any,
        tranche_ratios: Tuple[float, float] = (0.5, 0.5),
        account_equity: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Execute an AssetAnalysis as a multi-leg tranche order (SOTA scale-out):
        - Leg 1: e.g. 50% lot targeting TP1 (partial scale-out profit locking).
        - Leg 2: e.g. 50% lot runner targeting TP2 or trailing ATR stop.
        Both positions are tagged with pair_group_id 'tranche_<uuid>' so
        PositionGuardian automatically moves Leg 2 SL to Breakeven when Leg 1 hits TP.
        """
        from monika.application.execution.service.order_executor import (
            AgentNotifier,
            mark_analysis_executed,
        )
        from monika.application.execution.service.submission_gateway import OrderSubmissionGateway

        start = clock.now()
        symbol = analysis.symbol
        decision = (analysis.decision or "").lower()

        if decision not in ("buy", "sell"):
            return {"success": False, "reason": f"Decision '{decision}' is not tradeable"}

        estop_err = OrderSubmissionGateway.check_estop()
        if estop_err:
            return {"success": False, "reason": f"ESTOP active: {estop_err}"}

        # Calculate sizing
        entry_price = float(
            getattr(analysis, "current_price", None)
            or analysis.entry_price
            or getattr(analysis, "price_at_analysis", None)
            or 0.0
        )
        sl_price = float(analysis.stop_loss or 0.0)
        tp_price = float(analysis.take_profit or 0.0)
        if (
            not math.isfinite(entry_price)
            or entry_price <= 0
            or not math.isfinite(sl_price)
            or sl_price <= 0
            or not math.isfinite(tp_price)
            or tp_price <= 0
        ):
            return {
                "success": False,
                "reason": "Tranche order requires valid positive entry_price, stop_loss, and take_profit",
            }

        if account_equity is None and self.dry_run:
            from monika.core.config.trading_mode import resolve_trading_mode

            account_equity = float(resolve_trading_mode(self.settings).initial_balance)

        sizing = await self.sizer.calculate_with_session(
            session=session,
            symbol=symbol,
            direction=decision,
            entry_price=entry_price,
            stop_loss=sl_price,
            take_profit=tp_price,
            account_equity=account_equity,
            is_paper=bool(self.dry_run),
        )

        if not sizing or not sizing.is_valid:
            reasons = sizing.rejection_reasons if sizing else ["Position sizing calculation failed"]
            return {"success": False, "reason": f"Sizing rejected: {reasons}"}

        total_lots = float(sizing.recommended_lots)
        ratio_1, ratio_2 = tranche_ratios
        spec = get_instrument_spec(symbol, getattr(self, "mt5_client", None))
        if spec is None:
            return {"success": False, "reason": f"Unknown instrument specification for {symbol} (fail-closed)"}
        lot_step = float(spec.lot_step or 0.01)
        min_lot = float(spec.min_lot or 0.01)

        lots_1 = PositionSizer._round_lots(total_lots * ratio_1, lot_step)
        lots_2 = PositionSizer._round_lots(total_lots - lots_1, lot_step)

        # Ensure minimum lot per tranche
        if lots_1 < min_lot or lots_2 < min_lot:
            logger.info(
                f"Total lots {total_lots} too small for tranche split ({lots_1}/{lots_2}) with min_lot {min_lot}. Falling back to single order."
            )
            single_res = await self._execute_analysis_internal(session, analysis, account_equity)
            return {"success": single_res.executed, "single_execution": True, "result": single_res}

        guard = getattr(self, "idempotency_guard", None)
        acq_idem, idem_key, idem_err = await OrderSubmissionGateway.acquire_idempotency(
            guard,
            symbol=symbol,
            direction=decision,
            entry_price=entry_price,
            analysis_id=analysis.id,
        )
        if not acq_idem:
            return {"success": False, "reason": f"Idempotency blocked: {idem_err}"}

        group_id = uuid.uuid4().hex[:12]
        tranche_group_id = f"tranche_{group_id}"

        async with OrderSubmissionGateway.acquire_symbol_locks(
            session, [symbol], idem_guard=guard, idem_key=idem_key, include_portfolio_lock=True
        ) as is_locked:
            if not is_locked:
                return {"success": False, "reason": "Concurrent execution locked by another process/worker."}

            # Check RiskGate INSIDE lock via single evaluate_proposal entry
            from monika.application.execution.service.executors._preplanned_order_helpers import (
                evaluate_sizing_via_proposal,
            )

            verdict = await evaluate_sizing_via_proposal(
                self.gate,
                session=session,
                symbol=symbol,
                direction=decision,
                sizing=sizing,
                account_equity=account_equity,
                analysis=analysis,
                pair_group_id=tranche_group_id,
                is_paper=bool(self.dry_run),
            )
            if not verdict.approved:
                return {"success": False, "reason": f"Risk gate rejected: {verdict.rejection_reasons}"}

            # Calculate Leg 2 TP (TP2 runner target: 1.5x R or custom tp_2)
            spec_digits = int(getattr(spec, "digits", 5) or 5)
            tp_2 = getattr(analysis, "take_profit_2", None)
            if not tp_2:
                r_dist = abs(tp_price - entry_price)
                if decision == "buy":
                    tp_2 = round(entry_price + (r_dist * 1.5), spec_digits)
                else:
                    tp_2 = round(entry_price - (r_dist * 1.5), spec_digits)
            if not math.isfinite(float(tp_2)) or float(tp_2) <= 0:
                return {"success": False, "reason": f"Invalid computed TP2 ({tp_2}) for tranche order (fail-closed)"}

            max_spread_mult = self.settings.get("execution", {}).get("max_spread_multiplier", {}).get(symbol, 10.0)

            order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)

            async def _submit_tranche_leg(
                leg_num: int, lots: float, tp: Optional[float], comment_tag: str
            ) -> Tuple[Optional[Any], dict]:
                order = OrderCreator.create_order(
                    symbol=symbol,
                    order_type="MARKET",
                    direction=decision,
                    requested_price=float(entry_price),
                    requested_volume=float(lots),
                    analysis_id=analysis.id,
                    is_paper=self.dry_run,
                )
                order.replay_policy = "never"
                order_store.add_record(order, tx=session)
                await self._transition_order_state(
                    session, order, OrderStatus.PENDING_SUBMIT, reason=f"Tranche leg {leg_num} initialized"
                )
                await self._transition_order_state(
                    session,
                    order,
                    OrderStatus.INTENT_COMMITTED,
                    reason=f"Order intent committed for tranche leg {leg_num}",
                    details={"analysis_id": analysis.id, "group_id": tranche_group_id},
                )
                await order_store.flush_tx(tx=session)
                await self._transition_order_state(
                    session,
                    order,
                    OrderStatus.SUBMITTED,
                    reason=f"Submitting tranche leg {leg_num} to broker adapter",
                    details={"analysis_id": analysis.id, "group_id": tranche_group_id},
                )
                await order_store.flush_tx(tx=session)
                commit_intent_fn = getattr(order_store, "commit_sqlite_intent_if_durable", None)
                if callable(commit_intent_fn):
                    import inspect as _inspect

                    ci_res = commit_intent_fn(tx=session)
                    if _inspect.isawaitable(ci_res):
                        await ci_res

                adapter = getattr(self, "broker_adapter", None)
                effect_gate = getattr(self, "effect_gate", None)

                from monika.core.security.device_tokens import (
                    format_node_order_comment,
                    get_or_create_node_identity,
                )

                tranche_comment = format_node_order_comment(
                    get_or_create_node_identity().node_tag,
                    f"TRANCHE:{group_id[:6]}:{comment_tag}",
                )
                try:
                    if adapter is not None:
                        if effect_gate is None:
                            return order, {"success": False, "error": "EffectGate unavailable (fail-closed)"}
                        async with asyncio.timeout(10.0):
                            res = await effect_gate.admit(
                                lambda: adapter.submit_order(
                                    order=order,
                                    sl=sl_price,
                                    tp=tp,
                                    comment=tranche_comment,
                                    max_spread_multiplier=max_spread_mult,
                                ),
                                context_name=f"tranche_l{leg_num}_{order.client_order_id}_{symbol}",
                            )
                    else:
                        if self.dry_run:
                            t = (
                                int(
                                    hashlib.md5(
                                        f"{symbol}_{start.isoformat()}_{random.randint(10000, 99999)}_{comment_tag}".encode()
                                    ).hexdigest(),
                                    16,
                                )
                                % 9000000
                                + 1000000
                            )
                            res = {"success": True, "ticket": t, "price": entry_price, "error": None}
                        else:
                            if effect_gate is not None:
                                res = await OrderSubmissionGateway.admit_broker_effect(
                                    effect_gate,
                                    lambda: self.mt5.place_order(
                                        symbol=symbol,
                                        order_type=decision,
                                        volume=lots,
                                        price=None,
                                        sl=sl_price,
                                        tp=tp,
                                        comment=tranche_comment,
                                    ),
                                    context_name=f"tranche_l{leg_num}_{order.client_order_id}_{symbol}",
                                )
                            else:
                                raise AbortRequested("EffectGate is not initialized — failing closed")
                except Exception as submit_err:
                    logger.error(f"Tranche leg {leg_num} submission failed: {submit_err}")
                    res = {"success": False, "error": str(submit_err)}

                if inspect.isawaitable(res):
                    res = await res

                if res.get("success"):
                    await self._transition_order_state(
                        session,
                        order,
                        OrderStatus.FILLED,
                        reason=f"Tranche leg {leg_num} filled",
                        ticket=res.get("ticket"),
                        executed_price=res.get("price") or entry_price,
                        filled_volume=lots,
                    )
                else:
                    await self._transition_order_state(
                        session, order, OrderStatus.REJECTED, reason=f"Tranche leg {leg_num} failed: {res.get('error')}"
                    )
                return order, res

            # Submit Leg 1 & Leg 2 (guarded by outer canonical symbol lock)
            order_leg1, res_leg1 = await _submit_tranche_leg(1, lots_1, tp_price, "L1")
            if not res_leg1.get("success"):
                await order_store.commit_tx(tx=session)
                if OrderSubmissionGateway.is_ambiguous_result(res_leg1):
                    await OrderSubmissionGateway.mark_idempotency_ambiguous(
                        guard, idem_key, str(res_leg1.get("error") or "Ambiguous tranche LEG1 outcome")
                    )
                else:
                    await OrderSubmissionGateway.mark_idempotency_failed(
                        guard, idem_key, str(res_leg1.get("error") or "Leg 1 order failed")
                    )
                return {"success": False, "reason": f"Leg 1 order failed: {res_leg1.get('error')}"}

            order_leg2, res_leg2 = await _submit_tranche_leg(2, lots_2, tp_2, "L2")
            if not res_leg2.get("success"):
                logger.error(
                    f"Leg 2 order failed ({res_leg2.get('error')}). Rolling back Leg 1 ticket {res_leg1.get('ticket')}"
                )

                rollback_ok = False
                close_err = None
                if self.dry_run:
                    rollback_ok = True
                elif res_leg1.get("ticket"):
                    try:
                        adapter = getattr(self, "broker_adapter", None)
                        if adapter and hasattr(adapter, "close_position"):
                            async with asyncio.timeout(10.0):
                                close_res = await adapter.close_position(res_leg1["ticket"])
                        elif self.mt5:
                            close_res = await self.mt5.close_position(res_leg1["ticket"])
                        else:
                            close_res = {"success": False, "error": "No broker adapter available for rollback"}
                        rollback_ok = bool(close_res and close_res.get("success"))
                        if not rollback_ok:
                            close_err = close_res.get("error") if close_res else "Close position failed"
                    except Exception as ex:
                        close_err = str(ex)
                        rollback_ok = False

                if not rollback_ok:
                    err_msg = close_err or "Unknown error closing Leg 1"
                    logger.critical(
                        f"EMERGENCY: Could not close orphan Leg 1 {symbol} ticket={res_leg1.get('ticket')}! Error: {err_msg}"
                    )
                    try:
                        await AgentNotifier().send_critical(
                            f"[DARURAT] ORPHAN TRANCHE EMERGENCY: {symbol} ticket={res_leg1.get('ticket')} rollback failed ({err_msg})!"
                        )
                    except Exception as notif_err:
                        logger.error(f"Failed to send orphan alert: {notif_err}")

                    analysis.execution_status = "orphan_emergency"
                    analysis.execution_notes = (
                        f"Leg 2 failed ({res_leg2.get('error')}). Leg 1 rollback FAILED: {err_msg}"
                    )

                    from copy import copy

                    sizing_1 = copy(sizing)
                    sizing_1.recommended_lots = lots_1
                    try:
                        await self._save_position(
                            session=session,
                            analysis=analysis,
                            sizing=sizing_1,
                            mt5_result=res_leg1,
                            pair_group_id=tranche_group_id,
                            auto_commit=False,
                            order_id=order_leg1.id if order_leg1 else None,
                        )
                        order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
                        await order_store.mark_position_orphan_by_ticket(
                            int(res_leg1["ticket"]),
                            is_paper=bool(self.dry_run),
                            tx=session,
                        )
                        await order_store.commit_tx(tx=session)
                    except Exception as save_orphan_err:
                        logger.error(f"Failed to persist orphan record: {save_orphan_err}")

                    return {"success": False, "reason": f"Leg 2 order failed and Leg 1 rollback failed: {err_msg}"}
                else:
                    analysis.execution_status = "rolled_back"
                    analysis.execution_notes = (
                        f"Leg 2 order failed ({res_leg2.get('error')}). Leg 1 rolled back successfully."
                    )
                    await order_store.commit_tx(tx=session)
                    await OrderSubmissionGateway.mark_idempotency_failed(
                        guard, idem_key, f"Leg 2 order failed: {res_leg2.get('error')}"
                    )
                    return {"success": False, "reason": f"Leg 2 order failed: {res_leg2.get('error')}"}

            # Save both positions to DB with pair_group_id safely wrapped
            order_leg1_id = getattr(order_leg1, "id", None) if order_leg1 is not None else None
            order_leg2_id = getattr(order_leg2, "id", None) if order_leg2 is not None else None
            try:
                from copy import deepcopy
                from types import SimpleNamespace

                sizing_1 = deepcopy(sizing)
                sizing_1.recommended_lots = lots_1
                sizing_2 = deepcopy(sizing)
                sizing_2.recommended_lots = lots_2

                await self._save_position(
                    session=session,
                    analysis=analysis,
                    sizing=sizing_1,
                    mt5_result=res_leg1,
                    pair_group_id=tranche_group_id,
                    auto_commit=False,
                    order_id=order_leg1.id if order_leg1 else None,
                )

                try:
                    analysis_leg2 = deepcopy(analysis)
                except Exception:
                    raw_meta = getattr(analysis, "_trade_meta", None)
                    analysis_leg2 = SimpleNamespace(
                        id=getattr(analysis, "id", None),
                        symbol=getattr(analysis, "symbol", symbol),
                        decision=getattr(analysis, "decision", decision),
                        stop_loss=getattr(analysis, "stop_loss", None),
                        take_profit=tp_2,
                        source_strategy_id=getattr(analysis, "source_strategy_id", None),
                        decision_source=getattr(analysis, "decision_source", None),
                        _trailing_override_json=getattr(analysis, "_trailing_override_json", None),
                        _trade_meta=deepcopy(raw_meta) if isinstance(raw_meta, dict) else None,
                    )
                analysis_leg2.take_profit = tp_2

                await self._save_position(
                    session=session,
                    analysis=analysis_leg2,
                    sizing=sizing_2,
                    mt5_result=res_leg2,
                    pair_group_id=tranche_group_id,
                    auto_commit=False,
                    order_id=order_leg2.id if order_leg2 else None,
                )

                await order_store.commit_tx(tx=session)
            except Exception as db_save_err:
                return await self._rollback_tranche_after_db_failure(
                    session=session,
                    order_store=order_store,
                    db_save_err=db_save_err,
                    legs=(("L1", order_leg1_id, res_leg1), ("L2", order_leg2_id, res_leg2)),
                )

            mark_analysis_executed(analysis.id, bool(getattr(self, "dry_run", True)))
            await OrderSubmissionGateway.mark_idempotency_completed(guard, idem_key, ticket=res_leg1.get("ticket"))

            logger.info(
                f"[OK] Multi-leg Tranche executed: {symbol} {decision.upper()} "
                f"L1={lots_1}L @ TP {tp_price}, L2={lots_2}L @ TP {tp_2} "
                f"[group={tranche_group_id}]"
            )

            return {
                "success": True,
                "tranche_group_id": tranche_group_id,
                "tickets": [res_leg1.get("ticket"), res_leg2.get("ticket")],
                "lots": [lots_1, lots_2],
                "tps": [tp_price, tp_2],
            }

    async def _rollback_tranche_after_db_failure(
        self,
        *,
        session: object,
        order_store: ExecutionOrderStorePort,
        db_save_err: Exception,
        legs: tuple[tuple[str, object, dict[str, Any]], ...],
    ) -> dict[str, Any]:
        """Roll back live tranche legs after DB persistence failure and cancel closed SUBMITTED orders."""
        logger.critical(f"Failed to persist tranche positions to DB: {db_save_err}", exc_info=True)
        await order_store.rollback_tx(tx=session)
        adapter = getattr(self, "broker_adapter", None)
        for leg_label, leg_order_id, leg_res in legs:
            ticket = leg_res.get("ticket")
            close_ok = bool(self.dry_run)
            if not self.dry_run and ticket:
                try:
                    if adapter and hasattr(adapter, "close_position"):
                        close_res = await adapter.close_position(int(ticket))
                    elif self.mt5:
                        close_res = await self.mt5.close_position(int(ticket))
                    else:
                        close_res = {"success": False, "error": "No broker adapter available"}
                    close_ok = bool(close_res and close_res.get("success"))
                    if not close_ok:
                        logger.critical(
                            "EMERGENCY: Rollback close for %s ticket=%s returned failure: %s",
                            leg_label,
                            ticket,
                            close_res,
                        )
                except Exception as rb_err:
                    logger.critical(
                        "EMERGENCY: Failed to rollback %s ticket=%s after DB save failure: %s",
                        leg_label,
                        ticket,
                        rb_err,
                    )
            if close_ok and leg_order_id is not None:
                try:
                    order_row = await order_store.get_order_by_id(leg_order_id, tx=session)
                    if order_row is not None and getattr(order_row, "status", None) == OrderStatus.SUBMITTED:
                        await self._transition_order_state(
                            session,
                            order_row,
                            OrderStatus.CANCELLED,
                            reason=f"Tranche {leg_label} rolled back after DB save failure: {db_save_err}",
                        )
                        await order_store.commit_tx(tx=session)
                except Exception as cancel_err:
                    logger.critical(
                        "Failed to cancel rolled-back %s order_id=%s: %s",
                        leg_label,
                        leg_order_id,
                        cancel_err,
                    )
                    await order_store.rollback_tx(tx=session)
        return {"success": False, "reason": f"Database save failed: {db_save_err}"}


TrancheOrderMixin = TrancheOrderComponent
