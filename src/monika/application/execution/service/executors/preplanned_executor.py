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

from monika.application.bootstrap import resolve_port
from monika.application.execution.effect_gate import AbortRequested
from monika.application.execution.service.base import _ExecutionServiceBase, find_open_symbol_conflict
from monika.application.execution.service.executors._preplanned_order_helpers import (
    evaluate_gate_and_submit_preplanned,
)
from monika.application.validation.data_validator import is_spread_acceptable
import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot
from monika.domain.entities.order_status import OrderStatus
from monika.domain.execution.order_creator import OrderCreator
from monika.domain.execution.sizing_calculator import SizingCalculator
from monika.domain.market.instrument_identity import resolve_instrument_identity
from monika.domain.ports.execution_store_port import AnalysisGateProxy, ExecutionOrderStorePort
from monika.domain.risk.position_sizing import PositionSizer, SizingResult, get_instrument_spec

if TYPE_CHECKING:
    from monika.application.execution.service.order_executor import ExecutionResult

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")
_EXPORTED_SEAMS = (
    asyncio,
    json,
    math,
    sys,
    time,
    Any,
    Dict,
    List,
    Tuple,
    resolve_port,
    AbortRequested,
    find_open_symbol_conflict,
    resolve_effective_strategy_slot,
    OrderStatus,
    OrderCreator,
    SizingCalculator,
    AnalysisGateProxy,
    ExecutionOrderStorePort,
    PositionSizer,
    SizingResult,
    get_instrument_spec,
)


class PreplannedOrderComponent(_ExecutionServiceBase):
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
        from monika.application.execution.service.order_executor import ExecutionResult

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

        # 2. Equity & Deterministic Sizing (never query live broker equity in dry_run/paper mode)
        if account_equity is None and not self.dry_run:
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
            from monika.core.config.settings import get_paper_trading_config

            account_equity = float(get_paper_trading_config(self.settings).get("initial_balance", 10000.0))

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
            clamped = max(min_limit, min(specified_lots, max_limit))
            safe_lots = round_lots_down(clamped, lot_step)
            if sizing.recommended_lots and sizing.recommended_lots > 0:
                safe_lots = min(safe_lots, sizing.recommended_lots)
            sizing.recommended_lots = safe_lots
            sizing.raw_lots = specified_lots
            try:
                sl_dist = float(sizing.sl_distance_pips)
                pip_val = float(sizing.pip_value_per_lot)
                if sl_dist > 0 and pip_val > 0:
                    sizing.risk_amount_usd = round(sl_dist * pip_val * safe_lots, 4)
                    sizing.risk_percent = round((sizing.risk_amount_usd / account_equity) * 100.0, 4)
            except (TypeError, ValueError) as exc:
                logger.debug("[%s] Could not recalculate risk percent from explicit lot override: %s", symbol, exc)

        return await evaluate_gate_and_submit_preplanned(
            self,
            session=session,
            symbol=symbol,
            order_plan=order_plan,
            trigger_id=trigger_id,
            eff_analysis_id=eff_analysis_id,
            decision=decision,
            target_price=target_price,
            current_price=current_price,
            sl_price=sl_price,
            tp_price=tp_price,
            order_type=order_type,
            sizing=sizing,
            account_equity=float(account_equity),
            start=start,
        )


PreplannedOrderMixin = PreplannedOrderComponent
