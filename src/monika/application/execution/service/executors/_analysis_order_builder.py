# ==============================================================================
# File: application/execution/service/executors/_analysis_order_builder.py
# ==============================================================================

"""
Evidence-first pre-trade assertions, broker submission response transitions,
position persistence with orphan rollback protection, multi-phase 30/70 TradePlan
creation, trajectory logging, and notification dispatch for AnalysisSubmissionComponent.
"""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional, Tuple

from monika.application.analytics.paper_tracker import PaperTracker
from monika.core.risk.quant_scorecard import extract_quant_scorecard
from monika.domain.entities.order_status import OrderStatus
from monika.domain.execution.sizing_calculator import SizingCalculator
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort

if TYPE_CHECKING:
    from monika.application.execution.service.executors.analysis_preflight import PreflightContext
    from monika.application.execution.service.order_executor import ExecutionResult

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")


def make_unexecuted_result(
    *,
    symbol: str,
    analysis_id: Any,
    decision: str,
    sizing: Any,
    checks_passed: list[str],
    checks_failed: list[str],
    rejection_reasons: list[str],
    timestamp: datetime,
    elapsed_ms: float = 0,
    mt5_error: Optional[str] = None,
    risk_approved: bool = False,
) -> ExecutionResult:
    """Construct a non-executed ExecutionResult for pre-trade or submission rejections."""
    from monika.application.execution.service.order_executor import ExecutionResult

    return ExecutionResult(
        symbol=symbol,
        analysis_id=analysis_id,
        decision=decision,
        sizing=sizing,
        risk_approved=risk_approved,
        risk_checks_passed=checks_passed,
        risk_checks_failed=checks_failed,
        risk_rejection_reasons=rejection_reasons,
        executed=False,
        mt5_ticket=None,
        executed_price=None,
        executed_lots=None,
        mt5_error=mt5_error,
        position_id=None,
        timestamp=timestamp,
        elapsed_ms=elapsed_ms,
    )


