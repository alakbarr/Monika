# ==============================================================================
# File: graph/nodes/risk/quant_arbitration.py
# Monika Quant Alpha Opportunity Evaluation & Signal Arbitration Sub-Node
# ==============================================================================

"""
Evaluates algorithmic quant alphas from StrategyRegistry across candidate symbols
and executes signal arbitration to defend against LLM hallucination and promote valid setups.
"""

from __future__ import annotations

import json
import logging
from typing import Any, AsyncContextManager, Dict, List, Mapping, Tuple

from monika.application.graph.nodes.risk.level_synthesizer import resolve_and_repair_levels
from monika.core.risk.quant_scorecard import attach_quant_scorecard, build_quant_scorecard
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.Risk.QuantArbitration")


def _graph_store() -> GraphStorePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


_ORTHOGONAL_QUANT_STRATEGIES: frozenset[str] = frozenset(
    {
        "london_gold_breakout",
        "asia_brk_metals",
        "metals_donchian_trend",
        "crypto_donchian_h4",
        "crypto_asymmetric_trend",
        "fx_yield_carry_jpy",
        "connors_rsi2_equity",
        "equity_intraday_gap_fade",
        "index_ibs_pullback",
    }
)


def _is_orthogonal_quant_strategy(strat_id: str, sig_meta_dict: dict[str, Any]) -> bool:
    return bool(
        sig_meta_dict.get("macro_gate_exempt")
        or sig_meta_dict.get("pretrade_profile")
        or strat_id in _ORTHOGONAL_QUANT_STRATEGIES
    )


def _extract_regime_label(regime_dict: Any) -> str:
    if isinstance(regime_dict, dict):
        return str(regime_dict.get("regime") or "")
    return str(regime_dict or "")


async def _persist_suppressed_evaluations(
    *,
    store: GraphStorePort,
    session: Any,
    symbol: str,
    r: Dict[str, Any],
    brief_id: Any,
    is_actionable_originally: bool,
    observed_quant_signal: Any,
    quant_held_incubating: bool,
    arb_res: Any,
    regime_label: str,
) -> None:
    """Persist suppressed AI status and suppressed/held Quant evaluations so audit trail is never lost."""
    changed = False
    reason_text = str(
        getattr(arb_res, "arbitration_reason", "") or getattr(arb_res, "selected_source", "") or "suppressed"
    )
    if is_actionable_originally and r.get("analysis_id"):
        ana = await store.get_asset_analysis(int(r["analysis_id"]), tx=session)
        if ana is not None:
            setattr(ana, "execution_status", "suppressed")
            setattr(ana, "arbitration_reason", reason_text)
            changed = True

    if observed_quant_signal is not None:
        q_sid = str(getattr(observed_quant_signal, "strategy_id", "") or "alpha")
        q_dir = str(getattr(observed_quant_signal, "direction", "") or "").lower()
        q_conf = float(getattr(observed_quant_signal, "confidence", 0.0) or 0.0)
        eval_status = "held" if quant_held_incubating else "suppressed"
        eval_reason = f"incubating_held: {reason_text}" if quant_held_incubating else reason_text
        q_ep = getattr(observed_quant_signal, "entry_price", None)
        q_sl = getattr(observed_quant_signal, "stop_loss", None)
        q_tp = getattr(observed_quant_signal, "take_profit", None)
        q_ep_f = float(q_ep) if isinstance(q_ep, (int, float)) else None
        q_sl_f = float(q_sl) if isinstance(q_sl, (int, float)) else None
        q_tp_f = float(q_tp) if isinstance(q_tp, (int, float)) else None
        suppressed_ana = await store.create_asset_analysis(
            symbol=symbol,
            brief_id=brief_id,
            decision=str(getattr(arb_res, "decision", "wait") or "wait").lower(),
            confidence=q_conf,
            risk_multiplier=float(getattr(arb_res, "risk_multiplier", 1.0) or 1.0),
            entry_price=q_ep_f,
            stop_loss=q_sl_f,
            take_profit=q_tp_f,
            decision_source=f"quant_{q_sid}",
            source_strategy_id=q_sid,
            arbitration_reason=eval_reason,
            market_regime_at_analysis=regime_label,
            tx=session,
        )
        if getattr(suppressed_ana, "id", None) is not None:
            setattr(suppressed_ana, "execution_status", eval_status)
            setattr(suppressed_ana, "execution_notes", f"quant_{q_sid}:{q_dir}:{eval_reason}"[:500])
            scorecard = build_quant_scorecard(
                strategy_id=q_sid,
                direction=q_dir or str(getattr(arb_res, "decision", "wait")).lower(),
                confidence=q_conf,
                entry_price=q_ep_f,
                stop_loss=q_sl_f,
                take_profit=q_tp_f,
                regime=regime_label or "UNKNOWN",
                evidence_status=eval_status,
            )
            attach_quant_scorecard(suppressed_ana, scorecard)
            changed = True

    if changed:
        await store.commit_tx(tx=session)


