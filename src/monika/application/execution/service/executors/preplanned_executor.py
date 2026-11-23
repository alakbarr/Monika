# ==============================================================================
# File: application/execution/service/executors/preplanned_executor.py
# ==============================================================================

"""
Sub-second deterministic conditional trigger order execution (<100ms path).
Bypasses LLM re-analysis in the critical execution path.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import sys
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import monika.core.primitives.clock as clock
from monika.application.bootstrap import resolve_port
from monika.application.execution.effect_gate import AbortRequested
from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot
from monika.application.validation.data_validator import is_spread_acceptable
from monika.application.execution.service.base import _ExecutionServiceMixinBase, find_open_symbol_conflict
from monika.domain.entities.order_status import OrderStatus
from monika.domain.execution.order_creator import OrderCreator
from monika.domain.execution.sizing_calculator import SizingCalculator
from monika.domain.ports.execution_store_port import AnalysisGateProxy, ExecutionOrderStorePort
from monika.domain.risk.position_sizing import PositionSizer, SizingResult, get_instrument_spec
from monika.domain.market.instrument_identity import resolve_instrument_identity

if TYPE_CHECKING:
    from monika.application.execution.service.order_executor import ExecutionResult

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")


class PreplannedOrderMixin(_ExecutionServiceMixinBase):
    """Mixin providing fast preplanned and conditional trigger order execution."""

    async def execute_preplanned_order(
        self,
        session: object,
        symbol: str,
        order_plan: dict,
        trigger_id: Optional[int] = None,
        analysis_id: Optional[int] = None,
        account_equity: Optional[float] = None,
    ) -> ExecutionResult:
        """
        Sub-second deterministic conditional trigger order execution (<100ms path).
        Bypasses LLM re-analysis in the critical execution path:
        1. Fast slippage validation against live tick / trigger target.
        2. Fast deterministic RiskGate evaluation (daily drawdown, max positions, spread).
        3. Immediate execution via transactional advisory lock to MT5.
        """
        from monika.application.execution.service.order_executor import (
            AgentNotifier,
            ExecutionResult,
            mark_analysis_executed,
            safe_commit,
            transactional_advisory_lock,
        )

        start = clock.now()
        eff_analysis_id = analysis_id or (order_plan.get("analysis_id") if isinstance(order_plan, dict) else None)

        # 0. Malformed input validation
        try:
            if not isinstance(order_plan, dict):
                raise ValueError("order_plan must be a dictionary")
            decision = (
                str(order_plan.get("direction") or order_plan.get("decision") or order_plan.get("action") or "")
                .lower()
                .strip()
            )
            target_price = float(
                order_plan.get("entry_price") or order_plan.get("target_price") or order_plan.get("price") or 0.0
            )
            sl_price = float(order_plan.get("stop_loss") or order_plan.get("sl") or 0.0)
            tp_raw = (
                order_plan.get("take_profit") if order_plan.get("take_profit") is not None else order_plan.get("tp")
            )
            tp_price = float(tp_raw) if tp_raw is not None else None
            specified_lots = float(
                order_plan.get("lot_size") or order_plan.get("recommended_lots") or order_plan.get("lots") or 0.0
            )
            order_type = str(order_plan.get("order_type") or order_plan.get("type") or "market").lower()
        except (ValueError, TypeError) as parse_err:
            elapsed = (clock.now() - start).total_seconds() * 1000
            logger.error(f"[PreplannedExecution] Malformed order_plan for {symbol}: {parse_err}")
            return ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision="unknown",
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["malformed_order_plan"],
                risk_rejection_reasons=[f"Malformed order_plan parameters: {parse_err}"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

        logger.info(
            f"[PreplannedExecution] Fired trigger #{trigger_id} for {symbol} → {decision.upper()} @ {target_price}"
        )

        if decision not in ("buy", "sell"):
            elapsed = (clock.now() - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["not_tradeable"],
                risk_rejection_reasons=[f"Decision '{decision}' is non-tradeable in preplanned order."],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

        # Mandatory Stop Loss Sanity Check
        if sl_price <= 0:
            elapsed = (clock.now() - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["invalid_stop_loss"],
                risk_rejection_reasons=["Stop loss must be strictly positive (> 0) for preplanned order execution."],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

        # 1. Live price and slippage validation
        entry_price_raw, is_stale, age_seconds = await self._get_current_price(symbol, decision)
        max_price_staleness = self.settings.get("execution", {}).get("max_price_staleness_seconds", 120)
        if is_stale and age_seconds > max_price_staleness:
            elapsed = (clock.now() - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["stale_price_data"],
                risk_rejection_reasons=[f"Price data is {age_seconds:.0f}s old (limit={max_price_staleness}s)"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

        current_price = float(entry_price_raw) if entry_price_raw else target_price

        # Direction-aware stop loss validation against current execution price
        if decision == "buy" and sl_price >= current_price:
            elapsed = (clock.now() - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["invalid_stop_loss"],
                risk_rejection_reasons=[
                    f"For BUY: stop_loss ({sl_price}) must be below current entry price ({current_price})"
                ],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )
        elif decision == "sell" and sl_price <= current_price:
            elapsed = (clock.now() - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision=decision,
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["invalid_stop_loss"],
                risk_rejection_reasons=[
                    f"For SELL: stop_loss ({sl_price}) must be above current entry price ({current_price})"
                ],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

        if target_price > 0 and current_price > 0:
            # Percentage slippage check
            slippage_threshold = float(
                order_plan.get("max_slippage_pct")
                or self.settings.get("execution", {}).get("max_trigger_slippage_pct", 0.5)
            )
            slippage_pct = (abs(current_price - target_price) / target_price) * 100.0
            if slippage_pct > slippage_threshold:
                elapsed = (clock.now() - start).total_seconds() * 1000
                logger.warning(
                    f"[PreplannedExecution] {symbol} slippage {slippage_pct:.2f}% exceeds threshold {slippage_threshold}%"
                )
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=eff_analysis_id,
                    decision=decision,
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=[],
                    risk_checks_failed=["slippage_exceeded"],
                    risk_rejection_reasons=[f"Trigger slippage {slippage_pct:.2f}% > threshold {slippage_threshold}%"],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )

            # Pips slippage check
            max_slippage_pips = order_plan.get("max_slippage_pips") or self.settings.get("execution", {}).get(
                "max_trigger_slippage_pips"
            )
            if max_slippage_pips is not None:
                max_slip_pips_val = float(max_slippage_pips)
                from monika.domain.market.instrument_identity import resolve_instrument_identity

                pip_size = resolve_instrument_identity(symbol).pip_size or 0.0001
                actual_slippage_pips = abs(current_price - target_price) / pip_size
                if actual_slippage_pips > max_slip_pips_val:
                    elapsed = (clock.now() - start).total_seconds() * 1000
                    logger.warning(
                        f"[PreplannedExecution] {symbol} slippage {actual_slippage_pips:.1f} pips exceeds limit {max_slip_pips_val} pips"
                    )
                    return ExecutionResult(
                        symbol=symbol,
                        analysis_id=eff_analysis_id,
                        decision=decision,
                        sizing=None,
                        risk_approved=False,
                        risk_checks_passed=[],
                        risk_checks_failed=["slippage_exceeded"],
                        risk_rejection_reasons=[
                            f"Trigger slippage {actual_slippage_pips:.1f} pips > threshold {max_slip_pips_val} pips"
                        ],
                        executed=False,
                        mt5_ticket=None,
                        executed_price=None,
                        executed_lots=None,
                        mt5_error=None,
                        position_id=None,
                        timestamp=start,
                        elapsed_ms=elapsed,
                    )

        if not self.dry_run:
            try:
                from monika.application.validation.data_validator import is_spread_acceptable

                if hasattr(self, "broker_adapter") and self.broker_adapter is not None:
                    tick = await self.broker_adapter.get_tick(symbol)
                else:
                    tick = await self.mt5.get_current_price(symbol)
                if tick and not is_spread_acceptable(symbol, tick.get("bid", 0.0), tick.get("ask", 0.0)):
                    elapsed = (clock.now() - start).total_seconds() * 1000
                    return ExecutionResult(
                        symbol=symbol,
                        analysis_id=eff_analysis_id,
                        decision=decision,
                        sizing=None,
                        risk_approved=False,
                        risk_checks_passed=[],
                        risk_checks_failed=["spread_too_high"],
                        risk_rejection_reasons=["Spread too wide at trigger execution."],
                        executed=False,
                        mt5_ticket=None,
                        executed_price=None,
                        executed_lots=None,
                        mt5_error=None,
                        position_id=None,
                        timestamp=start,
                        elapsed_ms=elapsed,
                    )
            except Exception as spread_err:
                logger.error(f"[PreplannedExecution] Spread verification failed (fail-closed): {spread_err}")
                elapsed = (clock.now() - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=eff_analysis_id,
                    decision=decision,
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=[],
                    risk_checks_failed=["spread_verification_error"],
                    risk_rejection_reasons=[f"Live spread verification failed (fail-closed): {spread_err}"],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=f"Spread verification error: {spread_err}",
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )

        # 2. Equity & Deterministic Sizing
        if account_equity is None:
            account_equity = await self._get_equity()
        if account_equity is None or account_equity <= 0:
            if not self.dry_run:
                elapsed = (clock.now() - start).total_seconds() * 1000
                logger.error(
                    f"[PreplannedExecution] Live trading aborted for {symbol}: account equity unavailable ({account_equity})"
                )
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=eff_analysis_id,
                    decision=decision,
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=[],
                    risk_checks_failed=["live_equity_unavailable"],
                    risk_rejection_reasons=["Live trading requires verified broker account equity (> 0)"],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error="LIVE_EQUITY_UNAVAILABLE",
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )
            account_equity = float(self.settings.get("paper_trading", {}).get("initial_balance", 10000.0))

        pre_plan_strat = order_plan.get("source_strategy_id") if isinstance(order_plan, dict) else None
        pre_plan_dec_src = order_plan.get("decision_source") if isinstance(order_plan, dict) else None
        sizing = await self.sizer.calculate_with_session(
            session=session,
            symbol=symbol,
            direction=decision,
            entry_price=current_price,
            stop_loss=sl_price,
            take_profit=tp_price,
            account_equity=account_equity,
            enforce_risk_ceiling=True,
            source_strategy_id=pre_plan_strat,
            decision_source=pre_plan_dec_src,
            is_paper=bool(getattr(self, "dry_run", True)),
        )

        if not sizing or not sizing.is_valid:
            elapsed = (clock.now() - start).total_seconds() * 1000
            reasons = sizing.rejection_reasons if sizing else ["Position sizing calculation failed"]
            return ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision=decision,
                sizing=sizing,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["sizing_invalid"],
                risk_rejection_reasons=reasons,
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

        if specified_lots > 0:
            # Preplanned lot size provided in order_plan: clamp to broker bounds AND fortress safety cap
            spec = getattr(sizing, "_instrument_spec", None)
            try:
                max_limit = float(getattr(spec, "max_lot", 100.0))
            except TypeError, ValueError:
                max_limit = 100.0
            try:
                min_limit = float(getattr(spec, "min_lot", 0.01))
            except TypeError, ValueError:
                min_limit = 0.01
            from monika.domain.risk.position_math import round_lots_down

            raw_lot_step = getattr(spec, "lot_step", 0.01)
            lot_step = (
                float(raw_lot_step)
                if isinstance(raw_lot_step, (int, float))
                and not isinstance(raw_lot_step, bool)
                and float(raw_lot_step) > 0
                else 0.01
            )
            # Preplanned lot size provided in order_plan: clamp to broker bounds AND fortress safety cap
            clamped = max(min_limit, min(specified_lots, max_limit))
            safe_lots = round_lots_down(clamped, lot_step)
            if sizing.recommended_lots and sizing.recommended_lots > 0:
                safe_lots = min(safe_lots, sizing.recommended_lots)
            sizing.recommended_lots = safe_lots
            sizing.raw_lots = specified_lots
            # Recalculate actual dollar risk based on revised lot size
            try:
                sl_dist = float(sizing.sl_distance_pips)
                pip_val = float(sizing.pip_value_per_lot)
                if sl_dist > 0 and pip_val > 0:
                    sizing.risk_amount_usd = round(sl_dist * pip_val * safe_lots, 4)
                    if account_equity and account_equity > 0:
                        sizing.risk_percent = round((sizing.risk_amount_usd / account_equity) * 100.0, 4)
            except TypeError, ValueError:
                logging.getLogger("monika.suppressed").debug("suppressed")

        # 3. Deterministic RiskGate Evaluation
        order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
        analysis_obj = None
        if eff_analysis_id:
            try:
                analysis_obj = await order_store.get_analysis_by_id(eff_analysis_id, require_model=True, tx=session)
            except Exception:
                analysis_obj = None

        priced_in_val = order_plan.get("priced_in_score")
        eff_priced_in = int(priced_in_val) if priced_in_val is not None else 5
        eff_trailing_override_json = order_plan.get("trailing_override_json") if isinstance(order_plan, dict) else None
        if (
            not eff_trailing_override_json
            and isinstance(order_plan, dict)
            and isinstance(order_plan.get("trailing_override"), dict)
        ):
            eff_trailing_override_json = json.dumps(order_plan["trailing_override"])
        eff_source_strategy = (
            order_plan.get("source_strategy_id") if isinstance(order_plan, dict) else None
        ) or getattr(analysis_obj, "source_strategy_id", None)
        eff_decision_source = (order_plan.get("decision_source") if isinstance(order_plan, dict) else None) or getattr(
            analysis_obj, "decision_source", None
        )

        analysis_for_gate = analysis_obj or AnalysisGateProxy(
            id=eff_analysis_id,
            symbol=symbol,
            decision=decision,
            stop_loss=sl_price,
            take_profit=tp_price,
            confidence=float(order_plan.get("confidence", 0.0)),
            confluence_score=int(order_plan.get("confluence_score", 0)),
            priced_in_score=eff_priced_in,
            source_strategy_id=eff_source_strategy,
            decision_source=eff_decision_source,
        )
        if eff_trailing_override_json and not getattr(analysis_for_gate, "_trailing_override_json", None):
            setattr(analysis_for_gate, "_trailing_override_json", str(eff_trailing_override_json))

        verdict = await self.gate.check(
            session=session,
            symbol=symbol,
            direction=decision,
            sizing=sizing,
            account_equity=account_equity,
            analysis=analysis_for_gate,
            pair_group_id=order_plan.get("pair_group_id"),
        )

        if not verdict.approved:
            elapsed = (clock.now() - start).total_seconds() * 1000
            res = ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision=decision,
                sizing=sizing,
                risk_approved=False,
                risk_checks_passed=verdict.checks_passed,
                risk_checks_failed=verdict.checks_failed,
                risk_rejection_reasons=verdict.rejection_reasons,
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )
            await self._log_result(session, res, eff_analysis_id)
            return res

        # 4. Immediate execution via transactional advisory lock
        async with transactional_advisory_lock(session, lock_key=f"exec_{symbol}") as is_locked:
            if not is_locked:
                elapsed = (clock.now() - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=eff_analysis_id,
                    decision=decision,
                    sizing=sizing,
                    risk_approved=True,
                    risk_checks_passed=verdict.checks_passed,
                    risk_checks_failed=["advisory_lock_contention"],
                    risk_rejection_reasons=["Concurrent execution locked by another transaction/worker."],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )

            try:
                re_check_open_count = await self._count_open_positions(session)
            except Exception as pos_err:
                elapsed = (clock.now() - start).total_seconds() * 1000
                logger.error(f"[PreplannedExecution] Failed to count open positions (Fail-Closed): {pos_err}")
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=eff_analysis_id,
                    decision=decision,
                    sizing=sizing,
                    risk_approved=False,
                    risk_checks_passed=verdict.checks_passed,
                    risk_checks_failed=["position_count_failed"],
                    risk_rejection_reasons=[f"Fail-closed: Unable to verify open position count ({pos_err})"],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )
            max_concurrent = self.settings.get("trading", {}).get("risk", {}).get("max_concurrent_positions", 5)
            if re_check_open_count >= max_concurrent:
                elapsed = (clock.now() - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=eff_analysis_id,
                    decision=decision,
                    sizing=sizing,
                    risk_approved=False,
                    risk_checks_passed=verdict.checks_passed,
                    risk_checks_failed=["max_concurrent_positions_reached"],
                    risk_rejection_reasons=[
                        f"Max concurrent positions reached ({re_check_open_count}/{max_concurrent})"
                    ],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )

            from monika.domain.risk.portfolio_correlation_gate import (
                check_single_proposal_concentration,
                fetch_open_exposure_positions,
            )

            eff_is_paper = bool(getattr(self, "dry_run", True))
            plan_strat = (
                order_plan.get("source_strategy_id")
                if isinstance(order_plan, dict)
                else getattr(analysis_obj, "source_strategy_id", None)
            )
            plan_dec_src = (
                order_plan.get("decision_source")
                if isinstance(order_plan, dict)
                else getattr(analysis_obj, "decision_source", None)
            )
            req_slot = resolve_effective_strategy_slot(plan_strat, plan_dec_src)
            dup_id = (
                await find_open_symbol_conflict(
                    session,
                    symbol=symbol,
                    req_slot=req_slot,
                    direction=decision,
                    is_paper=eff_is_paper,
                    settings=self.settings,
                )
                if re_check_open_count > 0
                else None
            )
            if dup_id is not None:
                elapsed = (clock.now() - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=eff_analysis_id,
                    decision=decision,
                    sizing=sizing,
                    risk_approved=False,
                    risk_checks_passed=verdict.checks_passed,
                    risk_checks_failed=verdict.checks_failed + ["pre_mt5_duplicate_guard"],
                    risk_rejection_reasons=[f"Duplicate/opposite position already active on {symbol} (id={dup_id})"],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )

            open_exposures = (
                await fetch_open_exposure_positions(session, is_paper=eff_is_paper) if re_check_open_count > 0 else []
            )
            corr_lim = int(self.settings.get("trading", {}).get("risk", {}).get("correlation_limit", 3) or 3)
            conc_ok, conc_reason = check_single_proposal_concentration(
                symbol=symbol,
                direction=decision,
                open_positions=open_exposures,
                max_usd_exposure=corr_lim,
                settings=self.settings,
            )
            if not conc_ok:
                elapsed = (clock.now() - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=eff_analysis_id,
                    decision=decision,
                    sizing=sizing,
                    risk_approved=False,
                    risk_checks_passed=verdict.checks_passed,
                    risk_checks_failed=verdict.checks_failed + ["pre_mt5_concentration_recheck"],
                    risk_rejection_reasons=[f"Race condition concentration guard: {conc_reason}"],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )

            comment = f"TRIG#{trigger_id}" if trigger_id else f"PLAN#{eff_analysis_id or 'SUB'}"
            max_spread_mult = self.settings.get("execution", {}).get("max_spread_multiplier", {}).get(symbol, 10.0)

            planned_price = (
                target_price
                if (
                    target_price > 0
                    and order_type in ("limit", "stop", "buy_limit", "sell_limit", "buy_stop", "sell_stop")
                )
                else (target_price if target_price > 0 else current_price)
            )
            # Order Lifecycle: PENDING_SUBMIT -> INTENT_COMMITTED -> SUBMITTED
            order = OrderCreator.create_order(
                symbol=symbol,
                order_type=order_type,
                direction=decision,
                requested_price=float(planned_price),
                requested_volume=float(sizing.recommended_lots),
                analysis_id=eff_analysis_id if (eff_analysis_id and analysis_obj is not None) else None,
                is_paper=self.dry_run,
                source_strategy_id=str(plan_strat) if isinstance(plan_strat, str) else None,
                decision_source=str(plan_dec_src) if isinstance(plan_dec_src, str) else None,
            )
            order.replay_policy = "never"
            order_store.add_record(order, tx=session)
            await self._transition_order_state(
                session, order, OrderStatus.PENDING_SUBMIT, reason="Preplanned order initialized"
            )
            await self._transition_order_state(
                session,
                order,
                OrderStatus.INTENT_COMMITTED,
                reason="Preplanned order intent committed with replay_policy=never",
                details={"trigger_id": trigger_id, "replay_policy": "never"},
            )
            await order_store.flush_tx(tx=session)
            await self._transition_order_state(
                session,
                order,
                OrderStatus.SUBMITTED,
                reason="Submitting preplanned order to broker adapter",
                details={"trigger_id": trigger_id, "adapter": type(self.broker_adapter).__name__},
            )
            await order_store.flush_tx(tx=session)

            try:
                await order_store.emit_order_event(
                    event_type="order.intent",
                    payload={
                        "order_id": order.id,
                        "symbol": order.symbol,
                        "direction": order.direction,
                        "volume": order.requested_volume,
                        "sl": sl_price,
                        "tp": tp_price,
                        "replay_policy": "never",
                    },
                    correlation_id=order.id,
                    actor="order_executor",
                    tx=session,
                )
            except Exception as e:
                logger.debug(f"Event store emit order.intent failed: {e}")

            throttler = getattr(self, "rate_throttler", None)
            if throttler is not None:
                throttle_verdict = await throttler.wait_and_acquire(timeout=5.0)
                if not throttle_verdict.allowed:
                    elapsed = (clock.now() - start).total_seconds() * 1000
                    logger.warning(
                        f"[RateThrottler] Preplanned order throttled for {symbol}: {throttle_verdict.reason}"
                    )
                    await self._transition_order_state(
                        session,
                        order,
                        OrderStatus.REJECTED,
                        reason=f"Order rate throttled: {throttle_verdict.reason}",
                    )
                    return ExecutionResult(
                        symbol=symbol,
                        analysis_id=eff_analysis_id,
                        decision=decision,
                        sizing=sizing,
                        risk_approved=False,
                        risk_checks_passed=verdict.checks_passed,
                        risk_checks_failed=verdict.checks_failed + ["order_rate_throttled"],
                        risk_rejection_reasons=[
                            f"Order rate throttled: {throttle_verdict.reason}. Retry after {throttle_verdict.retry_after}s"
                        ],
                        executed=False,
                        mt5_ticket=None,
                        executed_price=None,
                        executed_lots=None,
                        mt5_error=f"Throttled: {throttle_verdict.reason}",
                        position_id=None,
                        timestamp=start,
                        elapsed_ms=elapsed,
                    )

            try:
                if self.broker_adapter is None:
                    raise RuntimeError("Broker adapter is not initialized")
                effect_gate = getattr(self, "effect_gate", None)
                if effect_gate is None:
                    raise AbortRequested("EffectGate is not initialized — failing closed")
                async with asyncio.timeout(10.0):
                    mt5_result = await effect_gate.admit(
                        lambda: self.broker_adapter.submit_order(
                            order=order,
                            sl=sl_price,
                            tp=tp_price,
                            comment=comment,
                            max_spread_multiplier=max_spread_mult,
                        ),
                        context_name=f"preplanned_order_{order.client_order_id}_{symbol}",
                    )

                # Post-failure reconciliation only (no automatic order retries)
                if not mt5_result.get("success"):
                    try:
                        from monika.application.execution.service.self_healing_executor import MT5SelfHealingExecutor

                        healer = MT5SelfHealingExecutor(
                            broker_adapter=self.broker_adapter,
                            mt5_client=getattr(self.broker_adapter, "mt5_client", None),
                            risk_gate=getattr(self, "gate", None),
                            effect_gate=effect_gate,
                        )
                        mt5_result = await healer.heal_and_reexecute(
                            order=order,
                            mt5_result=mt5_result,
                            sl=sl_price,
                            tp=tp_price,
                            comment=comment,
                            max_spread_multiplier=max_spread_mult,
                            atr=getattr(sizing, "atr", None),
                            decision=decision,
                            session=session,
                            account_equity=account_equity,
                            source_strategy_id=order_plan.get("source_strategy_id")
                            if isinstance(order_plan, dict)
                            else None,
                            is_paper=self.dry_run,
                        )
                    except Exception as heal_err:
                        logger.error(f"[OrderExecutor] Execution reconcile error: {heal_err}")
                        effect_gate.require_reconciliation(
                            f"Preplanned execution reconciliation error for {symbol}: {heal_err}"
                        )
            except (asyncio.TimeoutError, TimeoutError) as timeout_err:
                elapsed = (clock.now() - start).total_seconds() * 1000
                effect_gate = getattr(self, "effect_gate", None)
                if effect_gate is not None and hasattr(effect_gate, "require_reconciliation"):
                    effect_gate.require_reconciliation(
                        f"Preplanned submit_order timeout for {symbol} ({order.client_order_id}): {timeout_err}"
                    )
                await order_store.flush_tx(tx=session)
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=eff_analysis_id,
                    decision=decision,
                    sizing=sizing,
                    risk_approved=True,
                    risk_checks_passed=verdict.checks_passed,
                    risk_checks_failed=["broker_submit_timeout_reconciliation_required"],
                    risk_rejection_reasons=[],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error="Broker submission timeout; reconciliation required",
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )
            except AbortRequested as abort_err:
                elapsed = (clock.now() - start).total_seconds() * 1000
                logger.warning(f"[EffectGate] Preplanned order blocked for {symbol}: {abort_err}")
                await self._transition_order_state(
                    session,
                    order,
                    OrderStatus.ABORT_REQUESTED,
                    reason=f"Effect gate blocked execution: {abort_err}",
                )
                await order_store.flush_tx(tx=session)
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=eff_analysis_id,
                    decision=decision,
                    sizing=sizing,
                    risk_approved=False,
                    risk_checks_passed=verdict.checks_passed,
                    risk_checks_failed=verdict.checks_failed + ["effect_gate_aborted"],
                    risk_rejection_reasons=[f"Effect gate blocked execution: {abort_err}"],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=str(abort_err),
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )

            is_pending: bool = False
            if mt5_result.get("success"):
                status_returned = mt5_result.get("status")
                is_pending = status_returned in ("accepted", "pending") or (
                    (order.order_type or "").upper()
                    in ("LIMIT", "STOP", "BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP")
                    and float(mt5_result.get("executed_volume", 0.0)) == 0.0
                )
                exec_vol = float(mt5_result.get("executed_volume", 0.0))
                req_vol = float(order.requested_volume)

                reported_slippage = mt5_result.get("slippage_pips")
                exec_price = mt5_result.get("price")
                if reported_slippage is not None:
                    slippage = float(reported_slippage)
                elif exec_price is not None and planned_price:
                    from monika.domain.market.instrument_identity import resolve_instrument_identity

                    sym_id = resolve_instrument_identity(order.symbol or getattr(order, "symbol", ""))
                    slippage = SizingCalculator.compute_slippage_pips(
                        float(planned_price), float(exec_price), pip_size=sym_id.pip_size
                    )
                else:
                    slippage = 0.0

                if is_pending:
                    await self._transition_order_state(
                        session,
                        order,
                        OrderStatus.ACCEPTED,
                        reason=f"Broker accepted pending order: ticket={mt5_result.get('ticket')}",
                        ticket=mt5_result.get("ticket"),
                        executed_price=exec_price,
                        slippage_pips=slippage,
                        filled_volume=0.0,
                        details={"trigger_id": trigger_id, "order_type": order.order_type, "status": "accepted"},
                    )
                elif 0.0 < exec_vol < req_vol:
                    await self._transition_order_state(
                        session,
                        order,
                        OrderStatus.PARTIALLY_FILLED,
                        reason=f"Partially filled {exec_vol}/{req_vol} lots at {exec_price}, ticket={mt5_result.get('ticket')}",
                        ticket=mt5_result.get("ticket"),
                        executed_price=exec_price,
                        slippage_pips=slippage,
                        filled_volume=exec_vol,
                        details={
                            "trigger_id": trigger_id,
                            "order_type": order.order_type,
                            "status": "partially_filled",
                            "filled_volume": exec_vol,
                        },
                    )
                else:
                    await self._transition_order_state(
                        session,
                        order,
                        OrderStatus.FILLED,
                        reason=f"Filled at {exec_price}, ticket={mt5_result.get('ticket')}",
                        ticket=mt5_result.get("ticket"),
                        executed_price=exec_price,
                        slippage_pips=slippage,
                        filled_volume=exec_vol if exec_vol > 0 else req_vol,
                        details={"trigger_id": trigger_id, "order_type": order.order_type, "status": "filled"},
                    )
            else:
                err_text = str(mt5_result.get("error") or "")
                retcode = mt5_result.get("retcode")
                is_ambiguous = (
                    bool(mt5_result.get("reconciliation_required"))
                    or retcode
                    in (
                        -1,
                        10011,
                        10012,
                        10031,
                    )
                    or any(
                        tok in err_text.lower()
                        for tok in ("timeout", "timed out", "disconnect", "connection", "network")
                    )
                )
                if is_ambiguous:
                    effect_gate = getattr(self, "effect_gate", None)
                    if effect_gate is not None and hasattr(effect_gate, "require_reconciliation"):
                        effect_gate.require_reconciliation(
                            f"Ambiguous preplanned broker result for {symbol} ({order.client_order_id}): {err_text or retcode}"
                        )
                    logger.error(
                        "[OrderExecutor] Ambiguous preplanned broker result for %s (%s); keeping order in SUBMITTED.",
                        symbol,
                        order.client_order_id,
                    )
                else:
                    await self._transition_order_state(
                        session,
                        order,
                        OrderStatus.REJECTED,
                        reason=err_text or "Broker order rejected",
                    )

            elapsed = (clock.now() - start).total_seconds() * 1000
            position_id = None
            if mt5_result.get("success"):
                if not is_pending:
                    if eff_analysis_id and analysis_obj is not None:
                        mark_analysis_executed(eff_analysis_id, bool(getattr(self, "dry_run", True)))
                        position_id = await self._save_position(
                            session=session,
                            analysis=analysis_obj,
                            sizing=sizing,
                            mt5_result=mt5_result,
                            order_id=order.id,
                        )
                    else:
                        # Save Position safely without invalid FK if analysis_obj is not persisted in DB
                        position_id = await order_store.create_position_record(
                            {
                                "order_id": order.id,
                                "analysis_id": None,
                                "mt5_ticket": mt5_result.get("ticket"),
                                "symbol": symbol,
                                "direction": decision,
                                "volume": sizing.recommended_lots,
                                "entry_price": mt5_result.get("price") or current_price,
                                "sl": sl_price,
                                "tp": tp_price,
                                "opened_at": clock.now(),
                                "status": "open",
                                "is_paper": self.dry_run,
                                "source_strategy_id": getattr(order, "source_strategy_id", None),
                                "decision_source": getattr(order, "decision_source", None),
                                "trailing_override_json": str(eff_trailing_override_json)
                                if eff_trailing_override_json
                                else None,
                            },
                            tx=session,
                        )
                    await order_store.commit_tx(tx=session)
                else:
                    await order_store.commit_tx(tx=session)

            exec_res = ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision=decision,
                sizing=sizing,
                risk_approved=verdict.approved,
                risk_checks_passed=verdict.checks_passed,
                risk_checks_failed=verdict.checks_failed,
                risk_rejection_reasons=verdict.rejection_reasons,
                executed=bool(mt5_result.get("success")),
                mt5_ticket=mt5_result.get("ticket"),
                executed_price=mt5_result.get("price"),
                executed_lots=sizing.recommended_lots,
                mt5_error=mt5_result.get("error"),
                position_id=position_id,
                timestamp=start,
                elapsed_ms=elapsed,
            )
            await self._log_result(session, exec_res, eff_analysis_id)
            return exec_res
