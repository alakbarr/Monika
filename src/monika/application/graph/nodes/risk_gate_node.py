# ==============================================================================
# File: graph/nodes/risk_gate_node.py
# Monika Core Risk Gate Node & Orchestrator
# ==============================================================================

"""
Core LangGraph RiskGate Node Orchestrator.
Coordinates quant arbitration, structural level synthesis, portfolio correlation
gating, institutional RiskGate evaluation, pre-commit validation, and negotiable
re-planning feedback.

Decomposed into specialized sub-modules in `graph.nodes.risk.*`:
- level_synthesizer: Order entry/SL/TP single-pass derivation & repair
- quant_arbitration: Quant alpha evaluation & SignalArbitrator defense
- portfolio_synthesis: AI portfolio synthesis & correlation heat reduction
- rejection_auditor: Unified paper what-if & benchmark trajectory auditing
- proposal_notifier: Operator notification dispatch
"""

from __future__ import annotations

import copy
import logging
import math
from typing import Any, AsyncContextManager, Dict, List, Optional

from langchain_core.runnables.config import RunnableConfig

from monika.application.graph.nodes.risk.level_synthesizer import _safe_num, resolve_and_repair_levels
from monika.application.graph.nodes.risk.portfolio_synthesis import (
    ai_portfolio_synthesis as _ai_portfolio_synthesis,
)
from monika.application.graph.nodes.risk.portfolio_synthesis import (
    apply_portfolio_synthesis_reduction,
)
from monika.application.graph.nodes.risk.proposal_notifier import send_proposal_notifications
from monika.application.graph.nodes.risk.quant_arbitration import run_quant_arbitration
from monika.application.graph.nodes.risk.rejection_auditor import audit_trade_rejection
from monika.application.graph.state import TradingState
from monika.core.config.strategy_profiles import DETERMINISTIC_QUANT_PROFILE_STRATEGIES
from monika.core.risk.quant_scorecard import is_ai_discretionary_source, is_macro_council_source
from monika.domain.ports.graph_store_port import GraphStorePort
from monika.domain.risk.invariants.state_immutability_invariant import StateFreezeGuard

logger = logging.getLogger("TradingAgent.Graph.RiskGateNode")

__all__ = ["risk_gate_node", "_safe_num", "_ai_portfolio_synthesis"]


def _graph_store() -> GraphStorePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def _resolve_presized_lots_or_reject(
    sizing_res: Any,
    sizer_invoked: bool,
    fallback_lot: Any,
    sizer_error: Exception | None,
) -> tuple[float, str | None]:
    """Fail-closed lot resolution: never invent a synthetic 0.01 fallback lot."""
    if sizer_error is not None:
        return 0.0, f"presizing_error:{type(sizer_error).__name__}"
    if sizer_invoked:
        if sizing_res is None or getattr(sizing_res, "is_valid", True) is False:
            reason = getattr(sizing_res, "rejection_reason", None) or "presizing_zero_or_invalid_lots"
            return 0.0, str(reason)
        raw_lots = getattr(sizing_res, "recommended_lots", None)
        if isinstance(raw_lots, bool) or not isinstance(raw_lots, (int, float)):
            return 0.0, str(getattr(sizing_res, "rejection_reason", None) or "presizing_zero_or_invalid_lots")
        lots_f = float(raw_lots)
        if not math.isfinite(lots_f) or lots_f <= 0.0:
            return 0.0, str(getattr(sizing_res, "rejection_reason", None) or "presizing_zero_or_invalid_lots")
        return lots_f, None
    if isinstance(fallback_lot, bool) or not isinstance(fallback_lot, (int, float)):
        return 0.0, "missing_positive_lot_size"
    fb_f = float(fallback_lot)
    if not math.isfinite(fb_f) or fb_f <= 0.0:
        return 0.0, "missing_positive_lot_size"
    return fb_f, None