async def verify_pre_trade_evidence_assertions(
    self: Any,
    *,
    session: object,
    analysis: Any,
    ctx: PreflightContext,
) -> Optional[ExecutionResult]:
    """Run Pilar 4 evidence-first pre-trade assertions if enabled; return failure ExecutionResult or None."""
    from monika.application.execution.service.order_executor import ExecutionResult

    start = ctx.start
    symbol = ctx.symbol
    decision = ctx.decision
    sizing = ctx.sizing
    verdict = ctx.verdict
    entry_price = ctx.entry_price
    sl_price = ctx.sl_price
    tp_price = ctx.tp_price

    # Pilar 4: Evidence-First Pre-Trade Assertions
    verifier_enabled = self.settings.get("trading", {}).get("risk", {}).get("confluence_verifier_enabled", False)
    if verifier_enabled and hasattr(self, "evidence_verifier") and self.evidence_verifier:
        try:
            key_evidence = []
            raw_ev = getattr(analysis, "key_evidence", None)
            if raw_ev:
                if isinstance(raw_ev, list):
                    key_evidence = raw_ev
                elif isinstance(raw_ev, str):
                    try:
                        key_evidence = json.loads(raw_ev)
                    except Exception:
                        key_evidence = [s.strip() for s in raw_ev.split("\n") if s.strip()]
            if not key_evidence:
                cf_raw = getattr(analysis, "confluence_factors_json", None) or getattr(
                    analysis, "confluence_factors", None
                )
                if cf_raw:
                    if isinstance(cf_raw, list):
                        key_evidence = cf_raw
                    elif isinstance(cf_raw, str):
                        try:
                            key_evidence = json.loads(cf_raw)
                        except Exception:
                            key_evidence = [s.strip() for s in cf_raw.split("\n") if s.strip()]
            if not key_evidence:
                rat = getattr(analysis, "rationale", "") or ""
                key_evidence = [s.strip() for s in rat.split(".") if len(s.strip()) > 10][:3]

            from monika.application.execution.service.executors import analysis_submission as _as_mod

            quant_scorecard = _as_mod.extract_quant_scorecard(analysis)
            signal_dict = {
                "symbol": symbol,
                "decision": decision,
                "entry_price": entry_price,
                "stop_loss": sl_price,
                "take_profit": tp_price,
                "confidence": analysis.confidence,
                "confluence_score": analysis.confluence_score,
                "priced_in_score": analysis.priced_in_score,
                "invalidation": getattr(analysis, "invalidation_condition", None)
                or analysis.invalidation
                or str(analysis.invalidation_price or ""),
                "key_evidence": key_evidence,
                "confluence_factors_json": key_evidence,
                "rationale": getattr(analysis, "rationale", ""),
                "decision_source": getattr(analysis, "decision_source", None),
                "source_strategy_id": getattr(analysis, "source_strategy_id", None),
            }
            if quant_scorecard is not None:
                signal_dict["quant_scorecard"] = quant_scorecard
            passed, assertions_failed = await self.evidence_verifier.pre_trade_assertions(signal_dict, session=session)
            if not passed:
                elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                logger.warning(f"Pre-trade assertions failed for {symbol}: {assertions_failed}")
                return make_unexecuted_result(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=sizing,
                    checks_passed=verdict.checks_passed,
                    checks_failed=verdict.checks_failed + ["evidence_first_assertions"],
                    rejection_reasons=assertions_failed,
                    timestamp=start,
                    elapsed_ms=elapsed,
                    mt5_error=None,
                    risk_approved=False,
                )
        except Exception as ev_err:
            elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
            logger.error(f"Pre-trade assertions error for {symbol} (fail-closed): {ev_err}")
            return make_unexecuted_result(
                symbol=symbol,
                analysis_id=analysis.id,
                decision=decision,
                sizing=sizing,
                checks_passed=verdict.checks_passed,
                checks_failed=verdict.checks_failed + ["evidence_first_assertions_error"],
                rejection_reasons=[f"Pre-trade assertions error (fail-closed): {ev_err}"],
                timestamp=start,
                elapsed_ms=elapsed,
                mt5_error=None,
                risk_approved=False,
            )
    return None


