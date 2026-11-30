# ==============================================================================
# File: application/execution/service/executors/analysis_preflight.py
# ==============================================================================

"""
Preflight validation pass for AssetAnalysis before entering execution mutex.
Evaluates ESTOP, data staleness, cache duplicates, risk limits, confluence, and adversarial checks.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional, Tuple

import monika.core.primitives.clock as clock
from monika.application.bootstrap import resolve_port
from monika.application.execution.service.base import _ExecutionServiceBase
from monika.application.execution.service.executors._analysis_preflight_checks import (
    run_preflight_eligibility_checks,
)
from monika.application.execution.service.executors._analysis_preflight_sizing import (
    run_preflight_entry_and_sizing,
)
from monika.core.config.risk_defaults import DEFAULT_MIN_VERIFIABLE_CONFLUENCE
from monika.core.risk.quant_scorecard import (
    evaluate_analysis_scorecard,
    extract_macro_council_scorecard,
    extract_quant_scorecard,
    is_concordant_source,
    is_quantitative_source,
)
from monika.domain.execution.sizing_calculator import SizingCalculator
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort
from monika.domain.risk.position_sizing import PositionSizer, SizingResult

__all__ = [
    "AnalysisPreflightComponent",
    "AnalysisPreflightMixin",
    "PositionSizer",
    "PreflightContext",
    "SizingCalculator",
    "SizingResult",
    "evaluate_analysis_scorecard",
    "extract_quant_scorecard",
    "is_concordant_source",
    "is_quantitative_source",
]

if TYPE_CHECKING:
    from monika.application.execution.service.order_executor import ExecutionResult

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")


@dataclass
class PreflightContext:
    """Validated trade parameters ready for execution lock entry."""

    start: datetime
    symbol: str
    decision: str
    sizing: SizingResult
    verdict: Any
    is_edge_signal: bool
    current_price: float
    order_type: str
    entry_price: float
    sl_price: float
    tp_price: Optional[float]
    account_equity: Optional[float]
    is_post_release: bool


class AnalysisPreflightComponent(_ExecutionServiceBase):
    """Mixin providing preflight validation checks prior to broker submission."""

    async def _validate_analysis_preflight(
        self,
        session: object,
        analysis: Any,
        account_equity: Optional[float] = None,
        is_post_release: bool = False,
        **kwargs,
    ) -> Tuple[Optional[ExecutionResult], Optional[PreflightContext]]:
        """
        Runs Fase 1 validation pass.
        Returns (failure_result, None) if validation fails.
        Returns (None, PreflightContext) if valid and ready for execution.
        """
        from monika.application.execution import execution_service as _exec_svc_mod
        from monika.application.execution.service import order_executor as _oe_mod
        from monika.application.execution.service.order_executor import (
            AgentNotifier,
            ExecutionResult,
        )

        _default_gs = _oe_mod._DEFAULT_GET_SESSION
        if _oe_mod.get_session is not _default_gs:
            get_session = _oe_mod.get_session
        elif getattr(_exec_svc_mod, "get_session", _default_gs) is not _default_gs:
            get_session = _exec_svc_mod.get_session
        else:
            get_session = _oe_mod.get_session
        order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
        broker_gateway = resolve_port("broker_gateway_port", BrokerGatewayPort)

        start = clock.now()
        symbol = analysis.symbol
        decision = analysis.decision

        elig_failure = await run_preflight_eligibility_checks(
            self,
            session=session,
            analysis=analysis,
            start=start,
            symbol=symbol,
            decision=decision,
            is_post_release=is_post_release,
            get_session=get_session,
            order_store=order_store,
            broker_gateway=broker_gateway,
        )
        if elig_failure is not None:
            return elig_failure, None

        sizing_failure, sizing_outcome = await run_preflight_entry_and_sizing(
            self,
            session=session,
            analysis=analysis,
            start=start,
            symbol=symbol,
            decision=decision,
            account_equity=account_equity,
            order_store=order_store,
        )
        if sizing_failure is not None or sizing_outcome is None:
            return sizing_failure, None

        sizing = sizing_outcome.sizing
        verdict = sizing_outcome.verdict
        is_edge_signal = sizing_outcome.is_edge_signal
        is_council_verified = bool(getattr(sizing_outcome, "is_council_signal", False)) and (
            extract_macro_council_scorecard(analysis) is not None
        )
        current_price = sizing_outcome.current_price
        order_type = sizing_outcome.order_type
        entry_price = sizing_outcome.entry_price
        sl_price = sizing_outcome.sl_price
        tp_price = sizing_outcome.tp_price
        account_equity = sizing_outcome.account_equity

        if verdict.approved and analysis.decision in ("buy", "sell") and not is_edge_signal and not is_council_verified:
            # --- MINIMUM VERIFIABLE CONFLUENCE GATE ---
            min_verifiable = (
                self.settings.get("trading", {})
                .get("risk", {})
                .get("min_verifiable_confluence", DEFAULT_MIN_VERIFIABLE_CONFLUENCE)
            )
            if (analysis.confluence_score or 0) < min_verifiable:
                logger.warning(
                    f"Execution BLOCKED for {symbol}: confluence score {analysis.confluence_score} < min_verifiable ({min_verifiable})"
                )
                elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=sizing,
                    risk_approved=False,
                    risk_checks_passed=verdict.checks_passed,
                    risk_checks_failed=verdict.checks_failed + ["insufficient_confluence"],
                    risk_rejection_reasons=[
                        f"Confluence score {analysis.confluence_score} < minimum required {min_verifiable}"
                    ],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                ), None

            if self.settings.get("trading", {}).get("risk", {}).get("confluence_verifier_enabled", True):
                try:
                    from monika.application.analysis.validators.confluence_verifier import verify_confluence

                    verification = await verify_confluence(session, analysis, self.settings)
                    if not verification["verified"]:
                        logger.warning(
                            f"Confluence verification FAILED for {symbol}: {verification['blocking_issues']}"
                        )

                        # Block execution jika ada blocking issues
                        elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                        return ExecutionResult(
                            symbol=symbol,
                            analysis_id=analysis.id,
                            decision=decision,
                            sizing=sizing,
                            risk_approved=False,
                            risk_checks_passed=verdict.checks_passed,
                            risk_checks_failed=verdict.checks_failed + ["confluence_verification"],
                            risk_rejection_reasons=[
                                f"Confluence verification: {issue}" for issue in verification["blocking_issues"]
                            ],
                            executed=False,
                            mt5_ticket=None,
                            executed_price=None,
                            executed_lots=None,
                            mt5_error=None,
                            position_id=None,
                            timestamp=start,
                            elapsed_ms=elapsed,
                        ), None
                    else:
                        score_val = (
                            verification.get("claude_score")
                            or verification.get("ai_score")
                            or verification.get("score")
                        )
                        logger.info(
                            f"Confluence verified for {symbol}: "
                            f"computed={verification.get('computed_score', score_val)}, "
                            f"ai={score_val}"
                        )
                except Exception as e:
                    logger.exception(f"Confluence verification error (fail-closed): {e}")
                    elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                    return ExecutionResult(
                        symbol=symbol,
                        analysis_id=analysis.id,
                        decision=decision,
                        sizing=sizing,
                        risk_approved=False,
                        risk_checks_passed=verdict.checks_passed,
                        risk_checks_failed=verdict.checks_failed + ["confluence_verification_error"],
                        risk_rejection_reasons=[f"Confluence verification error (fail-closed): {e}"],
                        executed=False,
                        mt5_ticket=None,
                        executed_price=None,
                        executed_lots=None,
                        mt5_error=None,
                        position_id=None,
                        timestamp=start,
                        elapsed_ms=elapsed,
                    ), None

        # Task 2.1: Adversarial Validation Pass (Pre-Execution) - Reuse cached check if already run
        if (
            verdict.approved
            and analysis.decision in ("buy", "sell")
            and not is_edge_signal
            and not is_council_verified
            and self.settings.get("adversarial_check", {}).get("enabled", True)
        ):
            cached_adv_val = await order_store.get_config_value(f"adversarial_outcome_{analysis.id}", tx=session)
            adv = None
            if cached_adv_val:
                try:
                    adv = json.loads(cached_adv_val)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            if not adv:
                from monika.application.analysis.validators.adversarial_check import run_adversarial_check

                adv = await run_adversarial_check(session, analysis, self.settings)
            if adv.get("hard_block"):
                logger.warning(f"[{symbol}] HARD BLOCKED by adversarial check: {adv.get('hard_block_reason')}")
                elapsed = (datetime.now(timezone.utc) - start).total_seconds() * 1000
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=sizing,
                    risk_approved=False,
                    risk_checks_passed=verdict.checks_passed,
                    risk_checks_failed=verdict.checks_failed + ["adversarial_hard_block"],
                    risk_rejection_reasons=[adv.get("hard_block_reason", "")],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                ), None
            if adv.get("recommend_block") and adv.get("overall_quality") == "low":
                logger.warning(
                    f"[{symbol}] Adversarial check recommends block: {adv.get('block_reason')}. Failing closed -> blocking trade."
                )
                try:
                    await AgentNotifier().send_warning(
                        f"[PERINGATAN] Adversarial Check Blocked Trade — {symbol}\n{adv.get('strongest_counter_argument', '')[:200]}"
                    )
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
                elapsed = int((clock.now() - start).total_seconds() * 1000)
                return ExecutionResult(
                    symbol=symbol,
                    analysis_id=analysis.id,
                    decision=decision,
                    sizing=sizing,
                    risk_approved=False,
                    risk_checks_passed=verdict.checks_passed,
                    risk_checks_failed=verdict.checks_failed + ["adversarial_recommend_block"],
                    risk_rejection_reasons=[
                        adv.get("block_reason", "Adversarial check recommended block with low quality")
                    ],
                    executed=False,
                    mt5_ticket=None,
                    executed_price=None,
                    executed_lots=None,
                    mt5_error=None,
                    position_id=None,
                    timestamp=start,
                    elapsed_ms=elapsed,
                ), None

        ctx = PreflightContext(
            start=start,
            symbol=symbol,
            decision=decision,
            sizing=sizing,
            verdict=verdict,
            is_edge_signal=is_edge_signal,
            current_price=current_price,
            order_type=order_type,
            entry_price=entry_price,
            sl_price=sl_price,
            tp_price=tp_price,
            account_equity=account_equity,
            is_post_release=is_post_release,
        )
        return None, ctx


AnalysisPreflightMixin = AnalysisPreflightComponent
