# ==============================================================================
# File: application/execution/service/executors/proposal_executor.py
# ==============================================================================

"""
TradeProposal financial fortress executor mixin.
Handles admission validation, idempotency guards, and plugin waterfall hooks.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Optional

import monika.core.primitives.clock as clock
from monika.core.container import resolve_port
from monika.application.execution.service.base import _ExecutionServiceBase
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort

if TYPE_CHECKING:
    from monika.application.execution.service.order_executor import ExecutionResult

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")


class ProposalOrderComponent(_ExecutionServiceBase):
    """Mixin for executing immutable TradeProposal objects through Fortress gate."""

    async def execute_proposal(
        self,
        session: object,
        proposal: Any,
        account_equity: Optional[float] = None,
        is_backtest: bool = False,
    ) -> ExecutionResult:
        """
        PR-14: Financial Fortress entrypoint executing an immutable TradeProposal.
        First validates the proposal via FortressAdmissionValidator and RiskGate.evaluate_proposal.
        If admitted and approved, executes order.
        """
        from monika.application.execution.service.order_executor import ExecutionResult

        start = clock.now()
        from monika.application.agent.estop import get_estop_details, is_estop_active

        if is_estop_active():
            estop_info = get_estop_details() or {}
            reason = estop_info.get("reason", "ESTOP sentinel active")
            logger.critical(f"[ESTOP] execute_proposal blocked for {proposal.symbol}: {reason}")
            elapsed = (clock.now() - start).total_seconds() * 1000
            return ExecutionResult(
                symbol=proposal.symbol,
                analysis_id=proposal.metadata.get("analysis_id")
                if hasattr(proposal, "metadata") and proposal.metadata
                else getattr(proposal, "id", None),
                decision=proposal.direction.lower() if hasattr(proposal, "direction") else "hold",
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["estop_active"],
                risk_rejection_reasons=[f"ESTOP is active: {reason}"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error="ESTOP_ACTIVE",
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

        from monika.domain.risk.trade_proposal import FortressAdmissionValidator

        admitted, rejections = FortressAdmissionValidator.validate_proposal(
            proposal,
            is_backtest=is_backtest,
        )
        if not admitted:
            elapsed = (clock.now() - start).total_seconds() * 1000
            logger.warning(f"[{proposal.symbol}] execute_proposal rejected by Fortress: {rejections}")
            return ExecutionResult(
                symbol=proposal.symbol,
                analysis_id=proposal.metadata.get("analysis_id"),
                decision=proposal.direction.lower(),
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["fortress_admission"],
                risk_rejection_reasons=rejections,
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error="Fortress admission rejection",
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

        # PR-15: Acquire idempotency lock to prevent duplicate order placement
        guard = (
            getattr(self, "idempotency_guard", None)
            or resolve_port("broker_gateway_port", BrokerGatewayPort).idempotency
        )
        idem_key = guard.generate_key(
            symbol=proposal.symbol,
            direction=proposal.direction,
            entry_price=proposal.entry_price,
            analysis_id=proposal.metadata.get("analysis_id"),
            proposal_id=getattr(proposal, "proposal_id", None),
        )
        lock_acquired, reject_msg = await guard.acquire_lock(
            key=idem_key,
            symbol=proposal.symbol,
            direction=proposal.direction,
        )
        if not lock_acquired:
            elapsed = (clock.now() - start).total_seconds() * 1000
            logger.warning(f"[{proposal.symbol}] Duplicate order blocked by IdempotencyGuard: {reject_msg}")
            return ExecutionResult(
                symbol=proposal.symbol,
                analysis_id=proposal.metadata.get("analysis_id"),
                decision=proposal.direction.lower(),
                sizing=None,
                risk_approved=False,
                risk_checks_passed=[],
                risk_checks_failed=["idempotency_blocked"],
                risk_rejection_reasons=[reject_msg or "Duplicate order blocked"],
                executed=False,
                mt5_ticket=None,
                executed_price=None,
                executed_lots=None,
                mt5_error="Duplicate order blocked by IdempotencyGuard",
                position_id=None,
                timestamp=start,
                elapsed_ms=elapsed,
            )

        meta = proposal.metadata if hasattr(proposal, "metadata") and isinstance(proposal.metadata, dict) else {}
        ana_obj = getattr(proposal, "analysis", None)
        analysis_id = meta.get("analysis_id") or getattr(ana_obj, "id", None)
        priced_in_score = meta.get("priced_in_score") or getattr(ana_obj, "priced_in_score", None)
        pair_group_id = meta.get("pair_group_id") or getattr(ana_obj, "pair_group_id", None)
        source_strategy_id = (
            getattr(proposal, "source_strategy_id", None)
            or meta.get("source_strategy_id")
            or getattr(ana_obj, "source_strategy_id", None)
        )
        decision_source = (
            getattr(proposal, "decision_source", None)
            or meta.get("decision_source")
            or getattr(ana_obj, "decision_source", None)
        )
        trailing_override_json = (
            getattr(ana_obj, "_trailing_override_json", None)
            or meta.get("trailing_override_json")
            or (json.dumps(meta["trailing_override"]) if isinstance(meta.get("trailing_override"), dict) else None)
            or (
                json.dumps(proposal.trailing_override)
                if isinstance(getattr(proposal, "trailing_override", None), dict)
                else None
            )
        )

        order_plan = {
            "symbol": proposal.symbol,
            "decision": proposal.direction.lower(),
            "entry_price": proposal.entry_price,
            "stop_loss": proposal.stop_loss,
            "take_profit": proposal.take_profit,
            "lot_size": proposal.lot_size,
            "confluence_score": int(proposal.confluence_score),
            "priced_in_score": priced_in_score,
            "analysis_id": analysis_id,
            "pair_group_id": pair_group_id,
            "source_strategy_id": source_strategy_id,
            "decision_source": decision_source,
            "trailing_override_json": str(trailing_override_json) if trailing_override_json else None,
            "client_order_id": idem_key,
        }

        lock_settled = False
        dispatched_to_preplanned = False
        try:
            # Mandatory RiskGate proposal check before admission
            risk_gate = getattr(self, "gate", None) or getattr(self, "risk_gate", None)
            if risk_gate is None or not hasattr(risk_gate, "evaluate_proposal"):
                lock_settled = True
                await guard.release_lock(idem_key)
                elapsed = (clock.now() - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=proposal.symbol,
                    analysis_id=analysis_id,
                    decision=proposal.direction.lower(),
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=[],
                    risk_checks_failed=["risk_gate_unavailable"],
                    risk_rejection_reasons=["RiskGate unavailable for TradeProposal evaluation (fail-closed)"],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error="RiskGate unavailable",
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )

            prop_verdict = await risk_gate.evaluate_proposal(
                session,
                proposal,
                account_equity=account_equity or getattr(proposal, "account_equity", None),
                is_paper=getattr(self, "dry_run", True),
            )
            if not getattr(prop_verdict, "approved", False):
                lock_settled = True
                await guard.release_lock(idem_key)
                elapsed = (clock.now() - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=proposal.symbol,
                    analysis_id=analysis_id,
                    decision=proposal.direction.lower(),
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=list(getattr(prop_verdict, "checks_passed", []) or []),
                    risk_checks_failed=list(getattr(prop_verdict, "checks_failed", []) or ["risk_gate_rejected"]),
                    risk_rejection_reasons=list(
                        getattr(prop_verdict, "rejection_reasons", []) or ["RiskGate rejected"]
                    ),
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error="RiskGate rejected proposal",
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )

            # Pre-order waterfall hook (veto-only, fail-closed on hook failure; never mutates order_plan)
            try:
                from monika.application.plugins.engine.engine import get_plugin_engine

                engine = get_plugin_engine()
                if engine:
                    allowed, veto_reason = await engine.emit_waterfall(
                        "pre_order",
                        dict(order_plan),
                        proposal=proposal,
                        symbol=proposal.symbol,
                    )
                    if not allowed:
                        lock_settled = True
                        await guard.release_lock(idem_key)
                        elapsed = (clock.now() - start).total_seconds() * 1000
                        logger.warning(f"[{proposal.symbol}] Pre-order vetoed by plugin hook: {veto_reason}")
                        return ExecutionResult(
                            symbol=proposal.symbol,
                            analysis_id=analysis_id,
                            decision=proposal.direction.lower(),
                            sizing=None,
                            risk_approved=False,
                            risk_checks_passed=[],
                            risk_checks_failed=["plugin_hook_veto"],
                            risk_rejection_reasons=[str(veto_reason)],
                            executed=False,
                            mt5_ticket=None,
                            executed_price=None,
                            executed_lots=None,
                            mt5_error=f"Plugin hook veto: {veto_reason}",
                            position_id=None,
                            timestamp=start,
                            elapsed_ms=elapsed,
                        )
            except Exception as hook_err:
                lock_settled = True
                await guard.release_lock(idem_key)
                elapsed = (clock.now() - start).total_seconds() * 1000
                logger.error(f"[OrderExecutor] pre_order hook error (failing closed): {hook_err}")
                return ExecutionResult(
                    symbol=proposal.symbol,
                    analysis_id=analysis_id,
                    decision=proposal.direction.lower(),
                    sizing=None,
                    risk_approved=False,
                    risk_checks_passed=[],
                    risk_checks_failed=["plugin_hook_error"],
                    risk_rejection_reasons=[f"Plugin pre_order hook failed: {hook_err}"],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=f"Plugin hook error: {hook_err}",
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                )

            dispatched_to_preplanned = True
            res = await self.execute_preplanned_order(
                session=session,
                symbol=proposal.symbol,
                order_plan=order_plan,
                analysis_id=proposal.metadata.get("analysis_id"),
                account_equity=account_equity or proposal.account_equity,
            )

            # Post-order hook
            try:
                from monika.application.plugins.engine.engine import get_plugin_engine

                engine = get_plugin_engine()
                if engine:
                    await engine.emit_hook("post_order", result=res, order_plan=order_plan, proposal=proposal)
            except Exception as hook_err:
                logger.debug(f"[OrderExecutor] post_order hook notice: {hook_err}")

            from monika.application.execution.service.submission_gateway import OrderSubmissionGateway

            lock_settled = True
            checks_failed = list(getattr(res, "risk_checks_failed", []) or [])
            is_ambiguous = (
                "broker_submit_timeout_reconciliation_required" in checks_failed
                or OrderSubmissionGateway.is_ambiguous_result({"error": res.mt5_error or ""})
            )
            if res.executed:
                await OrderSubmissionGateway.mark_idempotency_completed(guard, idem_key, ticket=res.mt5_ticket)
            elif is_ambiguous:
                await OrderSubmissionGateway.mark_idempotency_ambiguous(
                    guard, idem_key, res.mt5_error or "Ambiguous proposal execution outcome"
                )
            elif not res.risk_approved:
                await OrderSubmissionGateway.release_idempotency_if_unsettled(guard, idem_key)
            else:
                await OrderSubmissionGateway.mark_idempotency_failed(
                    guard, idem_key, res.mt5_error or "Order execution failed"
                )

            return res
        finally:
            if not lock_settled:
                from monika.application.execution.service.submission_gateway import OrderSubmissionGateway

                if dispatched_to_preplanned:
                    await OrderSubmissionGateway.mark_idempotency_ambiguous(
                        guard, idem_key, "Proposal execution aborted/raised after dispatch"
                    )
                else:
                    await OrderSubmissionGateway.release_idempotency_if_unsettled(guard, idem_key)


ProposalOrderMixin = ProposalOrderComponent
