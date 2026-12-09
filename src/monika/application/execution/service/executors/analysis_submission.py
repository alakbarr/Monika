# ==============================================================================
# File: application/execution/service/executors/analysis_submission.py
# ==============================================================================

"""
Fase 2 Execution & Post-Trade Recording Mixin.
Acquires database transactional advisory lock, submits order to MT5/broker adapter,
records positions, trajectory logs, and emits notifications.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from monika.application.bootstrap import resolve_port
from monika.application.execution.effect_gate import AbortRequested
from monika.application.execution.service.base import _ExecutionServiceBase, find_open_symbol_conflict
from monika.domain.entities.order_status import OrderStatus
from monika.domain.execution.order_creator import OrderCreator
from monika.domain.execution.sizing_calculator import SizingCalculator
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort
from monika.domain.risk.position_sizing import PositionSizer
from monika.domain.market.instrument_identity import resolve_instrument_identity
from monika.application.analytics.paper_tracker import PaperTracker
from monika.core.config.strategy_profiles import DETERMINISTIC_QUANT_PROFILE_STRATEGIES
from monika.core.risk.quant_scorecard import (
    extract_macro_council_scorecard,
    extract_quant_scorecard,
    is_ai_discretionary_source,
    is_macro_council_source,
    resolve_effective_strategy_slot,
)
from monika.core.risk.trailing_math import AI_R_RATCHET_OVERRIDE, build_macro_council_exit_override

if TYPE_CHECKING:
    from monika.application.execution.service.executors.analysis_preflight import PreflightContext
    from monika.application.execution.service.order_executor import ExecutionResult

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")

__all__ = [
    "AnalysisSubmissionComponent",
    "AnalysisSubmissionMixin",
    "PaperTracker",
    "PositionSizer",
    "SizingCalculator",
    "extract_quant_scorecard",
    "resolve_instrument_identity",
]


class AnalysisSubmissionComponent(_ExecutionServiceBase):
    """Mixin providing broker order submission under transactional lock."""

    async def _check_concentration_recheck(
        self,
        session: object,
        symbol: str,
        decision: str,
        is_paper_mode: bool,
        exclude_order_id: Optional[int] = None,
        source_strategy_id: Optional[str] = None,
        decision_source: Optional[str] = None,
    ) -> Optional[str]:
        """Re-check symbol/group concentration and per-leg cap against active DB exposure."""
        from monika.domain.risk.evaluators._council_risk_helpers import check_per_leg_position_cap
        from monika.domain.risk.portfolio_correlation_gate import (
            check_single_proposal_concentration,
            fetch_open_exposure_positions,
        )

        open_exposures = await fetch_open_exposure_positions(
            session,
            is_paper=is_paper_mode,
            exclude_order_id=exclude_order_id,
        )
        leg_ok, leg_reason = check_per_leg_position_cap(
            open_exposures,
            symbol=symbol,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
            risk_cfg=self.settings.get("trading", {}).get("risk", {}),
        )
        if not leg_ok:
            return leg_reason
        corr_lim = int(self.settings.get("trading", {}).get("risk", {}).get("correlation_limit", 3) or 3)
        conc_ok, conc_reason = check_single_proposal_concentration(
            symbol=symbol,
            direction=decision,
            open_positions=open_exposures,
            max_usd_exposure=corr_lim,
            settings=self.settings,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
        )
        return None if conc_ok else conc_reason

    async def _submit_and_record_order(
        self,
        session: object,
        analysis: Any,
        ctx: PreflightContext,
        **kwargs,
    ) -> ExecutionResult:
        """Executes order under transactional advisory lock and records post-trade audit trails."""
        from monika.application.execution.service.executors._analysis_order_builder import make_unexecuted_result
        from monika.application.execution.service.order_executor import (
            _EXECUTION_LOCK,
            AgentNotifier,
            ExecutionResult,
            _prune_executed_analysis_ids,
            is_analysis_executed,
            mark_analysis_executed,
            safe_commit,
            transactional_advisory_lock,
        )

        order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
        broker_gateway = resolve_port("broker_gateway_port", BrokerGatewayPort)

        start = ctx.start
        symbol = ctx.symbol
        decision = ctx.decision
        sizing = ctx.sizing
        verdict = ctx.verdict
        is_edge_signal = ctx.is_edge_signal
        current_price = ctx.current_price
        order_type = ctx.order_type
        entry_price = ctx.entry_price
        sl_price = ctx.sl_price
        tp_price = ctx.tp_price
        account_equity = ctx.account_equity
        is_post_release = ctx.is_post_release
        pt_cfg = self.settings.get("trading", {}).get("paper_trading") if isinstance(self.settings, dict) else None
        if not isinstance(pt_cfg, dict) and isinstance(self.settings, dict):
            pt_cfg = self.settings.get("paper_trading")
        is_paper_mode = bool(getattr(self, "dry_run", False)) or (
            bool(pt_cfg.get("enabled", True))
            if isinstance(pt_cfg, dict)
            else bool(pt_cfg if pt_cfg is not None else True)
        )
        ana_strat_id = getattr(analysis, "source_strategy_id", None)
        ana_decision_src = getattr(analysis, "decision_source", None)
        t_override_json = getattr(analysis, "_trailing_override_json", None)
        _raw_sub_meta = getattr(analysis, "_trade_meta", None)
        t_meta: dict[str, Any] = _raw_sub_meta if isinstance(_raw_sub_meta, dict) else {}
        if not t_override_json and isinstance(t_meta.get("trailing_override"), dict):
            t_override_json = json.dumps(t_meta["trailing_override"])
        trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
        decision_mode = (
            str(
                (trading_cfg.get("decision_mode") if isinstance(trading_cfg, dict) else None)
                or (self.settings.get("decision_mode") if isinstance(self.settings, dict) else None)
                or "ai"
            )
            .strip()
            .lower()
        )
        is_council_order = is_macro_council_source(ana_strat_id, ana_decision_src)
        if not t_override_json and is_council_order and decision in ("buy", "sell"):
            sc_mc = extract_macro_council_scorecard(analysis)
            ac_mc = str(sc_mc.get("asset_class") or "") if isinstance(sc_mc, dict) else ""
            t_override_json = json.dumps(build_macro_council_exit_override(ac_mc))
            setattr(analysis, "_trailing_override_json", t_override_json)
        elif (
            not t_override_json
            and decision_mode == "hybrid"
            and decision in ("buy", "sell")
            and is_ai_discretionary_source(ana_strat_id, ana_decision_src)
        ):
            t_override_json = json.dumps(AI_R_RATCHET_OVERRIDE)
            setattr(analysis, "_trailing_override_json", t_override_json)
        skip_trade_plan = is_council_order or str(ana_strat_id or "") in DETERMINISTIC_QUANT_PROFILE_STRATEGIES
        if t_override_json and not skip_trade_plan:
            try:
                parsed_to = json.loads(str(t_override_json))
                if isinstance(parsed_to, dict) and parsed_to.get("skip_trade_plan"):
                    skip_trade_plan = True
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        # Fase 2: Execution (dengan DB transactional advisory lock, singkat)
        async with transactional_advisory_lock(session, lock_key=f"exec_{symbol}") as is_locked:
            if not is_locked:
                return make_unexecuted_result(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=sizing,
                    checks_passed=verdict.checks_passed,
                    checks_failed=verdict.checks_failed + ["advisory_lock_contention"],
                    rejection_reasons=["Concurrent execution locked by another transaction/worker."],
                    timestamp=start,
                    elapsed_ms=0,
                    mt5_error=None,
                    risk_approved=False,
                )
            # Re-check cache duplikat dan database karena mungkin ada yang mengeksekusi selama kita di Fase 1 (Validation)
            db_duplicate_pos = (
                await order_store.has_position_for_analysis(
                    int(analysis.id), is_paper=bool(getattr(self, "dry_run", True)), tx=session
                )
                if analysis.id
                else False
            )

            if is_analysis_executed(analysis.id, bool(getattr(self, "dry_run", True))) or db_duplicate_pos:
                logger.warning(
                    f"Execution REJECTED post-lock for {symbol}: Position already executed "
                    f"while waiting for lock (analysis_id={analysis.id})."
                )
                return make_unexecuted_result(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=sizing,
                    checks_passed=verdict.checks_passed,
                    checks_failed=verdict.checks_failed + ["duplicate_analysis_post_lock"],
                    rejection_reasons=["Position was executed while waiting for lock."],
                    timestamp=start,
                    elapsed_ms=0,
                    mt5_error=None,
                    risk_approved=False,
                )

            # Concurrency safety: Re-check portfolio limits under execution lock
            # immediately prior to MT5 order placement to prevent concurrent execution races.
            try:
                req_slot = resolve_effective_strategy_slot(ana_strat_id, ana_decision_src)
                symbol_open_exists = await find_open_symbol_conflict(
                    session,
                    symbol=symbol,
                    req_slot=req_slot,
                    direction=decision,
                    is_paper=is_paper_mode,
                    settings=self.settings,
                )
                if symbol_open_exists:
                    elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                    logger.warning(
                        f"[Pre-MT5 Re-check] BLOCKED {symbol}: Open position already exists for {symbol} "
                        f"(symbol race condition prevented, is_paper={is_paper_mode})."
                    )
                    return make_unexecuted_result(
                        symbol=symbol,
                        analysis_id=analysis.id,
                        decision=decision,
                        sizing=sizing,
                        checks_passed=verdict.checks_passed,
                        checks_failed=verdict.checks_failed + ["pre_mt5_symbol_recheck"],
                        rejection_reasons=[f"Race condition guard: Open position already exists for {symbol}."],
                        timestamp=start,
                        elapsed_ms=elapsed,
                        mt5_error=None,
                        risk_approved=False,
                    )

                re_check_open_count, re_check_pending_orders = await order_store.count_active_exposure(
                    is_paper=is_paper_mode,
                    use_paper_records=True,
                    tx=session,
                )
                total_recheck_count = re_check_open_count + re_check_pending_orders

                max_concurrent = self.settings.get("trading", {}).get("risk", {}).get("max_concurrent_positions", 5)
                if total_recheck_count >= max_concurrent:
                    elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                    logger.warning(
                        f"[Pre-MT5 Re-check] BLOCKED {symbol}: {total_recheck_count}/{max_concurrent} "
                        f"positions/orders already active (open={re_check_open_count}, pending={re_check_pending_orders}, race condition prevented)."
                    )
                    return make_unexecuted_result(
                        symbol=symbol,
                        analysis_id=analysis.id,
                        decision=decision,
                        sizing=sizing,
                        checks_passed=verdict.checks_passed,
                        checks_failed=verdict.checks_failed + ["pre_mt5_position_recheck"],
                        rejection_reasons=[
                            f"Race condition guard: {re_check_open_count} positions open "
                            f"(limit={max_concurrent}). Position filled between risk check and execution."
                        ],
                        timestamp=start,
                        elapsed_ms=elapsed,
                        mt5_error=None,
                        risk_approved=False,
                    )

                if total_recheck_count > 0 and (
                    conc_reason := await self._check_concentration_recheck(
                        session,
                        symbol,
                        decision,
                        is_paper_mode,
                        source_strategy_id=ana_strat_id,
                        decision_source=ana_decision_src,
                    )
                ):
                    elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                    logger.warning(f"[Pre-MT5 Re-check] BLOCKED {symbol} by concentration guard: {conc_reason}")
                    return make_unexecuted_result(
                        symbol=symbol,
                        analysis_id=analysis.id,
                        decision=decision,
                        sizing=sizing,
                        checks_passed=verdict.checks_passed,
                        checks_failed=verdict.checks_failed + ["pre_mt5_concentration_recheck"],
                        rejection_reasons=[f"Race condition concentration guard: {conc_reason}"],
                        timestamp=start,
                        elapsed_ms=elapsed,
                        mt5_error=None,
                        risk_approved=False,
                    )
            except Exception as recheck_err:
                elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                logger.error(f"Pre-MT5 position re-check failed (Fail-Closed): {recheck_err}")
                return make_unexecuted_result(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=sizing,
                    checks_passed=verdict.checks_passed,
                    checks_failed=verdict.checks_failed + ["pre_mt5_recheck_exception"],
                    rejection_reasons=[f"Race condition guard query failed (Fail-Closed): {recheck_err}"],
                    timestamp=start,
                    elapsed_ms=elapsed,
                    mt5_error=None,
                    risk_approved=False,
                )

            from monika.application.execution.service.executors._analysis_order_builder import (
                make_unexecuted_result,
                build_final_execution_result_and_notify,
                process_broker_submission_outcome,
                record_post_execution_plan_and_trajectory,
                verify_pre_trade_evidence_assertions,
            )

            ev_failure = await verify_pre_trade_evidence_assertions(
                self,
                session=session,
                analysis=analysis,
                ctx=ctx,
            )
            if ev_failure is not None:
                return ev_failure

            # Langkah 3: Eksekusi MT5 / Broker Adapter
            comment = f"AI#{analysis.id}"
            max_spread_mult = self.settings.get("execution", {}).get("max_spread_multiplier", {}).get(symbol, 10.0)

            # Order Lifecycle: PENDING_SUBMIT -> INTENT_COMMITTED -> SUBMITTED
            order = OrderCreator.create_order(
                symbol=symbol,
                order_type=order_type,
                direction=decision,
                requested_price=float(entry_price),
                requested_volume=float(sizing.recommended_lots),
                analysis_id=analysis.id,
                is_paper=is_paper_mode,
                source_strategy_id=str(ana_strat_id) if isinstance(ana_strat_id, str) else None,
                decision_source=str(ana_decision_src) if isinstance(ana_decision_src, str) else None,
            )
            order.replay_policy = "never"
            order_store.add_record(order, tx=session)
            await self._transition_order_state(
                session, order, OrderStatus.PENDING_SUBMIT, reason="Analysis order initialized"
            )
            await self._transition_order_state(
                session,
                order,
                OrderStatus.INTENT_COMMITTED,
                reason="Order intent committed to database with replay_policy=never",
                details={
                    "analysis_id": analysis.id,
                    "adapter": type(self.broker_adapter).__name__,
                    "replay_policy": "never",
                },
            )
            await order_store.flush_tx(tx=session)
            await self._transition_order_state(
                session,
                order,
                OrderStatus.SUBMITTED,
                reason="Submitting analysis order to broker adapter",
                details={"analysis_id": analysis.id, "adapter": type(self.broker_adapter).__name__},
            )
            await order_store.flush_tx(tx=session)

            throttler = getattr(self, "rate_throttler", None)
            if throttler is not None:
                throttle_verdict = await throttler.wait_and_acquire(timeout=5.0)
                if not throttle_verdict.allowed:
                    elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                    logger.warning(f"[RateThrottler] Analysis order throttled for {symbol}: {throttle_verdict.reason}")
                    await self._transition_order_state(
                        session,
                        order,
                        OrderStatus.REJECTED,
                        reason=f"Order rate throttled: {throttle_verdict.reason}",
                    )
                    return make_unexecuted_result(
                        symbol=symbol,
                        analysis_id=analysis.id,
                        decision=decision,
                        sizing=sizing,
                        checks_passed=verdict.checks_passed,
                        checks_failed=verdict.checks_failed + ["order_rate_throttled"],
                        rejection_reasons=[
                            f"Order rate throttled: {throttle_verdict.reason}. Retry after {throttle_verdict.retry_after}s"
                        ],
                        timestamp=start,
                        elapsed_ms=elapsed,
                        mt5_error=f"Throttled: {throttle_verdict.reason}",
                        risk_approved=False,
                    )

            exec_lock = getattr(self, "_execution_lock", None) or _EXECUTION_LOCK
            await exec_lock.acquire()
            is_pending: bool = False
            mt5_result: dict[str, Any] = {}
            position_id: Optional[int] = None
            try:
                # R-1: Race condition pre-MT5 position re-check under global execution mutex
                try:
                    re_check_open_count, re_check_pending_orders = await order_store.count_active_exposure(
                        is_paper=is_paper_mode,
                        use_paper_records=False,
                        exclude_order_id=order.id,
                        tx=session,
                    )
                    total_exposure_count = re_check_open_count + re_check_pending_orders
                    max_concurrent = self.settings.get("trading", {}).get("risk", {}).get("max_concurrent_positions", 5)
                    if total_exposure_count >= max_concurrent:
                        elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                        logger.warning(
                            f"[Pre-MT5 Re-check] BLOCKED {symbol}: {total_exposure_count}/{max_concurrent} active positions/orders (open={re_check_open_count}, pending={re_check_pending_orders}, race condition prevented)."
                        )
                        await self._transition_order_state(
                            session,
                            order,
                            OrderStatus.REJECTED,
                            reason=f"Race condition guard: {total_exposure_count} active positions/orders (limit={max_concurrent})",
                        )
                        return make_unexecuted_result(
                            symbol=symbol,
                            analysis_id=analysis.id,
                            decision=decision,
                            sizing=sizing,
                            checks_passed=verdict.checks_passed,
                            checks_failed=verdict.checks_failed + ["pre_mt5_position_recheck"],
                            rejection_reasons=[
                                f"Race condition guard: {re_check_open_count} positions open (limit={max_concurrent}). Position filled between risk check and execution."
                            ],
                            timestamp=start,
                            elapsed_ms=elapsed,
                            mt5_error=None,
                            risk_approved=False,
                        )
                    lock_conflict = (
                        await find_open_symbol_conflict(
                            session,
                            symbol=symbol,
                            req_slot=req_slot,
                            direction=decision,
                            is_paper=is_paper_mode,
                            settings=self.settings,
                        )
                        if total_exposure_count > 0
                        else None
                    )
                    if lock_conflict is not None:
                        elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                        logger.warning(
                            f"[Pre-MT5 Lock Re-check] BLOCKED {symbol}: Slot/paper/hedging conflict (id={lock_conflict})"
                        )
                        await self._transition_order_state(
                            session,
                            order,
                            OrderStatus.REJECTED,
                            reason=f"Mutex slot/hedging guard: conflicting exposure (id={lock_conflict})",
                        )
                        return make_unexecuted_result(
                            symbol=symbol,
                            analysis_id=analysis.id,
                            decision=decision,
                            sizing=sizing,
                            checks_passed=verdict.checks_passed,
                            checks_failed=verdict.checks_failed + ["pre_mt5_duplicate_guard"],
                            rejection_reasons=[
                                f"Duplicate/opposite exposure already active under execution lock (id={lock_conflict})"
                            ],
                            timestamp=start,
                            elapsed_ms=elapsed,
                            mt5_error=None,
                            risk_approved=False,
                        )
                    if total_exposure_count > 0 and (
                        conc_reason := await self._check_concentration_recheck(
                            session,
                            symbol,
                            decision,
                            is_paper_mode,
                            exclude_order_id=getattr(order, "id", None),
                        )
                    ):
                        elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                        logger.warning(f"[Pre-MT5 Lock Re-check] BLOCKED {symbol}: {conc_reason}")
                        await self._transition_order_state(
                            session,
                            order,
                            OrderStatus.REJECTED,
                            reason=f"Race condition concentration guard: {conc_reason}",
                        )
                        return make_unexecuted_result(
                            symbol=symbol,
                            analysis_id=analysis.id,
                            decision=decision,
                            sizing=sizing,
                            checks_passed=verdict.checks_passed,
                            checks_failed=verdict.checks_failed + ["pre_mt5_concentration_recheck"],
                            rejection_reasons=[f"Race condition concentration guard: {conc_reason}"],
                            timestamp=start,
                            elapsed_ms=elapsed,
                            mt5_error=None,
                            risk_approved=False,
                        )
                except Exception as recheck_err:
                    elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                    logger.error(f"Pre-MT5 position re-check failed (Fail-Closed): {recheck_err}")
                    await self._transition_order_state(
                        session,
                        order,
                        OrderStatus.REJECTED,
                        reason=f"Race condition guard query failed (Fail-Closed): {recheck_err}",
                    )
                    return make_unexecuted_result(
                        symbol=symbol,
                        analysis_id=analysis.id,
                        decision=decision,
                        sizing=sizing,
                        checks_passed=verdict.checks_passed,
                        checks_failed=verdict.checks_failed + ["pre_mt5_recheck_exception"],
                        rejection_reasons=[f"Position re-check query failed (Fail-Closed): {recheck_err}"],
                        timestamp=start,
                        elapsed_ms=elapsed,
                        mt5_error=None,
                        risk_approved=False,
                    )

                # Submit order to broker adapter under EffectGate admission with timeout (AGENTS.md §5.4)
                from monika.core.security.device_tokens import (
                    format_node_order_comment,
                    get_or_create_node_identity,
                )

                tagged_comment = format_node_order_comment(
                    get_or_create_node_identity().node_tag,
                    comment,
                )
                try:
                    if self.broker_adapter is None:
                        raise RuntimeError("Broker adapter is not initialized")
                    async with asyncio.timeout(10.0):
                        effect_gate = getattr(self, "effect_gate", None)
                        if effect_gate is None:
                            raise AbortRequested("EffectGate is not initialized — failing closed")
                        mt5_result = await effect_gate.admit(
                            lambda: self.broker_adapter.submit_order(
                                order=order,
                                sl=sl_price,
                                tp=tp_price,
                                comment=tagged_comment,
                                max_spread_multiplier=max_spread_mult,
                            ),
                            context_name=f"order_{order.client_order_id}_{symbol}",
                        )
                except AbortRequested as abort_err:
                    elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                    logger.warning(f"[EffectGate] Order blocked for {symbol}: {abort_err}")
                    await self._transition_order_state(
                        session,
                        order,
                        OrderStatus.ABORT_REQUESTED,
                        reason=f"Effect gate blocked execution: {abort_err}",
                    )
                    await order_store.flush_tx(tx=session)
                    return make_unexecuted_result(
                        symbol=symbol,
                        analysis_id=analysis.id,
                        decision=decision,
                        sizing=sizing,
                        checks_passed=verdict.checks_passed,
                        checks_failed=verdict.checks_failed + ["effect_gate_aborted"],
                        rejection_reasons=[f"Effect gate blocked execution: {abort_err}"],
                        timestamp=start,
                        elapsed_ms=elapsed,
                        mt5_error=str(abort_err),
                        risk_approved=False,
                    )
                except (asyncio.TimeoutError, TimeoutError) as timeout_err:
                    elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                    effect_gate = getattr(self, "effect_gate", None)
                    if effect_gate is not None and hasattr(effect_gate, "require_reconciliation"):
                        effect_gate.require_reconciliation(
                            f"Broker submit_order timeout for {symbol} ({order.client_order_id}): {timeout_err}"
                        )
                    await order_store.flush_tx(tx=session)
                    return make_unexecuted_result(
                        symbol=symbol,
                        analysis_id=analysis.id,
                        decision=decision,
                        sizing=sizing,
                        checks_passed=verdict.checks_passed,
                        checks_failed=["broker_submit_timeout_reconciliation_required"],
                        rejection_reasons=[],
                        timestamp=start,
                        elapsed_ms=elapsed,
                        mt5_error="Broker submission timeout; reconciliation required",
                        risk_approved=True,
                    )

                elapsed, position_id, is_pending = await process_broker_submission_outcome(
                    self,
                    session=session,
                    analysis=analysis,
                    ctx=ctx,
                    order=order,
                    mt5_result=mt5_result,
                    t_override_json=str(t_override_json) if t_override_json else None,
                    order_store=order_store,
                )
            finally:
                exec_lock.release()

            await record_post_execution_plan_and_trajectory(
                self,
                session=session,
                analysis=analysis,
                ctx=ctx,
                mt5_result=mt5_result,
                position_id=position_id,
                is_pending=is_pending,
                skip_trade_plan=skip_trade_plan,
                ana_strat_id=ana_strat_id,
                order_store=order_store,
                broker_gateway=broker_gateway,
            )

        return await build_final_execution_result_and_notify(
            self,
            session=session,
            analysis=analysis,
            ctx=ctx,
            mt5_result=mt5_result,
            position_id=position_id,
            elapsed=elapsed,
        )


AnalysisSubmissionMixin = AnalysisSubmissionComponent
