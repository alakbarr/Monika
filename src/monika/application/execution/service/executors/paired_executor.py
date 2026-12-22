# ==============================================================================
# File: application/execution/service/executors/paired_executor.py
# ==============================================================================

"""
Paired & Hedged Execution Mixin.
Handles simultaneous two-legged market and spread hedged orders with atomic rollback.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Any, Optional

from monika.core.container import resolve_port
from monika.application.execution.effect_gate import AbortRequested
from monika.application.execution.service.base import _ExecutionServiceBase
from monika.application.execution.service.executors._preplanned_order_helpers import evaluate_sizing_via_proposal
from monika.application.execution.service.submission_gateway import OrderSubmissionGateway
from monika.domain.entities.order_status import OrderStatus
from monika.domain.execution.order_creator import OrderCreator
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")


class PairedOrderComponent(_ExecutionServiceBase):
    """Mixin providing paired two-leg analysis and spread hedging execution."""

    async def execute_paired_analyses(
        self,
        session: object,
        primary: Any,
        hedge: Any,
        pair_group_id: str,
        account_equity: Optional[float] = None,
    ) -> dict:
        """Execute a paired stat-arb trade. Both legs must fill or neither does."""
        from monika.application.execution.service.order_executor import (
            AgentNotifier,
            mark_analysis_executed,
        )

        logger.info(
            f"Paired execution: {primary.symbol} {primary.decision} + "
            f"{hedge.symbol} {hedge.decision} [group={pair_group_id[:8]}]"
        )

        estop_err = OrderSubmissionGateway.check_estop()
        if estop_err:
            logger.error("Paired execution aborted: %s", estop_err)
            return {"success": False, "reason": f"ESTOP active: {estop_err}"}

        # Phase 1: Size with notional-weighted lots for proper spread hedge
        # Step 1: Size primary leg at full risk (the "anchor" leg; skip live broker equity in dry_run)
        equity = account_equity if account_equity is not None else (None if self.dry_run else await self._get_equity())
        if equity is None or not math.isfinite(float(equity)) or float(equity) <= 0:
            if not self.dry_run:
                logger.error("Paired execution aborted: broker account equity unavailable in live mode")
                return {"success": False, "reason": "Live trading requires verified broker account equity (> 0)"}
            from monika.core.config.trading_mode import resolve_trading_mode

            mode = resolve_trading_mode(self.settings)
            if mode.explicit_initial_balance is None:
                return {"success": False, "reason": "Paper trading requires positive initial_balance or account_equity"}
            equity = float(mode.explicit_initial_balance)

        guard = getattr(self, "idempotency_guard", None)
        acq_idem, idem_key, idem_err = await OrderSubmissionGateway.acquire_idempotency(
            guard,
            symbol=primary.symbol,
            direction=primary.decision,
            analysis_id=primary.id,
        )
        if not acq_idem:
            return {"success": False, "reason": f"Idempotency blocked for primary: {idem_err}"}

        spread_risk = self.settings.get("trading", {}).get("risk", {}).get("risk_percent_per_trade", 1.0)
        async with OrderSubmissionGateway.acquire_symbol_locks(
            session, [primary.symbol, hedge.symbol], idem_guard=guard, idem_key=idem_key, include_portfolio_lock=True
        ) as is_locked:
            if not is_locked:
                return {"success": False, "reason": "Concurrent execution locked by another process/worker."}

            # Parse and validate primary entry zone price
            try:
                if isinstance(primary.entry_zone, dict):
                    p_ez = primary.entry_zone
                else:
                    p_ez = json.loads(primary.entry_zone) if primary.entry_zone else {}
                p_price = float(p_ez.get("price", 0))
                if p_price <= 0:
                    raise ValueError(f"Invalid primary entry price: {p_price}")
            except Exception as e:
                logger.warning(f"Failed to parse primary entry_zone: {e}")
                return {"success": False, "reason": f"Invalid primary entry_zone: {e}"}

            if primary.stop_loss is None or float(primary.stop_loss) <= 0:
                return {"success": False, "reason": "Primary stop_loss missing or <= 0 (fail-closed)"}
            p_sl = float(primary.stop_loss)
            p_tp = float(primary.take_profit) if primary.take_profit is not None else None

            sizing_primary = await self.sizer.calculate_with_session(
                session,
                primary.symbol,
                primary.decision,
                p_price,
                p_sl,
                p_tp,
                equity,
                risk_percent_override=spread_risk,
                is_paper=bool(self.dry_run),
            )

            if not sizing_primary.is_valid:
                return {"success": False, "reason": f"Primary sizing failed: {sizing_primary.rejection_reasons}"}

            # Step 2: Calculate notional-weighted hedge lots
            # Goal: equal USD notional on both legs for market-neutral spread
            primary_info = await self.mt5.get_symbol_info(primary.symbol)
            hedge_info = await self.mt5.get_symbol_info(hedge.symbol)

            if not primary_info or not hedge_info:
                return {"success": False, "reason": "Symbol info unavailable for notional weighting"}

            primary_contract = primary_info.get("contract_size") or primary_info.get("trade_contract_size", 100)
            hedge_contract = hedge_info.get("contract_size") or hedge_info.get("trade_contract_size", 100)
            primary_notional = p_price * primary_contract

            try:
                if isinstance(hedge.entry_zone, dict):
                    h_ez = hedge.entry_zone
                else:
                    h_ez = json.loads(hedge.entry_zone) if hedge.entry_zone else {}
                h_price = float(h_ez.get("price", 0))
                if h_price <= 0:
                    raise ValueError(f"Invalid hedge entry price: {h_price}")
            except Exception as e:
                logger.warning(f"Failed to parse hedge entry_zone: {e}")
                return {"success": False, "reason": f"Invalid hedge entry_zone: {e}"}

            hedge_notional = h_price * hedge_contract

            if hedge_notional <= 0:
                return {"success": False, "reason": "Hedge notional is zero"}

            raw_hedge_lots = sizing_primary.recommended_lots * (primary_notional / hedge_notional)

            # Round DOWN to lot_step using Decimal and reject below volume_min (never round up)
            lot_step_d = max(Decimal(str(hedge_info.get("volume_step") or "0.01")), Decimal("0.001"))
            vol_min_d = max(Decimal(str(hedge_info.get("volume_min") or "0.01")), Decimal("0.001"))
            vol_max_d = max(Decimal(str(hedge_info.get("volume_max") or "100.0")), vol_min_d)
            raw_hedge_d = Decimal(str(raw_hedge_lots))
            rounded_hedge_d = ((raw_hedge_d / lot_step_d).to_integral_value(rounding=ROUND_DOWN) * lot_step_d).quantize(
                lot_step_d, rounding=ROUND_DOWN
            )
            if rounded_hedge_d < vol_min_d:
                return {
                    "success": False,
                    "reason": f"Hedge notional volume {rounded_hedge_d} < broker volume_min {vol_min_d} (fail-closed, never rounds up)",
                }
            hedge_lots = float(min(vol_max_d, rounded_hedge_d))

            if hedge.stop_loss is None or float(hedge.stop_loss) <= 0:
                return {"success": False, "reason": "Hedge stop_loss missing or <= 0 (fail-closed)"}
            h_sl = float(hedge.stop_loss)
            h_tp = float(hedge.take_profit) if hedge.take_profit is not None else None

            # Build a SizingResult for the hedge leg
            sizing_hedge = await self.sizer.calculate_with_session(
                session,
                hedge.symbol,
                hedge.decision,
                h_price,
                h_sl,
                h_tp,
                equity,
                risk_percent_override=spread_risk,
                is_paper=bool(self.dry_run),
            )

            if not sizing_hedge.is_valid:
                return {"success": False, "reason": f"Hedge sizing failed: {sizing_hedge.rejection_reasons}"}

            # Apply notional-weighted lots to hedge sizing and rescale risk fields proportionally
            orig_lots = float(getattr(sizing_hedge, "recommended_lots", 0.0) or 0.0)
            sizing_hedge.recommended_lots = hedge_lots
            if orig_lots > 0:
                scale_factor = hedge_lots / orig_lots
                if hasattr(sizing_hedge, "risk_amount_usd") and sizing_hedge.risk_amount_usd is not None:
                    sizing_hedge.risk_amount_usd = float(sizing_hedge.risk_amount_usd) * scale_factor
                if hasattr(sizing_hedge, "risk_percent") and sizing_hedge.risk_percent is not None:
                    sizing_hedge.risk_percent = float(sizing_hedge.risk_percent) * scale_factor

            verdict_primary = await evaluate_sizing_via_proposal(
                self.gate,
                session=session,
                symbol=primary.symbol,
                direction=primary.decision,
                sizing=sizing_primary,
                account_equity=equity,
                analysis=primary,
                pair_group_id=pair_group_id,
                is_paper=bool(self.dry_run),
            )
            if not verdict_primary.approved:
                return {
                    "success": False,
                    "reason": f"Primary leg risk gate rejected: {verdict_primary.rejection_reasons}",
                }

            verdict_hedge = await evaluate_sizing_via_proposal(
                self.gate,
                session=session,
                symbol=hedge.symbol,
                direction=hedge.decision,
                sizing=sizing_hedge,
                account_equity=equity,
                analysis=hedge,
                pair_group_id=pair_group_id,
                is_paper=bool(self.dry_run),
            )
            if not verdict_hedge.approved:
                return {"success": False, "reason": f"Hedge leg risk gate rejected: {verdict_hedge.rejection_reasons}"}
            logger.info(
                f"Notional weighting: {primary.symbol}={sizing_primary.recommended_lots} lots ({primary_contract}), "
                f"{hedge.symbol}={hedge_lots} lots ({hedge_contract}), ratio={primary_notional / hedge_notional:.3f}"
            )

            # Check max_concurrent_positions (pair counts as 2)
            open_count = await self._count_open_positions(session)
            max_pos = self.settings.get("trading", {}).get("risk", {}).get("max_concurrent_positions", 5)
            if open_count + 2 > max_pos:
                return {"success": False, "reason": f"Max positions ({max_pos}) would be exceeded: {open_count}+2"}

            # Execute primary leg
            order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
            adapter = getattr(self, "broker_adapter", None)
            effect_gate = getattr(self, "effect_gate", None)

            order_primary = OrderCreator.create_order(
                symbol=primary.symbol,
                order_type="market",
                direction=primary.decision,
                requested_price=p_price,
                requested_volume=sizing_primary.recommended_lots,
                analysis_id=primary.id,
                is_paper=self.dry_run,
            )
            order_primary.replay_policy = "never"
            order_store.add_record(order_primary, tx=session)
            await self._transition_order_state(
                session, order_primary, OrderStatus.PENDING_SUBMIT, reason="Paired LEG1 order initialized"
            )
            await self._transition_order_state(
                session,
                order_primary,
                OrderStatus.INTENT_COMMITTED,
                reason="Paired LEG1 order intent committed",
                details={"pair_group_id": pair_group_id, "leg": 1},
            )
            await order_store.flush_tx(tx=session)
            await self._transition_order_state(
                session,
                order_primary,
                OrderStatus.SUBMITTED,
                reason="Submitting paired LEG1 order to broker adapter",
                details={"pair_group_id": pair_group_id, "leg": 1},
            )
            await order_store.flush_tx(tx=session)
            commit_intent_fn = getattr(order_store, "commit_sqlite_intent_if_durable", None)
            if callable(commit_intent_fn):
                import inspect as _inspect

                ci_res = commit_intent_fn(tx=session)
                if _inspect.isawaitable(ci_res):
                    await ci_res

            try:
                if adapter is not None:
                    if effect_gate is None:
                        raise AbortRequested("EffectGate is not initialized — failing closed")
                    from monika.core.security.device_tokens import (
                        format_node_order_comment,
                        get_or_create_node_identity,
                    )

                    leg1_comment = format_node_order_comment(
                        get_or_create_node_identity().node_tag,
                        f"PAIR:{pair_group_id[:8]}:LEG1",
                    )
                    async with asyncio.timeout(10.0):
                        result_primary = await effect_gate.admit(
                            lambda: adapter.submit_order(
                                order=order_primary,
                                sl=primary.stop_loss,
                                tp=primary.take_profit,
                                comment=leg1_comment,
                            ),
                            context_name=f"pair_l1_{order_primary.client_order_id}_{primary.symbol}",
                        )
                else:
                    if self.dry_run:
                        import hashlib
                        import random

                        collision_seed_p = f"{primary.symbol}_{datetime.now(timezone.utc).isoformat()}_{random.randint(10000, 99999)}_LEG1"
                        dry_ticket_p = int(hashlib.md5(collision_seed_p.encode()).hexdigest(), 16) % 9000000 + 1000000
                        logger.info(
                            f"DRY RUN: Would execute paired LEG1 {primary.decision.upper()} {sizing_primary.recommended_lots} lots for {primary.symbol} (mock ticket: {dry_ticket_p})"
                        )
                        result_primary = {"success": True, "ticket": dry_ticket_p, "price": p_price, "error": None}
                    else:
                        from monika.core.security.device_tokens import (
                            format_node_order_comment,
                            get_or_create_node_identity,
                        )

                        leg1_comment = format_node_order_comment(
                            get_or_create_node_identity().node_tag,
                            f"PAIR:{pair_group_id[:8]}:LEG1",
                        )
                        if effect_gate is not None:
                            result_primary = await OrderSubmissionGateway.admit_broker_effect(
                                effect_gate,
                                lambda: self.mt5.place_order(
                                    primary.symbol,
                                    primary.decision,
                                    sizing_primary.recommended_lots,
                                    None,
                                    primary.stop_loss,
                                    primary.take_profit,
                                    comment=leg1_comment,
                                ),
                                context_name=f"pair_l1_{order_primary.client_order_id}_{primary.symbol}",
                            )
                        else:
                            raise AbortRequested("EffectGate is not initialized — failing closed")
            except AbortRequested as abort_err:
                logger.warning(f"[EffectGate] Paired LEG1 blocked for {primary.symbol}: {abort_err}")
                await self._transition_order_state(
                    session,
                    order_primary,
                    OrderStatus.ABORT_REQUESTED,
                    reason=f"Effect gate blocked execution: {abort_err}",
                )
                result_primary = {"success": False, "error": str(abort_err)}

            if not result_primary.get("success"):
                await self._transition_order_state(
                    session,
                    order_primary,
                    OrderStatus.REJECTED,
                    reason=f"Primary leg failed: {result_primary.get('error')}",
                )
                primary.execution_status = "failed"
                primary.execution_notes = f"Primary leg failed: {result_primary.get('error')}"
                await order_store.commit_tx(tx=session)
                if OrderSubmissionGateway.is_ambiguous_result(result_primary):
                    await OrderSubmissionGateway.mark_idempotency_ambiguous(
                        guard, idem_key, str(result_primary.get("error") or "Ambiguous paired LEG1 outcome")
                    )
                else:
                    await OrderSubmissionGateway.mark_idempotency_failed(
                        guard, idem_key, str(result_primary.get("error") or "Paired LEG1 failed")
                    )
                return {"success": False, "reason": primary.execution_notes}
            else:
                await self._transition_order_state(
                    session,
                    order_primary,
                    OrderStatus.FILLED,
                    reason="Primary leg filled successfully",
                    ticket=result_primary.get("ticket"),
                    executed_price=result_primary.get("price"),
                    filled_volume=sizing_primary.recommended_lots,
                )

            # Execute hedge leg
            order_hedge = OrderCreator.create_order(
                symbol=hedge.symbol,
                order_type="market",
                direction=hedge.decision,
                requested_price=h_price,
                requested_volume=sizing_hedge.recommended_lots,
                analysis_id=hedge.id,
                is_paper=self.dry_run,
            )
            order_hedge.replay_policy = "never"
            order_store.add_record(order_hedge, tx=session)
            await self._transition_order_state(
                session, order_hedge, OrderStatus.PENDING_SUBMIT, reason="Paired LEG2 order initialized"
            )
            await self._transition_order_state(
                session,
                order_hedge,
                OrderStatus.INTENT_COMMITTED,
                reason="Paired LEG2 order intent committed",
                details={"pair_group_id": pair_group_id, "leg": 2},
            )
            await order_store.flush_tx(tx=session)
            await self._transition_order_state(
                session,
                order_hedge,
                OrderStatus.SUBMITTED,
                reason="Submitting paired LEG2 order to broker adapter",
                details={"pair_group_id": pair_group_id, "leg": 2},
            )
            await order_store.flush_tx(tx=session)
            commit_intent_fn = getattr(order_store, "commit_sqlite_intent_if_durable", None)
            if callable(commit_intent_fn):
                import inspect as _inspect

                ci_res = commit_intent_fn(tx=session)
                if _inspect.isawaitable(ci_res):
                    await ci_res

            try:
                from monika.core.security.device_tokens import (
                    format_node_order_comment,
                    get_or_create_node_identity,
                )

                leg2_comment = format_node_order_comment(
                    get_or_create_node_identity().node_tag,
                    f"PAIR:{pair_group_id[:8]}:LEG2",
                )
                if adapter is not None:
                    assert effect_gate is not None
                    async with asyncio.timeout(10.0):
                        result_hedge = await effect_gate.admit(
                            lambda: adapter.submit_order(
                                order=order_hedge,
                                sl=hedge.stop_loss,
                                tp=hedge.take_profit,
                                comment=leg2_comment,
                            ),
                            context_name=f"pair_l2_{order_hedge.client_order_id}_{hedge.symbol}",
                        )
                else:
                    if self.dry_run:
                        import hashlib
                        import random

                        collision_seed_h = f"{hedge.symbol}_{datetime.now(timezone.utc).isoformat()}_{random.randint(10000, 99999)}_LEG2"
                        dry_ticket_h = int(hashlib.md5(collision_seed_h.encode()).hexdigest(), 16) % 9000000 + 1000000
                        logger.info(
                            f"DRY RUN: Would execute paired LEG2 {hedge.decision.upper()} {sizing_hedge.recommended_lots} lots for {hedge.symbol} (mock ticket: {dry_ticket_h})"
                        )
                        result_hedge = {"success": True, "ticket": dry_ticket_h, "price": h_price, "error": None}
                    else:
                        if effect_gate is not None:
                            result_hedge = await OrderSubmissionGateway.admit_broker_effect(
                                effect_gate,
                                lambda: self.mt5.place_order(
                                    hedge.symbol,
                                    hedge.decision,
                                    sizing_hedge.recommended_lots,
                                    None,
                                    hedge.stop_loss,
                                    hedge.take_profit,
                                    comment=leg2_comment,
                                ),
                                context_name=f"pair_l2_{order_hedge.client_order_id}_{hedge.symbol}",
                            )
                        else:
                            raise AbortRequested("EffectGate is not initialized — failing closed")
            except AbortRequested as abort_err:
                logger.warning(f"[EffectGate] Paired LEG2 blocked for {hedge.symbol}: {abort_err}")
                await self._transition_order_state(
                    session,
                    order_hedge,
                    OrderStatus.ABORT_REQUESTED,
                    reason=f"Effect gate blocked execution: {abort_err}",
                )
                result_hedge = {"success": False, "error": str(abort_err)}

            if not result_hedge.get("success"):
                await self._transition_order_state(
                    session,
                    order_hedge,
                    OrderStatus.REJECTED,
                    reason=f"Hedge leg failed: {result_hedge.get('error')}",
                )
                # CRITICAL: Rollback primary leg immediately (C-2)
                logger.error(f"Hedge leg failed! Rolling back primary: ticket={result_primary.get('ticket')}")
                if adapter is not None:
                    close_result = await adapter.close_position(result_primary["ticket"])
                elif self.dry_run:
                    close_result = {"success": True, "error": None}
                else:
                    close_result = await self.mt5.close_position(result_primary["ticket"])
                if not close_result or not close_result.get("success"):
                    err_msg = close_result.get("error") if close_result else "No response from MT5"
                    logger.critical(
                        f"EMERGENCY: Could not close orphan primary leg {primary.symbol} ticket={result_primary['ticket']}! Error: {err_msg}"
                    )
                    try:
                        await AgentNotifier().send_critical(
                            f"[DARURAT] ORPHAN TRADE EMERGENCY: {primary.symbol} ticket={result_primary['ticket']} close failed ({err_msg})!"
                        )
                    except Exception as notif_err:
                        logger.error(f"Failed to send orphan trade emergency alert: {notif_err}")
                    primary.execution_status = "orphan_emergency"
                    primary.execution_notes = (
                        f"Hedge failed ({result_hedge.get('error')}). Primary rollback FAILED: {err_msg}"
                    )

                    # Persist to Position table so PositionGuardian can retry closing once MT5 reconnects
                    try:
                        await self._save_position(
                            session=session,
                            analysis=primary,
                            sizing=sizing_primary,
                            mt5_result=result_primary,
                            pair_group_id=pair_group_id,
                            auto_commit=False,
                        )
                        order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
                        await order_store.mark_position_orphan_by_ticket(
                            int(result_primary["ticket"]),
                            is_paper=bool(self.dry_run),
                            tx=session,
                        )
                    except Exception as save_orphan_err:
                        logger.error(f"Failed to persist orphan record: {save_orphan_err}")
                else:
                    primary.execution_status = "rolled_back"
                    primary.execution_notes = (
                        f"Hedge leg failed ({result_hedge.get('error')}). Primary rolled back successfully."
                    )
                hedge.execution_status = "failed"
                hedge.execution_notes = f"Hedge failed: {result_hedge.get('error')}"
                await order_store.commit_tx(tx=session)
                await OrderSubmissionGateway.mark_idempotency_failed(
                    guard, idem_key, f"Hedge leg failed: {result_hedge.get('error')}"
                )
                return {"success": False, "reason": "Hedge leg failed, rollback processed"}
            else:
                await self._transition_order_state(
                    session,
                    order_hedge,
                    OrderStatus.FILLED,
                    reason="Hedge leg filled successfully",
                    ticket=result_hedge.get("ticket"),
                    executed_price=result_hedge.get("price"),
                    filled_volume=sizing_hedge.recommended_lots,
                )

            # Mark executed analysis IDs in mode-isolated dedup cache
            mark_analysis_executed(primary.id, bool(getattr(self, "dry_run", True)))
            mark_analysis_executed(hedge.id, bool(getattr(self, "dry_run", True)))

            # Phase 3: Save both positions with pair_group_id inside lock to prevent race conditions
            try:
                await self._save_position(
                    session, primary, sizing_primary, result_primary, pair_group_id=pair_group_id, auto_commit=False
                )
                await self._save_position(
                    session, hedge, sizing_hedge, result_hedge, pair_group_id=pair_group_id, auto_commit=False
                )
                await order_store.commit_tx(tx=session)

                # Buka record paper trade untuk pelacakan (berlaku untuk dry-run & live)
                try:
                    from monika.application.analytics.paper_tracker import PaperTracker

                    paper_tracker = PaperTracker(self.settings)
                    await paper_tracker.open_paper_trade(session, primary, risk_pct=sizing_primary.risk_percent)
                    await paper_tracker.open_paper_trade(session, hedge, risk_pct=sizing_hedge.risk_percent)
                except Exception as paper_err:
                    logger.debug(f"Paper trade open for pair failed (non-fatal): {paper_err}")
            except Exception as db_err:
                logger.critical(
                    f"DB save failed after paired MT5 orders {result_primary.get('ticket')}/{result_hedge.get('ticket')}: {db_err}. CLOSING orphan paired positions."
                )
                if not self.dry_run:
                    for t in (result_primary.get("ticket"), result_hedge.get("ticket")):
                        if t:
                            try:
                                await self.mt5.close_position(t)
                            except Exception as close_err:
                                await AgentNotifier().send_critical(
                                    f"ORPHAN PAIRED TRADE: ticket={t}. DB commit and close both failed: {close_err}"
                                )
                raise

        await OrderSubmissionGateway.mark_idempotency_completed(guard, idem_key, ticket=result_primary.get("ticket"))
        logger.info(f"[OK] Paired trade executed: {primary.symbol}+{hedge.symbol} [group={pair_group_id[:8]}]")
        return {"success": True, "tickets": [result_primary["ticket"], result_hedge["ticket"]]}


PairedOrderMixin = PairedOrderComponent
