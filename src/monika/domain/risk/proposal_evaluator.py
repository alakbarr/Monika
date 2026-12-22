# ==============================================================================
# File: domain/risk/proposal_evaluator.py
# ==============================================================================

"""
TradeProposal boundary validation, invariant verification, and sizing translation for RiskGate.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime
from typing import Any, Protocol

from monika.domain.risk.risk_state_manager import RiskVerdict

logger = logging.getLogger(__name__)


class ProposalGateHost(Protocol):
    """Minimal RiskGate interface required by proposal evaluation."""

    settings: dict[str, Any]
    max_daily_drawdown_pct: float
    max_concurrent: int

    def data_provider(self) -> Any: ...

    def _resolve_is_paper(self, is_paper: bool | None = None) -> bool: ...

    async def _get_risk_state(self, session: Any) -> Any | None: ...

    async def evaluate(
        self,
        session: Any,
        symbol: str,
        direction: str,
        sizing: Any,
        account_equity: float | None = None,
        analysis: Any | None = None,
        as_of: datetime | None = None,
        simulated_positions: list | None = None,
        simulated_equity: float | None = None,
        simulated_daily_pnl: float | None = None,
        is_backtest: bool = False,
        pair_group_id: str | None = None,
        is_paper: bool | None = None,
    ) -> RiskVerdict: ...


def _extract_dict_drawdown_pct(state: dict[str, Any], eq: float) -> float:
    dict_dd_pct = state.get("daily_drawdown_pct")
    if dict_dd_pct is not None and float(dict_dd_pct) > 0.0:
        return float(dict_dd_pct)
    dict_curr_dd = state.get("current_drawdown")
    dict_daily_pnl = state.get("daily_pnl")
    dict_eq = state.get("starting_equity") or eq
    dd_loss = abs(float(dict_curr_dd)) if (dict_curr_dd is not None and float(dict_curr_dd) < 0) else 0.0
    pnl_loss = abs(float(dict_daily_pnl)) if (dict_daily_pnl is not None and float(dict_daily_pnl) < 0) else 0.0
    eff_loss = max(dd_loss, pnl_loss)
    return (eff_loss / float(dict_eq) * 100.0) if (dict_eq and float(dict_eq) > 0) else 0.0


async def evaluate_trade_proposal(
    gate: ProposalGateHost,
    session: Any,
    proposal: Any,
    account_equity: float | None = None,
    analysis: Any | None = None,
    as_of: datetime | None = None,
    is_backtest: bool = False,
    is_paper: bool | None = None,
    simulated_positions: list | None = None,
    simulated_daily_pnl: float | None = None,
    pair_group_id: str | None = None,
) -> RiskVerdict:
    """Validate an immutable TradeProposal via FortressAdmissionValidator, invariants, and RiskGate.evaluate."""
    from monika.core.risk.ev_rr_policy import resolve_effective_min_rr
    from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot
    from monika.domain.risk.trade_proposal import FortressAdmissionValidator

    eff_analysis = analysis if analysis is not None else getattr(proposal, "analysis", None)
    p_meta = getattr(proposal, "metadata", None) or {}
    eff_strat = (
        getattr(eff_analysis, "source_strategy_id", None)
        or (eff_analysis.get("source_strategy_id") if isinstance(eff_analysis, dict) else None)
        or (p_meta.get("source_strategy_id") if isinstance(p_meta, dict) else None)
    )
    eff_dec = (
        getattr(eff_analysis, "decision_source", None)
        or (eff_analysis.get("decision_source") if isinstance(eff_analysis, dict) else None)
        or (p_meta.get("decision_source") if isinstance(p_meta, dict) else None)
    )
    eff_slot = resolve_effective_strategy_slot(eff_strat, eff_dec) or eff_strat
    eff_min_rr = float(resolve_effective_min_rr(gate.settings, source_strategy_id=eff_slot))

    admitted, rejections = FortressAdmissionValidator.validate_proposal(
        proposal, is_backtest=is_backtest, min_rr_ratio=eff_min_rr
    )
    if not admitted:
        logger.warning(f"[{proposal.symbol}] Fortress admission rejected proposal {proposal.proposal_id}: {rejections}")
        return RiskVerdict(
            approved=False,
            symbol=proposal.symbol,
            proposed_lots=proposal.lot_size,
            checks_passed=[],
            checks_failed=["fortress_admission"],
            rejection_reasons=rejections,
        )

    if proposal.direction == "WAIT":
        return RiskVerdict(
            approved=True,
            symbol=proposal.symbol,
            proposed_lots=0.0,
            checks_passed=["fortress_admission", "non_directional"],
            checks_failed=[],
            rejection_reasons=[],
        )

    raw_eq = account_equity if account_equity is not None else getattr(proposal, "account_equity", None)
    eq_val: float | None = None
    if raw_eq is not None:
        try:
            candidate_eq = float(raw_eq)
            if math.isfinite(candidate_eq) and candidate_eq > 0.0:
                eq_val = candidate_eq
        except TypeError, ValueError:
            eq_val = None
    if eq_val is None:
        logger.warning(
            f"[{proposal.symbol}] Proposal {proposal.proposal_id} rejected (fail-closed): "
            f"account_equity unavailable, non-finite, or <= 0 ({raw_eq!r})"
        )
        return RiskVerdict(
            approved=False,
            symbol=proposal.symbol,
            proposed_lots=proposal.lot_size,
            checks_passed=[],
            checks_failed=["equity_unavailable"],
            rejection_reasons=["Account equity is missing, non-finite, or <= 0 (fail-closed)"],
        )
    eq = eq_val
    return await _evaluate_admitted_proposal(
        gate,
        session=session,
        proposal=proposal,
        eq=eq,
        eff_min_rr=eff_min_rr,
        p_meta=p_meta,
        analysis=analysis,
        as_of=as_of,
        is_backtest=is_backtest,
        is_paper=is_paper,
        simulated_positions=simulated_positions,
        simulated_daily_pnl=simulated_daily_pnl,
        pair_group_id=pair_group_id,
    )


async def _evaluate_admitted_proposal(
    gate: ProposalGateHost,
    *,
    session: Any,
    proposal: Any,
    eq: float,
    eff_min_rr: float,
    p_meta: Any,
    analysis: Any | None,
    as_of: datetime | None,
    is_backtest: bool,
    is_paper: bool | None,
    simulated_positions: list | None,
    simulated_daily_pnl: float | None,
    pair_group_id: str | None,
) -> RiskVerdict:
    from monika.domain.risk.position_sizing import SizingResult

    try:
        from monika.domain.risk.invariants import get_global_invariant_registry

        current_dd_pct = 0.0
        try:
            state = await gate._get_risk_state(session)
            if state is not None:
                dd_pct = getattr(state, "daily_drawdown_pct", None)
                if dd_pct is not None and float(dd_pct) > 0.0:
                    current_dd_pct = float(dd_pct)
                elif isinstance(state, dict):
                    current_dd_pct = _extract_dict_drawdown_pct(state, eq)
                elif hasattr(state, "current_drawdown") and state.current_drawdown is not None:
                    current_dd = float(state.current_drawdown)
                    current_dd_pct = (abs(current_dd) / eq * 100.0) if (current_dd < 0 and eq > 0) else 0.0
        except Exception:
            logger.error("Failed to fetch risk state for invariant validation", exc_info=True)
            if session is not None:
                return RiskVerdict(
                    approved=False,
                    symbol=proposal.symbol,
                    proposed_lots=proposal.lot_size,
                    checks_passed=[],
                    checks_failed=["DB_RISK_STATE_ERROR"],
                    rejection_reasons=["Fail-Closed: Risk state database query failed during drawdown evaluation"],
                )

        open_pos_list: list[Any] = []
        effective_is_paper = gate._resolve_is_paper(is_paper)
        if simulated_positions is not None:
            open_pos_list = list(simulated_positions)
        elif session is not None:
            try:
                repo = gate.data_provider()
                if repo is None:
                    raise RuntimeError("RiskDataProvider unavailable")
                open_pos_list = await repo.get_open_positions(is_paper=effective_is_paper, session=session)
            except Exception as e:
                logger.error(f"Failed to fetch open positions for invariant check: {e}", exc_info=True)
                return RiskVerdict(
                    approved=False,
                    symbol=proposal.symbol,
                    proposed_lots=proposal.lot_size,
                    checks_passed=[],
                    checks_failed=["DB_OPEN_POSITIONS_ERROR"],
                    rejection_reasons=["Fail-Closed: Open positions database query failed during invariant check"],
                )

        inv_ctx = {
            "proposal": proposal,
            "max_drawdown_limit": gate.max_daily_drawdown_pct,
            "current_drawdown_pct": current_dd_pct,
            "min_rr_ratio": eff_min_rr,
            "open_positions": open_pos_list,
            "max_concurrent_positions": gate.max_concurrent,
        }
        inv_results = get_global_invariant_registry().run_all(inv_ctx, fail_fast=False)
        inv_failures = [r for r in inv_results if r.failed]
        if inv_failures:
            failure_names = [f.name for f in inv_failures]
            failure_msgs = [f"[{f.name}] {f.message}" for f in inv_failures]
            logger.warning(
                f"[{proposal.symbol}] Runtime invariant failures for proposal {proposal.proposal_id}: {failure_msgs}"
            )
            return RiskVerdict(
                approved=False,
                symbol=proposal.symbol,
                proposed_lots=proposal.lot_size,
                checks_passed=[],
                checks_failed=failure_names,
                rejection_reasons=failure_msgs,
            )
    except Exception as e:
        logger.error(f"[{proposal.symbol}] Runtime invariant registry check critical error: {e}")
        return RiskVerdict(
            approved=False,
            symbol=proposal.symbol,
            proposed_lots=proposal.lot_size,
            checks_passed=[],
            checks_failed=["invariant_registry_error"],
            rejection_reasons=[f"Runtime invariant registry check error (fail-closed): {e}"],
        )

    if proposal.direction == "BUY":
        if proposal.stop_loss >= proposal.entry_price:
            return RiskVerdict(
                approved=False,
                symbol=proposal.symbol,
                proposed_lots=proposal.lot_size,
                checks_passed=[],
                checks_failed=["geometric_invariants"],
                rejection_reasons=[
                    f"BUY geometry violation: Stop loss ({proposal.stop_loss}) >= Entry ({proposal.entry_price})"
                ],
            )
        if proposal.take_profit and proposal.take_profit <= proposal.entry_price:
            return RiskVerdict(
                approved=False,
                symbol=proposal.symbol,
                proposed_lots=proposal.lot_size,
                checks_passed=[],
                checks_failed=["geometric_invariants"],
                rejection_reasons=[
                    f"BUY geometry violation: Take profit ({proposal.take_profit}) <= Entry ({proposal.entry_price})"
                ],
            )
        sl_dist = max(1e-7, proposal.entry_price - proposal.stop_loss)
        tp_dist = max(0.0, proposal.take_profit - proposal.entry_price) if proposal.take_profit else 0.0
    elif proposal.direction == "SELL":
        if proposal.stop_loss <= proposal.entry_price:
            return RiskVerdict(
                approved=False,
                symbol=proposal.symbol,
                proposed_lots=proposal.lot_size,
                checks_passed=[],
                checks_failed=["geometric_invariants"],
                rejection_reasons=[
                    f"SELL geometry violation: Stop loss ({proposal.stop_loss}) <= Entry ({proposal.entry_price})"
                ],
            )
        if proposal.take_profit and proposal.take_profit >= proposal.entry_price:
            return RiskVerdict(
                approved=False,
                symbol=proposal.symbol,
                proposed_lots=proposal.lot_size,
                checks_passed=[],
                checks_failed=["geometric_invariants"],
                rejection_reasons=[
                    f"SELL geometry violation: Take profit ({proposal.take_profit}) >= Entry ({proposal.entry_price})"
                ],
            )
        sl_dist = max(1e-7, proposal.stop_loss - proposal.entry_price)
        tp_dist = max(0.0, proposal.entry_price - proposal.take_profit) if proposal.take_profit else 0.0
    else:
        sl_dist = abs(proposal.entry_price - proposal.stop_loss)
        tp_dist = abs(proposal.take_profit - proposal.entry_price) if proposal.take_profit else 0.0

    from monika.domain.risk.instruments import get_instrument_spec
    from monika.domain.risk.position_math import compute_proposal_risk_metrics

    spec = get_instrument_spec(proposal.symbol)
    if spec is None or spec.pip_size <= 0 or spec.pip_value_per_lot <= 0:
        return RiskVerdict(
            approved=False,
            symbol=proposal.symbol,
            proposed_lots=proposal.lot_size,
            checks_passed=[],
            checks_failed=["instrument_spec_unavailable"],
            rejection_reasons=[f"Instrument specifications unavailable for {proposal.symbol} (fail-closed)"],
        )

    metrics = compute_proposal_risk_metrics(
        direction=proposal.direction,
        entry_price=proposal.entry_price,
        stop_loss=proposal.stop_loss,
        lot_size=proposal.lot_size,
        account_equity=eq,
        pip_size=float(spec.pip_size),
        pip_value_per_lot=float(spec.pip_value_per_lot),
        digits=int(spec.digits),
    )
    if metrics is None:
        return RiskVerdict(
            approved=False,
            symbol=proposal.symbol,
            proposed_lots=proposal.lot_size,
            checks_passed=[],
            checks_failed=["invalid_proposal_risk_metrics"],
            rejection_reasons=[
                f"Unable to compute deterministic finite risk metrics for {proposal.symbol} (fail-closed)"
            ],
        )

    sl_dist, pips, risk_amount, risk_pct = metrics
    from monika.domain.risk.evaluators._daily_heat_checks import check_max_single_trade_risk_pct

    cap_ok, cap_reason = check_max_single_trade_risk_pct(risk_pct, gate.settings)
    if not cap_ok:
        return RiskVerdict(
            approved=False,
            symbol=proposal.symbol,
            proposed_lots=proposal.lot_size,
            checks_passed=[],
            checks_failed=["max_single_trade_risk_pct"],
            rejection_reasons=[cap_reason],
        )
    rr = (tp_dist / sl_dist) if sl_dist > 1e-7 else None

    sizing = SizingResult(
        symbol=proposal.symbol,
        direction=proposal.direction.lower(),
        entry_price=proposal.entry_price,
        stop_loss=proposal.stop_loss,
        take_profit=proposal.take_profit,
        account_equity=eq,
        risk_percent=risk_pct,
        risk_amount_usd=risk_amount,
        sl_distance_price=sl_dist,
        sl_distance_pips=pips,
        pip_value_per_lot=float(spec.pip_value_per_lot),
        raw_lots=proposal.lot_size,
        recommended_lots=proposal.lot_size,
        rr_ratio=rr,
        is_valid=True,
        metadata=dict(p_meta) if isinstance(p_meta, dict) else {},
    )

    eff_pair_group = (
        pair_group_id
        if pair_group_id is not None
        else (p_meta.get("pair_group_id") if isinstance(p_meta, dict) else None)
    )
    return await gate.evaluate(
        session=session,
        symbol=proposal.symbol,
        direction=proposal.direction.lower(),
        sizing=sizing,
        account_equity=eq,
        analysis=analysis or getattr(proposal, "analysis", None),
        as_of=as_of,
        simulated_positions=simulated_positions,
        simulated_daily_pnl=simulated_daily_pnl,
        is_backtest=is_backtest,
        pair_group_id=eff_pair_group,
        is_paper=is_paper,
    )


__all__ = ["ProposalGateHost", "evaluate_trade_proposal"]