async def run_quant_arbitration(
    scheduler: Any,
    actionable: List[Tuple[str, Dict[str, Any]]],
    asset_analyses: Dict[str, Any],
    state: Mapping[str, Any],
) -> Tuple[List[Tuple[str, Dict[str, Any]]], List[Dict[str, Any]]]:
    """
    Applies SignalArbitrator defense, quant alpha opportunity evaluation,
    and market regime scaling to candidate trade proposals.
    """
    from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator
    from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime
    from monika.application.analysis.strategies.base_strategy import QUARANTINED_STRATEGY_IDS, StrategyTier
    from monika.application.analysis.strategies.decay_monitor import get_strategy_decay_monitor
    from monika.application.analysis.strategies.pretrade_gate import TOXIC_PAIRS, TOXIC_STRATEGIES
    from monika.application.analysis.strategies.registry import StrategyRegistry
    from monika.domain.ports import get_default_evidence_store

    decision_mode = str(
        (getattr(scheduler, "settings", {}) or {}).get("trading", {}).get("decision_mode") or ""
    ).lower()
    if decision_mode == "ai_only":
        logger.debug("[QuantArbitration] Skipping quant arbitration (decision_mode=ai_only).")
        return list(actionable), []

    arbitrator = SignalArbitrator(scheduler.settings)
    decay_mon = get_strategy_decay_monitor()

    filtered_actionable: List[Tuple[str, Dict[str, Any]]] = []
    rejected_candidates: List[Dict[str, Any]] = []
    actionable = list(actionable)

    candidate_map: Dict[str, Tuple[Dict[str, Any], bool]] = {}
    for sym, r in actionable:
        if not isinstance(r, dict):
            continue
        dec = str(r.get("decision", "")).lower()
        if not r.get("success", True) or dec not in ("buy", "sell", "wait", "avoid", "skip"):
            logger.warning(
                f"[QuantArbitration] Skipping actionable {sym} due to invalid/errored Stage 2 state (decision={dec!r})."
            )
            continue
        if dec == "skip":
            logger.debug(
                f"[QuantArbitration] Skipping actionable {sym} as Stage 2 analysis was skipped (decision='skip')."
            )
            continue
        candidate_map[sym] = (dict(r), True)

    analysis_items = (
        asset_analyses.items()
        if isinstance(asset_analyses, dict)
        else [(x.get("symbol"), x) for x in asset_analyses if isinstance(x, dict)]
    )
    for sym, r in analysis_items:
        if not sym or sym in candidate_map or not isinstance(r, dict):
            continue
        dec = str(r.get("decision", "")).lower()
        if not r.get("success", True) or dec not in ("buy", "sell", "wait", "avoid", "skip"):
            logger.warning(
                f"[QuantArbitration] Skipping {sym} due to invalid/errored Stage 2 state (decision={dec!r})."
            )
            continue
        if dec == "skip":
            logger.debug(f"[QuantArbitration] Skipping {sym} as Stage 2 analysis was skipped (decision='skip').")
            continue
        # Bug #63: If symbol was not actionable originally (e.g. filtered by ReflectionNode/PortfolioJudge),
        # force decision to 'wait' in candidate map so it cannot resurrect an un-promoted LLM trade.
        r_copy = dict(r)
        if dec in ("buy", "sell") or r.get("reflection_filtered"):
            r_copy["decision"] = "wait"
        candidate_map[sym] = (r_copy, False)

    store = _graph_store()
    async with get_session() as session:
        vix_val = 15.0
        try:
            vix_close = await store.get_latest_vix_close(tx=session)
            if vix_close:
                vix_val = float(vix_close)
        except Exception as exc:
            logger.debug("QuantArbitration VIX lookup skipped: %s", exc)

        for sym, (r, is_actionable_originally) in candidate_map.items():
            if r.get("arbitrated_by"):
                logger.info(
                    f"[QuantArbitration] {sym} already arbitrated by {r.get('arbitrated_by')}, skipping duplicate arbitration."
                )
                if r.get("decision") in ("buy", "sell"):
                    filtered_actionable.append((sym, r))
                else:
                    if is_actionable_originally:
                        rejected_candidates.append(
                            {"symbol": sym, "trade": r, "reasons": [f"previously_arbitrated: {r.get('decision')}"]}
                        )
                continue

            try:
                regime_dict = await classify_market_regime(session, sym, scheduler.settings)
            except Exception:
                regime_dict = {}

            # Evaluate quant alphas from StrategyRegistry for this symbol & market regime
            active_quant_signal = None
            observed_quant_signal = None
            quant_held_incubating = False
            try:
                regime_str = regime_dict.get("regime") if isinstance(regime_dict, dict) else str(regime_dict or "")
                quant_signals = await StrategyRegistry.evaluate_all(
                    session=session,
                    symbol=sym,
                    settings=scheduler.settings,
                    current_regime=regime_str,
                )
                if quant_signals:
                    ev_store = get_default_evidence_store()
                    valid_sigs = []
                    for s in quant_signals:
                        if not getattr(s, "valid", False) or getattr(s, "direction", None) not in ("buy", "sell"):
                            continue
                        sid = str(getattr(s, "strategy_id", "") or "")
                        if (
                            not sid
                            or sid == "equity_gap_fade_bear_short"
                            or sid in QUARANTINED_STRATEGY_IDS
                            or sid in TOXIC_STRATEGIES
                            or (sid, sym.upper()) in TOXIC_PAIRS
                        ):
                            continue
                        if not decay_mon.is_tradeable(sid):
                            continue
                        tier = StrategyRegistry.get_tier(sid, symbol=sym)
                        if tier == StrategyTier.QUARANTINED:
                            continue
                        ev_ok = tier == StrategyTier.VALIDATED
                        if not ev_ok and ev_store is not None:
                            try:
                                ev_ok, _ = ev_store.is_strategy_eligible_to_trade(sid, symbol=sym)
                            except TypeError:
                                ev_ok, _ = ev_store.is_strategy_eligible_to_trade(sid)
                        is_ready = bool(decay_mon.is_live_ready(sid))
                        if not ev_ok and not is_ready:
                            continue
                        valid_sigs.append(s)

                    if valid_sigs:

                        def _sig_prio(s):
                            sid = str(getattr(s, "strategy_id", "") or "")
                            tier = StrategyRegistry.get_tier(sid, symbol=sym)
                            is_ready = bool(decay_mon.is_live_ready(sid))
                            conf = float(getattr(s, "confidence", 0.0) or 0.0)
                            s_meta = getattr(s, "meta", None)
                            rank_score = (
                                float(s_meta.get("ranking_score", 0.0) or 0.0) if isinstance(s_meta, dict) else 0.0
                            )
                            return (1 if (tier == StrategyTier.VALIDATED or is_ready) else 0, conf, rank_score)

                        valid_sigs.sort(key=_sig_prio, reverse=True)
                        active_quant_signal = valid_sigs[0]
                        strat_id = str(getattr(active_quant_signal, "strategy_id", "") or "")
                        sig_meta = getattr(active_quant_signal, "meta", None)
                        sig_meta_dict = sig_meta if isinstance(sig_meta, dict) else {}
                        is_orthogonal = _is_orthogonal_quant_strategy(strat_id, sig_meta_dict)
                        tier = StrategyRegistry.get_tier(strat_id, symbol=sym)
                        is_validated_ready = (tier == StrategyTier.VALIDATED) or bool(decay_mon.is_live_ready(strat_id))
                        if not is_validated_ready and is_orthogonal and ev_store is not None:
                            try:
                                ev_ok_sel, _ = ev_store.is_strategy_eligible_to_trade(strat_id, symbol=sym)
                            except TypeError:
                                ev_ok_sel, _ = ev_store.is_strategy_eligible_to_trade(strat_id)
                            is_validated_ready = bool(ev_ok_sel) and bool(decay_mon.is_tradeable(strat_id))
                        if not is_validated_ready:
                            active_quant_signal.meta = dict(sig_meta_dict)
                            active_quant_signal.meta["is_incubating"] = True
                            if not is_actionable_originally:
                                observed_quant_signal = active_quant_signal
                                quant_held_incubating = True
                                active_quant_signal = None
                        else:
                            observed_quant_signal = active_quant_signal
            except Exception as q_err:
                logger.debug(f"[QuantArbitration] Quant signal evaluation for {sym} non-fatal: {q_err}")

            llm_dec = {
                "decision": r.get("decision", "wait"),
                "confidence": float(r.get("confidence", 0.5) or 0.5),
                "risk_multiplier": float(r.get("risk_multiplier", 1.0) or 1.0),
                "entry_price": r.get("entry_price"),
                "stop_loss": r.get("stop_loss"),
                "take_profit": r.get("take_profit"),
                "rationale": r.get("rationale", ""),
                "decision_source": r.get(
                    "decision_source", "llm_debate" if is_actionable_originally else "stage2_per_asset"
                ),
            }

            arb_res = await arbitrator.arbitrate(
                session=session,
                symbol=sym,
                quant_signal=active_quant_signal,
                llm_decision=llm_dec,
                vix_level=vix_val,
                regime_info=regime_dict,
            )

            if arb_res.decision in ("avoid", "wait"):
                if is_actionable_originally:
                    logger.info(
                        f"[QuantArbitration] {sym} suppressed by SignalArbitrator: {arb_res.arbitration_reason}"
                    )
                    rejected_candidates.append(
                        {"symbol": sym, "trade": r, "reasons": [f"signal_arbitrator: {arb_res.arbitration_reason}"]}
                    )
                if is_actionable_originally or observed_quant_signal is not None:
                    await _persist_suppressed_evaluations(
                        store=store,
                        session=session,
                        symbol=sym,
                        r=r,
                        brief_id=state.get("brief_id"),
                        is_actionable_originally=is_actionable_originally,
                        observed_quant_signal=observed_quant_signal,
                        quant_held_incubating=quant_held_incubating,
                        arb_res=arb_res,
                        regime_label=_extract_regime_label(regime_dict),
                    )
            else:
                r["risk_multiplier"] = arb_res.risk_multiplier
                if arb_res.selected_source == "concordant":
                    r["confidence"] = arb_res.confidence
                    r["was_concordant"] = True
                    r["decision_source"] = "concordant"
                    if active_quant_signal and getattr(active_quant_signal, "strategy_id", None):
                        r["source_strategy_id"] = active_quant_signal.strategy_id
                    q_meta = getattr(active_quant_signal, "meta", None)
                    if isinstance(q_meta, dict) and isinstance(q_meta.get("trailing_override"), dict):
                        r["trailing_override"] = dict(q_meta["trailing_override"])
                        r["trailing_override_json"] = json.dumps(q_meta["trailing_override"])
                elif arb_res.selected_source in ("quant", "quant_conviction_precedence", "timesfm_tie_break_quant"):
                    r["decision"] = arb_res.decision
                    r["confidence"] = arb_res.confidence
                    if arb_res.entry_price:
                        r["entry_price"] = arb_res.entry_price
                    if arb_res.stop_loss:
                        r["stop_loss"] = arb_res.stop_loss
                    if arb_res.take_profit:
                        r["take_profit"] = arb_res.take_profit
                    strat_id_meta = (
                        arb_res.meta.get("strategy_id")
                        or (getattr(active_quant_signal, "strategy_id", None) if active_quant_signal else None)
                        or "alpha"
                    )
                    r["decision_source"] = f"quant_{strat_id_meta}"
                    if active_quant_signal and getattr(active_quant_signal, "strategy_id", None):
                        r["source_strategy_id"] = active_quant_signal.strategy_id
                    q_meta = getattr(active_quant_signal, "meta", None)
                    if isinstance(q_meta, dict) and isinstance(q_meta.get("trailing_override"), dict):
                        r["trailing_override"] = dict(q_meta["trailing_override"])
                        r["trailing_override_json"] = json.dumps(q_meta["trailing_override"])
                    if not is_actionable_originally:
                        logger.info(
                            f"[QuantArbitration] Quant strategy {r.get('source_strategy_id')} promoted {sym} from WAIT to {arb_res.decision.upper()} via SignalArbitrator"
                        )

                analysis_id = r.get("analysis_id")
                ana: Any = await store.get_asset_analysis(int(analysis_id), tx=session) if analysis_id else None

                # When a WAIT symbol is legitimately promoted to BUY/SELL by a live-ready Quant strategy
                # and has no analysis_id yet, create a new AssetAnalysis record in DB so execution_node won't fail.
                if ana is None and analysis_id is None and str(r.get("decision", "")).lower() in ("buy", "sell"):
                    brief_id = state.get("brief_id")
                    strat_id = r.get("source_strategy_id") or arb_res.meta.get("strategy_id", "alpha")
                    val_sl = r.get("stop_loss")
                    val_tp = r.get("take_profit")
                    val_ep = r.get("entry_price")
                    ana = await store.create_asset_analysis(
                        symbol=sym,
                        brief_id=brief_id,
                        decision=str(r.get("decision", "wait")).lower(),
                        confidence=float(r.get("confidence", 0.7) or 0.7),
                        risk_multiplier=float(r.get("risk_multiplier", 1.0) or 1.0),
                        entry_price=float(val_ep) if val_ep is not None else None,
                        stop_loss=float(val_sl) if val_sl is not None else None,
                        take_profit=float(val_tp) if val_tp is not None else None,
                        decision_source=r.get("decision_source", f"quant_{strat_id}"),
                        source_strategy_id=r.get("source_strategy_id", strat_id),
                        arbitration_reason=arb_res.arbitration_reason or r.get("arbitration_reason", ""),
                        market_regime_at_analysis=str(
                            (regime_dict.get("regime") if isinstance(regime_dict, dict) else regime_dict) or ""
                        ),
                        tx=session,
                    )
                    if ana.id is None:
                        logger.error(
                            f"[QuantArbitration] Database flush failed to generate ID for {sym} — failing closed."
                        )
                        continue
                    r["analysis_id"] = ana.id

                # Single-pass level resolution and geometry repair
                if str(r.get("decision", "")).upper() in ("BUY", "SELL"):
                    await resolve_and_repair_levels(
                        session=session,
                        scheduler=scheduler,
                        symbol=sym,
                        r=r,
                        ana=ana,
                        state_asset_analyses=state.get("asset_analyses"),
                    )

                # Persist arbitrated decision and levels to DB AssetAnalysis
                if ana:
                    ana.decision = str(r["decision"]).lower()
                    r["decision"] = ana.decision
                    ana.confidence = r["confidence"]
                    ana.risk_multiplier = r["risk_multiplier"]
                    if r.get("entry_price") is not None:
                        ana.entry_price = r["entry_price"]
                        if getattr(ana, "price_at_analysis", None) is None and float(r["entry_price"]) > 0:
                            ana.price_at_analysis = float(r["entry_price"])
                    if r.get("stop_loss") is not None:
                        ana.stop_loss = r["stop_loss"]
                    if r.get("take_profit") is not None:
                        ana.take_profit = r["take_profit"]
                    if r.get("decision_source"):
                        ana.decision_source = r["decision_source"]
                    if r.get("arbitration_reason"):
                        ana.arbitration_reason = r["arbitration_reason"]
                    if r.get("source_strategy_id"):
                        ana.source_strategy_id = r["source_strategy_id"]

                    # Quantitative & concordant proposals backed by a quant signal must carry
                    # an explicit scorecard when LLM confluence_score is absent.
                    dec_src_str = str(r.get("decision_source", ""))
                    needs_quant_scorecard = dec_src_str.startswith("quant_") or (
                        dec_src_str == "concordant" and getattr(ana, "confluence_score", None) is None
                    )
                    if needs_quant_scorecard and str(ana.decision).lower() in ("buy", "sell"):
                        scorecard = build_quant_scorecard(
                            strategy_id=ana.source_strategy_id or r.get("source_strategy_id"),
                            direction=ana.decision,
                            confidence=ana.confidence,
                            entry_price=ana.entry_price,
                            stop_loss=ana.stop_loss,
                            take_profit=ana.take_profit,
                            regime=(
                                regime_dict.get("regime")
                                if isinstance(regime_dict, dict)
                                else str(regime_dict or "UNKNOWN")
                            ),
                            evidence_status=str(arb_res.meta.get("evidence_status", "arbitrated")),
                        )
                        attach_quant_scorecard(ana, scorecard)
                        r["quant_scorecard"] = scorecard

                    await store.commit_tx(tx=session)
                    logger.info(
                        f"[QuantArbitration] Persisted arbitrated trade {sym} ({ana.decision.upper()}) to AssetAnalysis #{ana.id}"
                    )

                # Ensure promoted or existing actionable trades have valid analysis_id
                is_promoted_quant = not is_actionable_originally and str(r.get("decision_source", "")).startswith(
                    "quant_"
                )
                if (
                    (is_actionable_originally or is_promoted_quant)
                    and r.get("analysis_id") is not None
                    and str(r.get("decision", "")).lower() in ("buy", "sell")
                ):
                    filtered_actionable.append((sym, r))
                    has_tuple = any(isinstance(item, tuple) and item[0] == sym for item in actionable)
                    has_dict = any(isinstance(item, dict) and item.get("symbol") == sym for item in actionable)
                    if not (has_tuple or has_dict):
                        actionable.append((sym, r))
                else:
                    actionable = [
                        item
                        for item in actionable
                        if not (
                            (isinstance(item, tuple) and item[0] == sym)
                            or (isinstance(item, dict) and item.get("symbol") == sym)
                            or item is r
                        )
                    ]
                if isinstance(asset_analyses, dict) and sym in asset_analyses:
                    if isinstance(asset_analyses[sym], dict):
                        asset_analyses[sym] = {**asset_analyses[sym], **r}

    return filtered_actionable, rejected_candidates
