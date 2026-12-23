# ==============================================================================
# File: application/execution/service/executors/_preplanned_order_helpers.py
# ==============================================================================

"""Deterministic RiskGate evaluation, advisory lock execution, and order settlement helpers for PreplannedOrderComponent."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any, Optional

from monika.domain.risk.portfolio_correlation_gate import (
    check_single_proposal_concentration,
    fetch_open_exposure_positions,
)

if TYPE_CHECKING:
    from monika.application.execution.service.order_executor import ExecutionResult


def _as_finite_float(value: object) -> float | None:
    """Return finite float if value is a real int/float (excluding bool/MagicMock)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        fval = float(value)
        if fval == fval and abs(fval) != float("inf"):
            return fval
    return None


async def evaluate_sizing_via_proposal(
    gate: Any,
    *,
    session: Any,
    symbol: str,
    direction: str,
    sizing: Any,
    account_equity: float | None = None,
    analysis: Any | None = None,
    pair_group_id: str | None = None,
    is_paper: bool | None = None,
) -> Any:
    """Validate execution sizing through the single canonical ``RiskGate.evaluate_proposal()`` entrypoint."""
    from monika.domain.risk.risk_state_manager import RiskVerdict
    from monika.domain.risk.trade_proposal import TradeProposal

    if not sizing or not getattr(sizing, "is_valid", False):
        reasons = list(getattr(sizing, "rejection_reasons", None) or ["Invalid sizing"])
        raw_lots = _as_finite_float(getattr(sizing, "recommended_lots", 0.0)) if sizing else 0.0
        return RiskVerdict(
            approved=False,
            symbol=symbol,
            proposed_lots=raw_lots if raw_lots is not None else 0.0,
            checks_passed=[],
            checks_failed=["sizing_valid"],
            rejection_reasons=reasons,
        )

    entry_raw = _as_finite_float(getattr(sizing, "entry_price", None))
    if entry_raw is None and analysis is not None:
        entry_raw = _as_finite_float(getattr(analysis, "price_at_analysis", None))
    entry_price = entry_raw if entry_raw is not None else 0.0

    sl_raw = _as_finite_float(getattr(sizing, "stop_loss", None))
    if sl_raw is None and analysis is not None:
        sl_raw = _as_finite_float(getattr(analysis, "stop_loss", None))
    stop_loss = sl_raw if sl_raw is not None else 0.0

    tp_raw = _as_finite_float(getattr(sizing, "take_profit", None))
    if tp_raw is None and analysis is not None:
        tp_raw = _as_finite_float(getattr(analysis, "take_profit", None))
    take_profit = tp_raw if tp_raw is not None else 0.0

    lot_raw = _as_finite_float(getattr(sizing, "recommended_lots", None))
    lot_size = lot_raw if lot_raw is not None else 0.0
    raw_meta = getattr(sizing, "metadata", None)
    meta: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    if analysis is not None:
        a_strat = getattr(analysis, "source_strategy_id", None)
        a_dec = getattr(analysis, "decision_source", None)
        if a_strat and "source_strategy_id" not in meta:
            meta["source_strategy_id"] = str(a_strat)
        if a_dec and "decision_source" not in meta:
            meta["decision_source"] = str(a_dec)
    if pair_group_id and "pair_group_id" not in meta:
        meta["pair_group_id"] = pair_group_id

    try:
        proposal = TradeProposal.from_analysis(
            symbol=symbol,
            decision=direction,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            lot_size=lot_size,
            allow_open_tp=not bool(take_profit),
            account_equity=account_equity,
            metadata=meta,
            analysis=analysis,
        )
    except (TypeError, ValueError) as exc:
        return RiskVerdict(
            approved=False,
            symbol=symbol,
            proposed_lots=lot_size,
            checks_passed=[],
            checks_failed=["trade_proposal_invalid"],
            rejection_reasons=[f"Invalid TradeProposal (fail-closed): {exc}"],
        )

    return await gate.evaluate_proposal(
        session=session,
        proposal=proposal,
        account_equity=account_equity,
        analysis=analysis,
        is_paper=is_paper,
        pair_group_id=pair_group_id,
    )