async def _presize_candidate_or_reject(
    *,
    rg_session: Any,
    scheduler: Any,
    configurable: Any,
    sym: str,
    dec: str,
    r: Dict[str, Any],
    ana: Any,
    entry_price: float,
    sl: float,
    tp: float,
    equity: float,
    acc: Any,
    is_paper: bool,
    rejected_candidates: List[Dict[str, Any]],
) -> tuple[float, bool]:
    """Calculate pre-proposal lots or record a fail-closed rejection; returns (lots, ok)."""
    raw_fallback = r.get("lot_size", 0.0)
    try:
        calc_lots = float(raw_fallback or 0.0)
    except TypeError, ValueError:
        calc_lots = 0.0
    sizing_res = None
    sizer_invoked = False
    sizer_err_exc: Exception | None = None
    if not math.isfinite(calc_lots) or calc_lots <= 0.0:
        sizer_invoked = True
        try:
            from monika.application.graph.nodes._risk_gate_group_count import resolve_pre_slot_multiplier
            from monika.core.container import resolve_shared_position_sizer

            s_cfg = scheduler.settings if scheduler else {}
            r_cfg = s_cfg.get("trading", {}).get("risk", {}) if isinstance(s_cfg, dict) else {}
            pre_sig_mult = r.get("risk_multiplier") or (
                getattr(ana, "risk_multiplier", None) if ana is not None else None
            )
            pre_strat_id = str(
                r.get("strategy_id")
                or r.get("source_strategy_id")
                or (getattr(ana, "source_strategy_id", "") if ana is not None else "")
                or ""
            )
            pre_dec_src = r.get("decision_source") or (
                getattr(ana, "decision_source", None) if ana is not None else None
            )
            if is_macro_council_source(pre_strat_id or None, pre_dec_src):
                raw_mc_risk = r_cfg.get("ai_council_risk_percent_per_trade") if isinstance(r_cfg, dict) else None
                pre_base_pct = float(0.40 if raw_mc_risk is None else raw_mc_risk)
            else:
                pre_base_pct = float(r_cfg.get("risk_percent_per_trade", 1.0)) if isinstance(r_cfg, dict) else 1.0
            pre_slot_mult = await resolve_pre_slot_multiplier(
                r_cfg, session=rg_session, strategy_id=pre_strat_id, is_paper=is_paper
            )
            sizer = (
                (configurable.get("position_sizer") if isinstance(configurable, dict) else None)
                or getattr(scheduler, "position_sizer", None)
                or getattr(scheduler, "_position_sizer", None)
                or resolve_shared_position_sizer(settings=s_cfg)
            )
            sizing_res = await sizer.calculate_with_session(
                session=rg_session,
                symbol=sym,
                direction=dec,
                entry_price=entry_price,
                stop_loss=sl,
                take_profit=tp,
                account_equity=equity,
                risk_percent_override=pre_base_pct,
                signal_risk_multiplier=pre_sig_mult,
                slot_decay_multiplier=pre_slot_mult,
                enforce_risk_ceiling=True,
                deterministic_quant=(pre_strat_id in DETERMINISTIC_QUANT_PROFILE_STRATEGIES),
                source_strategy_id=pre_strat_id or None,
                decision_source=pre_dec_src,
                is_ai_discretionary=is_ai_discretionary_source(pre_strat_id or None, pre_dec_src),
                is_paper=is_paper,
                account_info=acc,
                normalize_cent=not (
                    isinstance(acc, dict) and acc.get("is_cent_account") and acc.get("normalized_equity") is not None
                ),
                timesfm_meta=(
                    r.get("timesfm_3frame")
                    or r.get("timesfm_forecast")
                    or (
                        {
                            "risk_multiplier": float(r["timesfm_risk_multiplier"]),
                            "outage_policy": str(r.get("timesfm_outage_policy") or "outage_preserved"),
                        }
                        if r.get("timesfm_risk_multiplier") is not None
                        else None
                    )
                ),
            )
        except Exception as sizer_err:
            logger.warning("[RiskGate] Pre-sizing failed for %s (fail-closed reject): %s", sym, sizer_err)
            sizer_err_exc = sizer_err

    resolved_lots, reject_reason = _resolve_presized_lots_or_reject(
        sizing_res, sizer_invoked, raw_fallback, sizer_err_exc
    )
    if reject_reason is not None:
        logger.warning("[RiskGate] Rejected %s at pre-sizing: %s", sym, reject_reason)
        rejected_candidates.append({"symbol": sym, "trade": r, "reasons": [f"presizing: {reject_reason}"]})
        await audit_trade_rejection(
            rg_session,
            symbol=sym,
            trade_data=r,
            reasons=[reject_reason],
            stage="presizing",
            analysis_record=ana,
        )
        return 0.0, False
    if sizer_invoked:
        r["lot_size"] = resolved_lots
        r["sizing"] = sizing_res
    return resolved_lots, True


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