async def process_broker_submission_outcome(
    self: Any,
    *,
    session: object,
    analysis: Any,
    ctx: PreflightContext,
    order: Any,
    mt5_result: dict[str, Any],
    t_override_json: Optional[str],
    order_store: ExecutionOrderStorePort,
) -> Tuple[float, Optional[int], bool]:
    """Transition order state from broker result, persist position/paper-trade, and dispatch post-trade plugins."""
    from monika.application.execution.service.order_executor import (
        AgentNotifier,
        mark_analysis_executed,
    )

    start = ctx.start
    symbol = ctx.symbol
    decision = ctx.decision
    sizing = ctx.sizing
    entry_price = ctx.entry_price

    is_pending: bool = False
    slippage: float = 0.0
    if mt5_result.get("success"):
        status_returned = mt5_result.get("status")
        is_pending = status_returned in ("accepted", "pending") or (
            (order.order_type or "").upper() in ("LIMIT", "STOP", "BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP")
            and float(mt5_result.get("executed_volume", 0.0)) == 0.0
        )
        exec_vol = float(mt5_result.get("executed_volume", 0.0))
        req_vol = float(order.requested_volume)

        reported_slippage = mt5_result.get("slippage_pips")
        exec_price = mt5_result.get("price")
        if reported_slippage is not None:
            slippage = float(reported_slippage)
        elif exec_price is not None and entry_price:
            from monika.domain.market.instrument_identity import resolve_instrument_identity

            sym_id = resolve_instrument_identity(order.symbol or symbol)
            slippage = SizingCalculator.compute_slippage_pips(
                float(entry_price), float(exec_price), pip_size=sym_id.pip_size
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
                details={"analysis_id": analysis.id, "order_type": order.order_type, "status": "accepted"},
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
                    "analysis_id": analysis.id,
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
                details={"analysis_id": analysis.id, "order_type": order.order_type, "status": "filled"},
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
            or any(tok in err_text.lower() for tok in ("timeout", "timed out", "disconnect", "connection", "network"))
        )
        if is_ambiguous:
            effect_gate = getattr(self, "effect_gate", None)
            if effect_gate is not None and hasattr(effect_gate, "require_reconciliation"):
                effect_gate.require_reconciliation(
                    f"Ambiguous broker result for {symbol} ({order.client_order_id}): {err_text or retcode}"
                )
            logger.error(
                "[OrderExecutor] Ambiguous broker result for %s (%s); keeping order in SUBMITTED for reconciliation.",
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

    elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000

    # Step 4: Persist position to database if order is directly filled (market order)
    position_id = None
    if mt5_result.get("success"):
        # Update mode-scoped executed cache upon successful MT5 placement (Cache-Before-Commit pattern)
        mark_analysis_executed(analysis.id, bool(getattr(self, "dry_run", True)))

        if not is_pending:
            try:
                position_id = await self._save_position(
                    session=session,
                    analysis=analysis,
                    sizing=sizing,
                    mt5_result=mt5_result,
                    order_id=order.id,
                )
                if position_id is None:
                    raise RuntimeError(f"Failed to persist position to DB for ticket {mt5_result.get('ticket')}")
                await order_store.commit_tx(tx=session)
            except Exception as db_err:
                logger.critical(f"DB save failed after MT5 order {mt5_result.get('ticket')}. CLOSING orphan position.")
                orphan_ticket = mt5_result.get("ticket")
                try:
                    if not self.dry_run and orphan_ticket is not None:
                        if hasattr(self, "broker_adapter") and self.broker_adapter:
                            await self.broker_adapter.close_position(int(orphan_ticket))
                        else:
                            await self.mt5.close_position(int(orphan_ticket))
                except Exception as close_err:
                    await AgentNotifier().send_critical(
                        f"ORPHAN TRADE: ticket={orphan_ticket} {symbol}. DB and close both failed!"
                    )
                raise

            # Buka record paper trade untuk pelacakan (berlaku untuk dry-run & live)
            try:
                paper_tracker = PaperTracker(self.settings)
                eff_risk_pct = sizing.risk_percent
                fill_px = mt5_result.get("price") or entry_price
                await paper_tracker.open_paper_trade(
                    session,
                    analysis,
                    risk_pct=eff_risk_pct,
                    entry_price=float(fill_px) if fill_px is not None else None,
                    requested_lot=float(sizing.recommended_lots),
                    trailing_override_json=str(t_override_json) if t_override_json else None,
                    entry_price_is_fill=(mt5_result.get("price") is not None),
                )
            except Exception as e:
                logger.debug(f"Paper trade open failed (non-fatal): {e}")
        else:
            # Buka record paper trade pending untuk pelacakan (berlaku untuk dry-run & live)
            try:
                paper_tracker = PaperTracker(self.settings)
                eff_risk_pct = sizing.risk_percent
                pending_type = "limit" if "LIMIT" in (order.order_type or "").upper() else "trigger"
                await paper_tracker.open_paper_trade(
                    session,
                    analysis,
                    risk_pct=eff_risk_pct,
                    entry_price=float(entry_price),
                    entry_type=pending_type,
                    requested_lot=float(sizing.recommended_lots),
                    trailing_override_json=str(t_override_json) if t_override_json else None,
                )
            except Exception as e:
                logger.debug(f"Paper trade open (pending) failed (non-fatal): {e}")
            await order_store.commit_tx(tx=session)

        # Dispatch post-trade inspection plugins on successful order acknowledgement
        try:
            from monika.domain.risk.risk_rule_plugin import ModularRiskRegistry

            await ModularRiskRegistry.get_instance().run_post_trade_inspections(
                session=session,
                deal_data={
                    "symbol": symbol,
                    "direction": decision,
                    "ticket": mt5_result.get("ticket"),
                    "requested_price": entry_price,
                    "executed_price": mt5_result.get("price"),
                    "requested_lots": sizing.recommended_lots,
                    "executed_volume": mt5_result.get("executed_volume"),
                    "slippage_pips": slippage,
                    "elapsed_ms": elapsed,
                    "is_pending": is_pending,
                    "is_paper": self.dry_run,
                    "analysis_id": getattr(analysis, "id", None),
                },
            )
        except Exception as plugin_err:
            logger.debug(f"Post-trade plugin dispatch note (non-fatal): {plugin_err}")
    return elapsed, position_id, is_pending


async def record_post_execution_plan_and_trajectory(
    self: Any,
    *,
    session: object,
    analysis: Any,
    ctx: PreflightContext,
    mt5_result: dict[str, Any],
    position_id: Optional[int],
    is_pending: bool,
    skip_trade_plan: bool,
    ana_strat_id: Any,
    order_store: ExecutionOrderStorePort,
    broker_gateway: BrokerGatewayPort,
) -> None:
    """Create 30/70 multi-phase TradePlan, log AI decision, run zero-trust reconciliation, and record trajectory."""
    from monika.application.execution.service.order_executor import AgentNotifier

    symbol = ctx.symbol
    decision = ctx.decision
    sizing = ctx.sizing
    entry_price = ctx.entry_price
    sl_price = ctx.sl_price
    tp_price = ctx.tp_price

    # Post-execution recording only if broker execution was successful
    if mt5_result.get("success", False):
        # Stateful Multi-Phase Trade Plan (Probe 30%, Runner 70%) — skipped when profile strategy handles exit
        if skip_trade_plan:
            logger.info(
                f"[{symbol}] Skipping 30/70 TradePlan for {ana_strat_id or 'strategy'} (custom trailing_override active)."
            )
        else:
            try:
                from monika.domain.risk.position_math import round_lots_down
                from monika.domain.risk.position_sizing import get_instrument_spec

                spec = get_instrument_spec(symbol)
                lot_step = spec.lot_step if spec and spec.lot_step > 0 else 0.01
                min_lot = spec.min_lot if spec and spec.min_lot > 0 else 0.01
                price_digits = spec.digits if spec and spec.digits >= 0 else 5

                raw_lots = float(sizing.recommended_lots or 0.0)
                total_lots = raw_lots if math.isfinite(raw_lots) and raw_lots > 0 else 0.0
                if total_lots <= min_lot:
                    probe_lots = round_lots_down(total_lots, lot_step)
                    runner_lots = 0.0
                else:
                    probe_lots = round_lots_down(max(min_lot, total_lots * 0.30), lot_step)
                    runner_lots = round_lots_down(max(0.0, total_lots - probe_lots), lot_step)

                atr_val = await order_store.get_latest_h1_atr(symbol, tx=session)

                if not atr_val or atr_val <= 0:
                    atr_val = entry_price * 0.005

                tp1_price = round(
                    entry_price + (1.0 * atr_val) if decision == "buy" else entry_price - (1.0 * atr_val),
                    price_digits,
                )
                tp2_price = tp_price or round(
                    entry_price + (2.0 * atr_val) if decision == "buy" else entry_price - (2.0 * atr_val),
                    price_digits,
                )

                plan_status = "PENDING_PROBE" if is_pending else "CONFIRMED_SCALE_IN"
                leg_status = "pending" if is_pending else "filled"
                leg_actual_entry = None if is_pending else entry_price
                leg_filled_at = None if is_pending else datetime.now(timezone.utc)

                plan_fields: dict[str, object] = {
                    "analysis_id": analysis.id,
                    "symbol": symbol,
                    "direction": decision,
                    "status": plan_status,
                    "entry_price": entry_price,
                    "stop_loss": sl_price,
                    "take_profit": tp_price,
                    "take_profit_1": tp1_price,
                    "take_profit_2": tp2_price,
                    "total_volume": total_lots,
                    "atr_at_creation": atr_val,
                    "notes": f"Multi-phase trade plan: probe={probe_lots}L (30%), runner={runner_lots}L (70%), TP1={tp1_price}",
                }

                def _build_leg(leg_type: str, vol: float, tp_val: Optional[float]) -> dict[str, object]:
                    return {
                        "leg_type": leg_type,
                        "volume": vol,
                        "target_entry": entry_price,
                        "actual_entry": leg_actual_entry,
                        "stop_loss": sl_price,
                        "take_profit": tp_val,
                        "ticket_id": mt5_result.get("ticket"),
                        "position_id": position_id,
                        "status": leg_status,
                        "filled_at": leg_filled_at,
                    }

                legs_to_add: list[dict[str, object]] = [_build_leg("probe", probe_lots, tp1_price)]
                if runner_lots > 0:
                    legs_to_add.append(_build_leg("runner", runner_lots, tp2_price))
                plan_id = await order_store.create_trade_plan_with_legs(
                    plan_fields,
                    legs_to_add,
                    tx=session,
                )
                logger.info(
                    f"[{symbol}] Created TradePlan #{plan_id}: probe={probe_lots}L (30%), runner={runner_lots}L (70%)"
                )
            except Exception as tp_err:
                logger.debug(f"TradePlan creation non-fatal: {tp_err}")

        # Log AI Decision (Real Trade)
        try:
            from monika.application.analysis.memory.decision_log import DecisionLogger

            await DecisionLogger.log_decision(
                session=session,
                analysis_id=analysis.id,
                symbol=symbol,
                decision=decision,
                confidence=analysis.confidence or 0.0,
                confluence_score=analysis.confluence_score,
                rationale=analysis.rationale or "",
            )
        except Exception as e:
            logger.debug(f"Failed to log AI decision: {e}")

        # Zero-Trust Verification & Trajectory Logging (Pilar 4 & Pilar 5)
        try:
            is_dry_exec = bool(getattr(self, "dry_run", False) or mt5_result.get("dry_run"))
            if not is_dry_exec and broker_gateway.is_live_terminal_broker(self.broker_adapter):
                verif_res = await self.evidence_verifier.post_execution_reconciliation(
                    mt5_result, mt5_client=self.mt5, session=session
                )
                if verif_res and not verif_res.get("verified", True):
                    issues = verif_res.get("issues", [])
                    logger.error(f"[{symbol}] Zero-Trust verification flagged issues post-execution: {issues}")
                    try:
                        await AgentNotifier().send_warning(
                            f"[PERINGATAN] <b>Execution Verification Flagged</b>\n"
                            f"Symbol: {symbol} Ticket: {mt5_result.get('ticket')}\n"
                            f"Issues: {'; '.join(issues)}"
                        )
                    except Exception as exc:
                        logger.debug("[%s] Zero-Trust execution verification notification failed: %s", symbol, exc)

            spec_out = {}
            spec_biases = getattr(analysis, "specialist_biases_json", None)
            if isinstance(spec_biases, str):
                try:
                    spec_out = json.loads(spec_biases)
                except Exception as exc:
                    logger.debug("[%s] Ignoring invalid specialist_biases_json: %s", symbol, exc)

            fund_brief = {}
            if getattr(analysis, "brief_id", None):
                fund_brief = {"brief_id": analysis.brief_id}

            deb_verdict = {}
            if getattr(analysis, "debate_verdict", None):
                deb_verdict = {
                    "verdict": analysis.debate_verdict,
                    "bull_thesis": getattr(analysis, "debate_bull_thesis", None),
                    "bear_dissent": getattr(analysis, "debate_bear_dissent", None),
                    "reason": getattr(analysis, "debate_reason", None),
                }

            self.trajectory_logger.log_trajectory(
                symbol=symbol,
                decision=decision,
                ticket=mt5_result.get("ticket"),
                fundamental_brief=fund_brief,
                specialist_outputs=spec_out,
                debate_verdict=deb_verdict,
                risk_decision={
                    "approved": True,
                    "lots": sizing.recommended_lots,
                    "ticket": mt5_result.get("ticket"),
                },
                execution_details=mt5_result,
            )
        except Exception as verif_err:
            logger.debug(f"Verification/Trajectory logging non-fatal error: {verif_err}")

        # Update timestamp eksekusi sukses terakhir
        try:
            exec_key = "last_successful_execution"
            exec_info = json.dumps(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "symbol": symbol,
                    "direction": decision,
                    "lots": sizing.recommended_lots,
                }
            )
            await order_store.upsert_config_value(exec_key, exec_info, tx=session)
            await order_store.commit_tx(tx=session)
        except Exception as e:
            logger.debug(f"Failed to update last_successful_execution (non-fatal): {e}")