async def evaluate_gate_and_submit_preplanned(
    executor: Any,
    *,
    session: object,
    symbol: str,
    order_plan: dict,
    trigger_id: Optional[int],
    eff_analysis_id: Optional[int],
    decision: str,
    target_price: float,
    current_price: float,
    sl_price: float,
    tp_price: Optional[float],
    order_type: str,
    sizing: Any,
    account_equity: float,
    start: Any,
) -> ExecutionResult:
    """Run RiskGate check, acquire advisory lock, submit order to broker, and persist position."""
    from monika.application.execution.service.executors import preplanned_executor as _pe
    from monika.application.execution.service.order_executor import (
        ExecutionResult,
        mark_analysis_executed,
    )
    from monika.application.execution.service.submission_gateway import OrderSubmissionGateway

    order_store = _pe.resolve_port("execution_order_store", _pe.ExecutionOrderStorePort)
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
    eff_source_strategy = (order_plan.get("source_strategy_id") if isinstance(order_plan, dict) else None) or getattr(
        analysis_obj, "source_strategy_id", None
    )
    eff_decision_source = (order_plan.get("decision_source") if isinstance(order_plan, dict) else None) or getattr(
        analysis_obj, "decision_source", None
    )

    analysis_for_gate = analysis_obj or _pe.AnalysisGateProxy(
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
    verdict = await evaluate_sizing_via_proposal(
        executor.gate,
        session=session,
        symbol=symbol,
        direction=decision,
        sizing=sizing,
        account_equity=account_equity,
        analysis=analysis_for_gate,
        pair_group_id=order_plan.get("pair_group_id"),
        is_paper=bool(getattr(executor, "dry_run", True)),
    )
    if not verdict.approved:
        elapsed = (_pe.clock.now() - start).total_seconds() * 1000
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
        await executor._log_result(session, res, eff_analysis_id)
        return res

    # Run rate throttler outside portfolio/symbol locks
    throttler = getattr(executor, "rate_throttler", None)
    if throttler is not None:
        throttle_verdict = await throttler.wait_and_acquire(timeout=5.0)
        if not throttle_verdict.allowed:
            elapsed = (_pe.clock.now() - start).total_seconds() * 1000
            _pe.logger.warning(f"[RateThrottler] Preplanned order throttled for {symbol}: {throttle_verdict.reason}")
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

    # 4. Canonical portfolio + symbol advisory locks (strict DAG order)
    async with OrderSubmissionGateway.acquire_symbol_locks(
        session, [symbol], include_portfolio_lock=True, auto_release_idempotency=False
    ) as is_locked:
        if not is_locked:
            elapsed = (_pe.clock.now() - start).total_seconds() * 1000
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
            re_check_open_count = await executor._count_open_positions(session)
        except Exception as pos_err:
            elapsed = (_pe.clock.now() - start).total_seconds() * 1000
            _pe.logger.error(f"[PreplannedExecution] Failed to count open positions (Fail-Closed): {pos_err}")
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
        max_concurrent = executor.settings.get("trading", {}).get("risk", {}).get("max_concurrent_positions", 5)
        if re_check_open_count >= max_concurrent:
            elapsed = (_pe.clock.now() - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision=decision,
                sizing=sizing,
                risk_approved=False,
                risk_checks_passed=verdict.checks_passed,
                risk_checks_failed=["max_concurrent_positions_reached"],
                risk_rejection_reasons=[f"Max concurrent positions reached ({re_check_open_count}/{max_concurrent})"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

        eff_is_paper = bool(getattr(executor, "dry_run", True))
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
        req_slot = _pe.resolve_effective_strategy_slot(plan_strat, plan_dec_src)
        dup_id = (
            await _pe.find_open_symbol_conflict(
                session,
                symbol=symbol,
                req_slot=req_slot,
                direction=decision,
                is_paper=eff_is_paper,
                settings=executor.settings,
            )
            if re_check_open_count > 0
            else None
        )
        if dup_id is not None:
            elapsed = (_pe.clock.now() - start).total_seconds() * 1000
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

        from monika.domain.risk.evaluators._council_risk_helpers import check_per_leg_position_cap

        open_exposures = (
            await fetch_open_exposure_positions(session, is_paper=eff_is_paper) if re_check_open_count > 0 else []
        )
        leg_ok, leg_reason = check_per_leg_position_cap(
            open_exposures,
            symbol=symbol,
            source_strategy_id=plan_strat,
            decision_source=plan_dec_src,
            risk_cfg=executor.settings.get("trading", {}).get("risk", {}),
        )
        if not leg_ok:
            elapsed = (_pe.clock.now() - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=symbol,
                analysis_id=eff_analysis_id,
                decision=decision,
                sizing=sizing,
                risk_approved=False,
                risk_checks_passed=verdict.checks_passed,
                risk_checks_failed=verdict.checks_failed + ["per_leg_position_cap"],
                risk_rejection_reasons=[f"Per-leg position cap reached: {leg_reason}"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error=None,
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )
        corr_lim = int(executor.settings.get("trading", {}).get("risk", {}).get("correlation_limit", 3) or 3)
        conc_ok, conc_reason = check_single_proposal_concentration(
            symbol=symbol,
            direction=decision,
            open_positions=open_exposures,
            max_usd_exposure=corr_lim,
            settings=executor.settings,
            source_strategy_id=plan_strat,
            decision_source=plan_dec_src,
        )
        if not conc_ok:
            elapsed = (_pe.clock.now() - start).total_seconds() * 1000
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
        max_spread_mult = executor.settings.get("execution", {}).get("max_spread_multiplier", {}).get(symbol, 10.0)

        planned_price = (
            target_price
            if (
                target_price > 0 and order_type in ("limit", "stop", "buy_limit", "sell_limit", "buy_stop", "sell_stop")
            )
            else (target_price if target_price > 0 else current_price)
        )
        order = _pe.OrderCreator.create_order(
            symbol=symbol,
            order_type=order_type,
            direction=decision,
            requested_price=float(planned_price),
            requested_volume=float(sizing.recommended_lots),
            analysis_id=eff_analysis_id if (eff_analysis_id and analysis_obj is not None) else None,
            is_paper=executor.dry_run,
            source_strategy_id=str(plan_strat) if isinstance(plan_strat, str) else None,
            decision_source=str(plan_dec_src) if isinstance(plan_dec_src, str) else None,
        )
        order.replay_policy = "never"
        order_store.add_record(order, tx=session)
        await executor._transition_order_state(
            session, order, _pe.OrderStatus.PENDING_SUBMIT, reason="Preplanned order initialized"
        )
        await executor._transition_order_state(
            session,
            order,
            _pe.OrderStatus.INTENT_COMMITTED,
            reason="Preplanned order intent committed with replay_policy=never",
            details={"trigger_id": trigger_id, "replay_policy": "never"},
        )
        await order_store.flush_tx(tx=session)
        await executor._transition_order_state(
            session,
            order,
            _pe.OrderStatus.SUBMITTED,
            reason="Submitting preplanned order to broker adapter",
            details={"trigger_id": trigger_id, "adapter": type(executor.broker_adapter).__name__},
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
            _pe.logger.debug(f"Event store emit order.intent failed: {e}")

        # RC-40: Commit Order(SUBMITTED) on file-backed SQLite before broker RPC.
        commit_intent_fn = getattr(order_store, "commit_sqlite_intent_if_durable", None)
        if callable(commit_intent_fn):
            import inspect as _inspect

            ci_res = commit_intent_fn(tx=session)
            if _inspect.isawaitable(ci_res):
                await ci_res

        try:
            if executor.broker_adapter is None:
                raise RuntimeError("Broker adapter is not initialized")
            from monika.core.security.device_tokens import (
                format_node_order_comment,
                get_or_create_node_identity,
            )

            tagged_comment = format_node_order_comment(
                get_or_create_node_identity().node_tag,
                comment,
            )
            effect_gate = getattr(executor, "effect_gate", None)
            if effect_gate is None:
                raise _pe.AbortRequested("EffectGate is not initialized — failing closed")
            async with asyncio.timeout(10.0):
                mt5_result = await effect_gate.admit(
                    lambda: executor.broker_adapter.submit_order(
                        order=order,
                        sl=sl_price,
                        tp=tp_price,
                        comment=tagged_comment,
                        max_spread_multiplier=max_spread_mult,
                    ),
                    context_name=f"preplanned_order_{order.client_order_id}_{symbol}",
                )

            if not mt5_result.get("success"):
                try:
                    from monika.application.execution.service.self_healing_executor import MT5SelfHealingExecutor

                    healer = MT5SelfHealingExecutor(
                        broker_adapter=executor.broker_adapter,
                        mt5_client=getattr(executor.broker_adapter, "mt5_client", None),
                        risk_gate=getattr(executor, "gate", None),
                        effect_gate=effect_gate,
                    )
                    mt5_result = await healer.heal_and_reexecute(
                        order=order,
                        mt5_result=mt5_result,
                        sl=sl_price,
                        tp=tp_price,
                        comment=tagged_comment,
                        max_spread_multiplier=max_spread_mult,
                        atr=getattr(sizing, "atr", None),
                        decision=decision,
                        session=session,
                        account_equity=account_equity,
                        source_strategy_id=order_plan.get("source_strategy_id")
                        if isinstance(order_plan, dict)
                        else None,
                        is_paper=executor.dry_run,
                    )
                except Exception as heal_err:
                    _pe.logger.error(f"[OrderExecutor] Execution reconcile error: {heal_err}")
                    effect_gate.require_reconciliation(
                        f"Preplanned execution reconciliation error for {symbol}: {heal_err}"
                    )
        except (asyncio.TimeoutError, TimeoutError) as timeout_err:
            elapsed = (_pe.clock.now() - start).total_seconds() * 1000
            effect_gate = getattr(executor, "effect_gate", None)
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
        except _pe.AbortRequested as abort_err:
            elapsed = (_pe.clock.now() - start).total_seconds() * 1000
            _pe.logger.warning(f"[EffectGate] Preplanned order blocked for {symbol}: {abort_err}")
            await executor._transition_order_state(
                session,
                order,
                _pe.OrderStatus.ABORT_REQUESTED,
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
                sym_id = _pe.resolve_instrument_identity(order.symbol or getattr(order, "symbol", ""))
                slippage = _pe.SizingCalculator.compute_slippage_pips(
                    float(planned_price), float(exec_price), pip_size=sym_id.pip_size
                )
            else:
                slippage = 0.0

            if is_pending:
                await executor._transition_order_state(
                    session,
                    order,
                    _pe.OrderStatus.ACCEPTED,
                    reason=f"Broker accepted pending order: ticket={mt5_result.get('ticket')}",
                    ticket=mt5_result.get("ticket"),
                    executed_price=exec_price,
                    slippage_pips=slippage,
                    filled_volume=0.0,
                    details={"trigger_id": trigger_id, "order_type": order.order_type, "status": "accepted"},
                )
            elif 0.0 < exec_vol < req_vol:
                await executor._transition_order_state(
                    session,
                    order,
                    _pe.OrderStatus.PARTIALLY_FILLED,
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
                await executor._transition_order_state(
                    session,
                    order,
                    _pe.OrderStatus.FILLED,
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
                or bool(mt5_result.get("ambiguous"))
                or str(mt5_result.get("status") or "").strip().upper().startswith("AMBIGUOUS")
                or retcode in (-1, 10011, 10012, 10031)
                or any(
                    tok in err_text.lower()
                    for tok in (
                        "timeout",
                        "timed out",
                        "disconnect",
                        "connection",
                        "network",
                        "already in flight",
                        "gateway error 502",
                        "gateway error 503",
                        "gateway error 504",
                        "gateway error 409",
                        "ambiguous",
                    )
                )
            )
            if is_ambiguous:
                effect_gate = getattr(executor, "effect_gate", None)
                if effect_gate is not None and hasattr(effect_gate, "require_reconciliation"):
                    effect_gate.require_reconciliation(
                        f"Ambiguous preplanned broker result for {symbol} ({order.client_order_id}): {err_text or retcode}"
                    )
                _pe.logger.error(
                    "[OrderExecutor] Ambiguous preplanned broker result for %s (%s); keeping order in SUBMITTED.",
                    symbol,
                    order.client_order_id,
                )
            else:
                await executor._transition_order_state(
                    session,
                    order,
                    _pe.OrderStatus.REJECTED,
                    reason=err_text or "Broker order rejected",
                )

        elapsed = (_pe.clock.now() - start).total_seconds() * 1000
        position_id = None
        if mt5_result.get("success"):
            if not is_pending:
                if eff_analysis_id and analysis_obj is not None:
                    mark_analysis_executed(eff_analysis_id, bool(getattr(executor, "dry_run", True)))
                    position_id = await executor._save_position(
                        session=session,
                        analysis=analysis_obj,
                        sizing=sizing,
                        mt5_result=mt5_result,
                        order_id=order.id,
                    )
                else:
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
                            "opened_at": _pe.clock.now(),
                            "status": "open",
                            "is_paper": executor.dry_run,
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
        await executor._log_result(session, exec_res, eff_analysis_id)
        return exec_res