async def risk_gate_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    LangGraph execution node for evaluating trade proposals through
    Portfolio Synthesis, Correlation Filters, and Institutional RiskGate.
    """
    with StateFreezeGuard(
        dict(state),
        protected_keys=("symbol", "cycle_id", "macro_brief", "market_regime", "user_market_intel"),
        node_name="risk_gate_node",
    ):
        return await _risk_gate_node_impl(state, config=config)


async def _risk_gate_node_impl(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = configurable.get("scheduler") if isinstance(configurable, dict) else None
    summary = copy.deepcopy(state.get("summary", {}) or {})
    actionable = copy.deepcopy(list(state.get("actionable_trades", []) or []))
    asset_analyses = copy.deepcopy(dict(state.get("asset_analyses", {}) or {}))

    if scheduler is None:
        logger.error("Scheduler not found in config")
        return {"summary": summary, "actionable_trades": [], "approved_trades": []}

    rejected_candidates: List[Dict[str, Any]] = []

    # 1. Quant Alpha Evaluation & Signal Arbitration (with single-pass level repair)
    try:
        actionable, arb_rejected = await run_quant_arbitration(
            scheduler=scheduler,
            actionable=actionable,
            asset_analyses=asset_analyses,
            state=state,
        )
        rejected_candidates.extend(arb_rejected)
        if isinstance(state.get("asset_analyses"), dict):
            state["asset_analyses"].update(asset_analyses)
    except Exception as e:
        logger.critical(
            f"[RiskGateNode] SignalArbitrator check failed with error: {e}. Failing closed -> stopping actionable trades.",
            exc_info=True,
        )
        actionable = []

    if not actionable:
        return {"summary": summary, "actionable_trades": [], "approved_trades": []}

    logger.info(f"[Step 7a] Stage 3 Portfolio Synthesis for {len(actionable)} trades...")

    # 2. Deterministic Portfolio Correlation Gating
    try:
        from monika.core.config.settings import get_paper_trading_config
        from monika.domain.risk.portfolio_correlation_gate import filter_correlated_proposals

        sched_settings = getattr(scheduler, "settings", None) if scheduler is not None else None
        eff_is_paper = None
        if isinstance(sched_settings, dict):
            eff_is_paper = bool(get_paper_trading_config(sched_settings).get("enabled", True))
        async with get_session() as session:
            kept_actionable, rejected_actionable = await filter_correlated_proposals(
                session,
                actionable,
                settings=sched_settings,
                is_paper=eff_is_paper,
            )

        if rejected_actionable:
            async with get_session() as rej_session:
                for sym, r, reason in rejected_actionable:
                    reasons = [f"correlation_gate: {reason}"]
                    rejected_candidates.append({"symbol": sym, "trade": r, "reasons": reasons})
                    await audit_trade_rejection(
                        rej_session,
                        symbol=sym,
                        trade_data=r,
                        reasons=reasons,
                        stage="correlation_gate",
                    )
        actionable = kept_actionable
    except Exception as e:
        logger.critical(
            f"[RiskGateNode] Correlation filter failed with error: {e}. Failing closed -> dropping unverified trades.",
            exc_info=True,
        )
        for sym, r in actionable:
            rejected_candidates.append({"symbol": sym, "trade": r, "reasons": [f"correlation_gate_exception: {e}"]})
        actionable = []

    # 3. AI Portfolio Synthesis & Correlation Heat Reduction (if >= 3 trades proposed)
    actionable, synth_rejected = await apply_portfolio_synthesis_reduction(actionable, scheduler, state)
    rejected_candidates.extend(synth_rejected)

    # 4. Institutional 22-Check Risk Gate Evaluation
    if actionable:
        try:
            from monika.core.container import resolve_shared_risk_gate
            from monika.core.config.settings import get_paper_trading_config
            from monika.domain.risk.trade_proposal import TradeProposal

            mt5_client = (
                getattr(scheduler, "mt5", None)
                or getattr(scheduler, "_mt5", None)
                or getattr(getattr(scheduler, "execution_service", None), "mt5", None)
            )
            sched_settings = (
                scheduler.settings
                if scheduler is not None and hasattr(scheduler, "settings") and isinstance(scheduler.settings, dict)
                else {}
            )
            risk_gate = (
                getattr(scheduler, "risk_gate", None)
                or getattr(scheduler, "_risk_gate", None)
                or getattr(getattr(scheduler, "execution_service", None), "risk_gate", None)
                or resolve_shared_risk_gate(settings=sched_settings, mt5_client=mt5_client)
            )
            gate_approved = []

            is_paper = bool(get_paper_trading_config(sched_settings).get("enabled", True))
            equity: Optional[float] = None
            acc: Optional[dict[str, Any]] = None
            if mt5_client:
                try:
                    acc = await mt5_client.get_account_info()
                    if isinstance(acc, dict):
                        raw_eq = acc.get("normalized_equity") if acc.get("is_cent_account") else acc.get("equity")
                        if raw_eq is not None:
                            val = float(raw_eq)
                            if val > 0 and not (math.isnan(val) or math.isinf(val)):
                                equity = val
                except Exception as eq_err:
                    logger.warning(f"[RiskGateNode] Failed to fetch MT5 account info: {eq_err}")

            if equity is None:
                if is_paper:
                    equity = float(get_paper_trading_config(sched_settings).get("initial_balance", 10000.0))
                else:
                    logger.critical(
                        "[RiskGateNode] Live trading active but account equity unavailable from MT5. "
                        "Enforcing FAIL-CLOSED: dropping all trade proposals."
                    )
                    actionable = []
                    summary["execution"] = {"status": "rejected_unverified_live_equity"}
                    return {
                        "summary": summary,
                        "asset_analyses": state.get("asset_analyses", {}),
                        "actionable_trades": [],
                        "approved_trades": [],
                        "is_negotiable_rejection": False,
                        "negotiable_rejections": [],
                        "rejection_feedback": None,
                    }

            async with get_session() as rg_session:
                store = _graph_store()
                for sym, r in actionable:
                    analysis_id = r.get("analysis_id")
                    ana: Any = await store.get_asset_analysis(int(analysis_id), tx=rg_session) if analysis_id else None

                    dec = str(r.get("decision") or (ana.decision if ana else "WAIT")).upper()
                    if dec in ("BUY", "SELL"):
                        entry_price, sl, tp = await resolve_and_repair_levels(
                            session=rg_session,
                            scheduler=scheduler,
                            symbol=sym,
                            r=r,
                            ana=ana,
                            state_asset_analyses=state.get("asset_analyses"),
                        )
                    else:
                        entry_price = _safe_num(r.get("entry_price"))
                        sl = _safe_num(r.get("stop_loss"))
                        tp = _safe_num(r.get("take_profit"))
                        if r.get("entry_price") != entry_price:
                            r["entry_price"] = entry_price

                    conf = float(r.get("confidence", 0.5) or 0.5)
                    raw_conf_score = r.get("confluence_score")
                    if raw_conf_score is None and ana is not None:
                        raw_conf_score = getattr(ana, "confluence_score", None)
                    confluence_val = float(raw_conf_score) if raw_conf_score is not None else 0.0

                    reasoning_text = ""
                    if ana and isinstance(getattr(ana, "rationale", None), str):
                        reasoning_text = str(ana.rationale)

                    conf_override = r.get("confidence_override") or (
                        r.get("metadata", {}).get("confidence_override")
                        if isinstance(r.get("metadata"), dict)
                        else None
                    )

                    prov_verified = (
                        False
                        if (
                            r.get("provenance_verified") is False
                            or (ana is not None and getattr(ana, "provenance_verified", None) is False)
                            or not (entry_price and sl and tp)
                        )
                        else True
                    )

                    try:
                        # Pre-sizing: calculate genuine lot size and dollar risk before TradeProposal (fail-closed)
                        calc_lots, presized_ok = await _presize_candidate_or_reject(
                            rg_session=rg_session,
                            scheduler=scheduler,
                            configurable=configurable,
                            sym=sym,
                            dec=dec,
                            r=r,
                            ana=ana,
                            entry_price=entry_price,
                            sl=sl,
                            tp=tp,
                            equity=equity,
                            acc=acc,
                            is_paper=is_paper,
                            rejected_candidates=rejected_candidates,
                        )
                        if not presized_ok:
                            continue

                        proposal = TradeProposal.from_analysis(
                            symbol=sym,
                            decision=dec,
                            entry_price=entry_price,
                            stop_loss=sl,
                            take_profit=tp,
                            lot_size=calc_lots,
                            confluence_score=confluence_val,
                            confidence_override=conf_override if conf_override is not None else conf,
                            reasoning_text=reasoning_text,
                            provenance_verified=prov_verified,
                            account_equity=equity,
                            analysis=ana,
                        )
                        verdict = await risk_gate.evaluate_proposal(
                            rg_session, proposal, account_equity=equity, analysis=ana
                        )
                        if verdict.approved:
                            r["lot_size"] = verdict.proposed_lots or calc_lots
                            gate_approved.append((sym, r))
                        else:
                            reasons = verdict.rejection_reasons or verdict.checks_failed or ["risk_gate_rejected"]
                            logger.warning(f"[RiskGate] Suppressed {sym}: {reasons}")
                            rejected_candidates.append(
                                {"symbol": sym, "trade": r, "reasons": [f"risk_gate: {x}" for x in reasons]}
                            )
                            await audit_trade_rejection(
                                rg_session,
                                symbol=sym,
                                trade_data=r,
                                reasons=reasons,
                                stage="risk_gate",
                                analysis_record=ana,
                            )
                    except Exception as prop_err:
                        logger.warning(f"[RiskGate] Proposal error for {sym}: {prop_err}")
                        rejected_candidates.append(
                            {"symbol": sym, "trade": r, "reasons": [f"proposal_error: {prop_err}"]}
                        )
                        await audit_trade_rejection(
                            rg_session,
                            symbol=sym,
                            trade_data=r,
                            reasons=[f"proposal_error: {prop_err}"],
                            stage="proposal_error",
                            analysis_record=ana,
                        )

            # Invariant: If trades share a pair_group_id, ALL legs of the pair must be approved (atomic all-or-nothing).
            pair_groups_approved: dict[str, list[tuple[str, dict]]] = {}
            for sym, r in gate_approved:
                pgid = r.get("pair_group_id")
                if pgid:
                    pair_groups_approved.setdefault(pgid, []).append((sym, r))

            pair_groups_rejected: set[str] = set()
            for cand in rejected_candidates:
                pgid = cand.get("trade", {}).get("pair_group_id")
                if pgid:
                    pair_groups_rejected.add(pgid)

            filtered_gate_approved = []
            for sym, r in gate_approved:
                pgid = r.get("pair_group_id")
                if pgid and pgid in pair_groups_rejected:
                    logger.warning(
                        f"[RiskGate] Atomic pair violation: dropping {sym} because sibling leg in {pgid} was rejected."
                    )
                    rejected_candidates.append(
                        {"symbol": sym, "trade": r, "reasons": [f"paired_leg_rejected in pair_group {pgid}"]}
                    )
                elif pgid and len(pair_groups_approved.get(pgid, [])) < 2:
                    logger.warning(
                        f"[RiskGate] Incomplete pair: dropping {sym} because pair_group {pgid} has only 1 approved leg."
                    )
                    rejected_candidates.append(
                        {"symbol": sym, "trade": r, "reasons": [f"incomplete_pair_legs in pair_group {pgid}"]}
                    )
                else:
                    filtered_gate_approved.append((sym, r))

            actionable = filtered_gate_approved
        except Exception as e:
            logger.critical(f"[RiskGate] Evaluation failure - enforcing FAIL-CLOSED: {e}", exc_info=True)
            for sym, r in actionable:
                rejected_candidates.append(
                    {
                        "symbol": sym,
                        "trade": r,
                        "reasons": [f"risk_gate_system_exception: {e}"],
                    }
                )
            actionable = []

    # 5. Deterministic Trade Pre-Commit Gate
    if actionable:
        try:
            from monika.application.analysis.validators.precommit_gate import TradePreCommitGate

            precommit_settings = (
                scheduler.settings
                if scheduler is not None and hasattr(scheduler, "settings") and isinstance(scheduler.settings, dict)
                else {}
            )
            precommit_gate = TradePreCommitGate(precommit_settings)
            precommit_approved = []

            async with get_session() as pre_session:
                for sym, r in actionable:
                    passed, failures = await precommit_gate.verify_precommit(pre_session, r, sym)
                    if passed:
                        precommit_approved.append((sym, r))
                    else:
                        logger.warning(f"[PreCommitGate] Suppressed {sym} from execution: {failures}")
                        rejected_candidates.append({"symbol": sym, "trade": r, "reasons": failures})
                        await audit_trade_rejection(
                            pre_session,
                            symbol=sym,
                            trade_data=r,
                            reasons=failures,
                            stage="precommit_gate",
                        )

            # Invariant: Precommit atomic pair check
            pc_pair_approved: dict[str, list[tuple[str, dict]]] = {}
            for sym, r in precommit_approved:
                pgid = r.get("pair_group_id")
                if pgid:
                    pc_pair_approved.setdefault(pgid, []).append((sym, r))

            pc_pair_rejected: set[str] = set()
            for cand in rejected_candidates:
                pgid = cand.get("trade", {}).get("pair_group_id")
                if pgid:
                    pc_pair_rejected.add(pgid)

            filtered_precommit = []
            for sym, r in precommit_approved:
                pgid = r.get("pair_group_id")
                if pgid and (pgid in pc_pair_rejected or len(pc_pair_approved.get(pgid, [])) < 2):
                    logger.warning(f"[PreCommitGate] Atomic pair violation: dropping {sym} in pair {pgid}.")
                    rejected_candidates.append(
                        {"symbol": sym, "trade": r, "reasons": [f"precommit_pair_broken in {pgid}"]}
                    )
                else:
                    filtered_precommit.append((sym, r))

            actionable = filtered_precommit
        except Exception as e:
            logger.critical(
                f"[RiskGateNode] TradePreCommitGate check failed with error: {e}. Failing closed -> clearing actionable trades.",
                exc_info=True,
            )
            actionable = []

    summary["portfolio_synthesis_approved"] = [sym for sym, r in actionable]

    # 6. Telegram Operator Proposal Notifications
    auto_execute = False
    if scheduler and hasattr(scheduler, "settings"):
        auto_execute = bool(scheduler.settings.get("trading", {}).get("auto_execute", False))

    if actionable:
        if not auto_execute:
            await send_proposal_notifications(actionable)
            summary["execution"] = {"status": "pending_approval", "count": len(actionable)}
        else:
            logger.info(
                f"[RiskGateNode] auto_execute=true: Routing {len(actionable)} trade(s) directly to execution node."
            )
            summary["execution"] = {"status": "auto_execute_pending", "count": len(actionable)}
    else:
        logger.info("[Step 7b] No actionable buy/sell decisions this cycle.")
        summary["execution"] = {"status": "no_actionable_decisions"}

    # 7. Check for negotiable rejections for bidirectional re-planning
    is_negotiable = False
    rejection_feedback = None
    negotiable_items = []
    current_refinement = state.get("refinement_count", 0)

    if rejected_candidates and current_refinement < 2:
        from monika.application.graph.nodes.plan_refinement_node import _is_reason_negotiable

        negotiable_items = [
            item for item in rejected_candidates if _is_reason_negotiable(" ".join(item.get("reasons", [])))
        ]
        if negotiable_items:
            is_negotiable = True
            rejection_feedback = {"rejected_items": negotiable_items}
            logger.info(
                f"[RiskGateNode] Detected {len(negotiable_items)} negotiable rejections. "
                f"Iteration {current_refinement + 1}/2."
            )
            if not actionable:
                summary["execution"] = {"status": "routing_to_plan_refinement", "rejected_count": len(negotiable_items)}

    return {
        "summary": summary,
        "asset_analyses": state.get("asset_analyses", {}),
        "actionable_trades": actionable,
        "approved_trades": actionable,
        "is_negotiable_rejection": is_negotiable and not actionable,
        "negotiable_rejections": negotiable_items,
        "rejection_feedback": rejection_feedback,
    }