async def build_final_execution_result_and_notify(
    self: Any,
    *,
    session: object,
    analysis: Any,
    ctx: PreflightContext,
    mt5_result: dict[str, Any],
    position_id: Optional[int],
    elapsed: float,
) -> ExecutionResult:
    """Assemble final ExecutionResult, log result to DB, dispatch notifications, and prune cache."""
    from monika.application.execution.service.order_executor import (
        AgentNotifier,
        ExecutionResult,
        _prune_executed_analysis_ids,
    )

    start = ctx.start
    symbol = ctx.symbol
    decision = ctx.decision
    sizing = ctx.sizing
    verdict = ctx.verdict

    result = ExecutionResult(
        symbol=symbol,
        analysis_id=analysis.id,
        decision=decision,
        sizing=sizing,
        risk_approved=True,
        risk_checks_passed=verdict.checks_passed,
        risk_checks_failed=verdict.checks_failed,
        risk_rejection_reasons=[],
        executed=mt5_result.get("success", False),
        mt5_ticket=mt5_result.get("ticket"),
        executed_price=mt5_result.get("price"),
        executed_lots=sizing.recommended_lots if mt5_result.get("success") else None,
        mt5_error=mt5_result.get("error"),
        position_id=position_id,
        timestamp=start,
        elapsed_ms=elapsed,
    )

    await self._log_result(session, result, analysis.id)

    if result.executed:
        logger.info(f"TRADE PLACED: {result.summary()}")
        is_paper_exec = bool(getattr(self, "dry_run", False) or mt5_result.get("dry_run"))
        try:
            from monika.application.graph.nodes.risk.proposal_notifier import send_execution_notification

            await send_execution_notification(analysis, result, is_paper=is_paper_exec)
        except Exception as e:
            logger.error(f"Failed to dispatch institutional execution card: {e}", exc_info=True)
            try:
                notifier = AgentNotifier()
                broker_status = (
                    f"Simulated Paper Fill (Mock Ticket: <code>{result.mt5_ticket}</code>)"
                    if is_paper_exec
                    else f"Filled on MT5 (Ticket: <code>{result.mt5_ticket}</code>)"
                )
                msg = (
                    f"<b>[AUTO-EXECUTION] {result.symbol} — {result.decision.upper()}</b>\n\n"
                    f"<b>Execution & Parameters:</b>\n"
                    f"• <b>Action:</b> {result.decision.upper()}\n"
                    f"• <b>Broker Status:</b> {broker_status}\n"
                    f"• <b>Volume:</b> {result.executed_lots} lots\n"
                    f"• <b>Entry:</b> <code>{result.executed_price}</code>\n\n"
                    f"<i>Use <code>/close {result.mt5_ticket}</code> to terminate this position early.</i>"
                )
                await notifier.send_info(msg)
            except Exception as fb_err:
                logger.debug(f"Fallback notification failed: {fb_err}")
    else:
        logger.error(f"TRADE FAILED: {result.summary()}")
        try:
            notifier = AgentNotifier()
            await notifier.send_warning(f"<b>[TRADE FAILED]</b>\n{result.summary()}")
        except Exception as e:
            logger.error(f"Failed to notify trade failure: {e}")
    _prune_executed_analysis_ids()

    return result
