# ==============================================================================
# File: graph/nodes/debate/debate_judge_node.py
# ==============================================================================

import asyncio
import inspect
import json
import math
import logging
from typing import Any, AsyncContextManager, Dict, Optional, Tuple

from langchain_core.runnables.config import RunnableConfig

from monika.application.analysis.debate.adjustment_validator import validate_and_apply_judge_adjustments
from monika.application.analysis.debate.investment_judge import evaluate_debate, has_degraded_or_parse_error
from monika.application.analysis.memory.decision_log import DecisionLogger
from monika.application.graph.nodes.debate._judge_session_helpers import (
    PerCallToolExecutor,
    enforce_judge_client_limits,
    is_transient_or_empty_verdict,
    load_brier_snapshot_short_tx,
    resolve_judge_fallback_client,
    run_lie_detector_check,
)
from monika.application.graph.nodes.debate.helpers import (
    sync_facade_patches,
)
from monika.application.graph.state import TradingState
from monika.domain.ports.graph_runtime_port import GraphRuntimePort
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.Debate.DebateJudgeNode")


def _graph_store() -> GraphStorePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def _graph_runtime() -> GraphRuntimePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


def get_client_for_task(task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
    return _graph_runtime().get_client_for_task(task_role, settings)


def _num_val(v: Any) -> Optional[float]:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError, TypeError:
            return None
    return None


def _fail_closed_verdict(sym: str, reason: str) -> Tuple[str, None, Dict[str, Any]]:
    logger.warning(f"[{sym}] {reason} — failing closed.")
    return (
        sym,
        None,
        {
            "final_decision": "avoid",
            "decision": "wait",
            "reason": reason,
            "risk_multiplier": 0.0,
            "fail_closed_triggered": True,
        },
    )


def _check_debate_inputs_valid(
    sym: str, original_context: Any, verified_bull_claim: Any, bear_dissent: Any
) -> Optional[Tuple[str, None, Dict[str, Any]]]:
    if not original_context or not verified_bull_claim or not bear_dissent:
        missing_reason = (
            "missing_bull_advocacy"
            if not verified_bull_claim
            else ("missing_bear_dissent" if not bear_dissent else "missing_original_context")
        )
        return _fail_closed_verdict(sym, missing_reason)

    bull_degraded = has_degraded_or_parse_error(verified_bull_claim)
    bear_degraded = has_degraded_or_parse_error(bear_dissent)
    if bull_degraded or bear_degraded:
        return _fail_closed_verdict(sym, "degraded_bull_advocacy" if bull_degraded else "degraded_bear_dissent")
    return None


async def _run_judge_adjudication_with_retry(
    judge_client: Any,
    sym: str,
    enriched_context: Any,
    verified_bull_claim: Any,
    bear_dissent: Any,
    bull_rebuttal: Any,
    fact_sheet: Dict[str, Any],
    judge_tool_executor: Any,
    settings: Dict[str, Any],
) -> Dict[str, Any]:
    _, turn_timeout = enforce_judge_client_limits(judge_client, settings)
    eval_params = inspect.signature(evaluate_debate).parameters
    accepts_exec = "tool_executor" in eval_params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in eval_params.values()
    )
    eval_kwargs: Dict[str, Any] = {"bull_rebuttal": bull_rebuttal, "fact_sheet": fact_sheet}
    if accepts_exec:
        eval_kwargs["tool_executor"] = judge_tool_executor

    first_err: Optional[BaseException] = None
    verdict: Any = None
    try:
        async with asyncio.timeout(turn_timeout):
            verdict = await evaluate_debate(
                judge_client, sym, enriched_context, verified_bull_claim, bear_dissent, **eval_kwargs
            )
    except Exception as judge_err:
        first_err = judge_err
        logger.warning(f"[{sym}] Judge adjudication attempt 1 failed ({judge_err}).")

    if first_err is None and not is_transient_or_empty_verdict(verdict):
        return verdict

    retry_client = judge_client
    if is_transient_or_empty_verdict(verdict, first_err):
        fb_client = resolve_judge_fallback_client(settings, get_client_for_task)
        if fb_client is not None:
            retry_client = fb_client
            _, turn_timeout = enforce_judge_client_limits(retry_client, settings)
            logger.warning(f"[{sym}] Auto-falling back Judge to gemini-3.1-flash-lite (High) after 503/empty verdict.")

    async with asyncio.timeout(turn_timeout):
        return await evaluate_debate(
            retry_client, sym, enriched_context, verified_bull_claim, bear_dissent, **eval_kwargs
        )


def _apply_desk_risk_veto_or_caution(
    sym: str, deb: Dict[str, Any], fact_sheet: Dict[str, Any], verdict: Dict[str, Any]
) -> None:
    desk_verdict = deb.get("desk_specialist_verdict") or fact_sheet.get("desk_specialist_verdict", {})
    if desk_verdict.get("risk_veto"):
        veto_reasons = "; ".join(desk_verdict.get("veto_reasons") or ["Specialized desk risk veto enforced"])
        logger.warning(f"[{sym}] Enforcing Swarm Desk Risk Veto (Majority/Hard Risk): {veto_reasons}")
        verdict["final_decision"] = "avoid"
        verdict["risk_multiplier"] = 0.0
        verdict["recommended_multiplier"] = 0.0
        verdict["reason"] = (verdict.get("reason") or "") + f" [DESK VETO: {veto_reasons}]"
    elif desk_verdict.get("caution_flag"):
        caution_reasons = "; ".join(desk_verdict.get("veto_reasons") or ["Minority desk dissent recorded"])
        logger.info(f"[{sym}] Swarm Desk Minority Caution Flag: {caution_reasons}")
        curr_mult = float(verdict.get("risk_multiplier") or verdict.get("recommended_multiplier") or 1.0)
        halved = min(curr_mult, 0.50)
        verdict["risk_multiplier"] = halved
        verdict["recommended_multiplier"] = halved
        verdict["reason"] = (verdict.get("reason") or "") + f" [DESK CAUTION (Risk halved): {caution_reasons}]"


def _apply_validated_adjustments(ana: Any, r: Any, verdict: Dict[str, Any], entry_zone_data: Dict[str, Any]) -> None:
    ana.was_debate_modified = True
    adj_entry = verdict.get("adjusted_entry")
    if adj_entry is not None:
        entry_zone_data["price"] = float(adj_entry)
        ana.entry_zone = json.dumps(entry_zone_data)
        if isinstance(r, dict):
            r["entry_price"] = float(adj_entry)
    adj_sl = verdict.get("adjusted_sl")
    if adj_sl is not None:
        ana.stop_loss = float(adj_sl)
        if isinstance(r, dict):
            r["stop_loss"] = float(adj_sl)
    adj_tp = verdict.get("adjusted_tp")
    if adj_tp is not None:
        ana.take_profit = float(adj_tp)
        if isinstance(r, dict):
            r["take_profit"] = float(adj_tp)


async def _verify_judge_decision_and_confluence(
    session: Any,
    state: TradingState,
    sym: str,
    ana: Any,
    r: Any,
    deb: Dict[str, Any],
    original_context: Dict[str, Any],
    fact_sheet: Dict[str, Any],
    verdict: Dict[str, Any],
    settings: Dict[str, Any],
) -> str:
    final_dec = str(verdict.get("final_decision", "")).strip().lower()
    orig_decision = str(original_context.get("decision", getattr(ana, "decision", "wait"))).strip().lower()

    trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
    raw_min_conf = trading_cfg.get("auto_execute_min_confluence") if isinstance(trading_cfg, dict) else None
    min_conf = (
        int(raw_min_conf)
        if isinstance(raw_min_conf, (int, float)) and not isinstance(raw_min_conf, bool) and int(raw_min_conf) >= 5
        else 5
    )

    if final_dec in ("buy", "sell") and (orig_decision == "wait" or orig_decision != final_dec):
        from monika.application.analysis.validators.confluence_verifier import verify_confluence

        ana.decision = final_dec
        computed_score = getattr(ana, "confluence_score", 0) or 0
        if hasattr(session, "execute"):
            try:
                conf_verif = await verify_confluence(session, ana, settings)
                computed_score = int(conf_verif.get("computed_score", 0))
            except Exception as c_err:
                logger.debug(f"[{sym}] verify_confluence failed in debate_judge_node: {c_err}")
        else:
            pre_map = dict(state).get("precomputed_confluence")
            if isinstance(pre_map, dict) and sym in pre_map and isinstance(pre_map[sym], dict):
                computed_score = int(pre_map[sym].get(f"{final_dec}_score", computed_score))

        raw_spec = fact_sheet.get("specialist_consensus") if isinstance(fact_sheet, dict) else None
        spec_consensus = raw_spec if isinstance(raw_spec, dict) else {}
        unanimous = spec_consensus.get("unanimous_agreement", False)
        cons_dir = str(spec_consensus.get("consensus_direction") or "").lower()

        if computed_score < min_conf or (unanimous and cons_dir and cons_dir != final_dec):
            logger.warning(
                f"[{sym}] Judge override from '{orig_decision}' to '{final_dec}' canceled: "
                f"factual computed_score={computed_score} < {min_conf} or opposes unanimous specialist consensus ({cons_dir}). Reverting to 'wait'."
            )
            final_dec = "wait"
            verdict["final_decision"] = "wait"
            verdict["risk_multiplier"] = 0.0
            ana.decision = "wait"
        else:
            ana.confluence_score = computed_score
            if isinstance(r, dict):
                r["confluence_score"] = computed_score
            verdict["confluence_score"] = computed_score
            rm = float(verdict.get("risk_multiplier") or 1.0)
            calibrated_conf = min(ana.confidence or 0.80, max(0.50, round(rm * 0.85, 2)))
            ana.confidence = calibrated_conf
            if isinstance(r, dict):
                r["confidence"] = calibrated_conf

    curr_conf_score = getattr(ana, "confluence_score", None)
    if final_dec in ("buy", "sell") and (not isinstance(curr_conf_score, (int, float)) or curr_conf_score < min_conf):
        final_dec = await _hydrate_or_demote_confluence(
            session, state, sym, ana, r, deb, original_context, fact_sheet, verdict, settings, final_dec, min_conf
        )
    return final_dec


async def _hydrate_or_demote_confluence(
    session: Any,
    state: TradingState,
    sym: str,
    ana: Any,
    r: Any,
    deb: Dict[str, Any],
    original_context: Dict[str, Any],
    fact_sheet: Dict[str, Any],
    verdict: Dict[str, Any],
    settings: Dict[str, Any],
    final_dec: str,
    min_conf: int,
) -> str:
    precomp_sources = [
        state.get("precomputed_confluence"),
        deb.get("precomputed_confluence"),
        r.get("precomputed_confluence") if isinstance(r, dict) else None,
        original_context.get("precomputed_confluence") if isinstance(original_context, dict) else None,
        fact_sheet.get("precomputed_confluence") if isinstance(fact_sheet, dict) else None,
    ]
    hydrated_conf: Optional[int] = None
    score_keys = (
        ("buy_score", "long_score", "score", "total_score", "confluence_score")
        if final_dec == "buy"
        else ("sell_score", "short_score", "score", "total_score", "confluence_score")
    )
    for src in precomp_sources:
        if not isinstance(src, dict):
            continue
        nested = src.get(sym)
        target_dict = nested if isinstance(nested, dict) else src
        for sk in score_keys:
            val = target_dict.get(sk)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= min_conf:
                hydrated_conf = int(val)
                break
        if hydrated_conf is not None:
            break

    if (hydrated_conf is None or hydrated_conf < min_conf) and hasattr(session, "execute"):
        try:
            from monika.application.analysis.calculators.confluence_calculator import calculate_confluence

            conf_res = await calculate_confluence(
                session=session,
                symbol=sym,
                direction=final_dec,
                entry_price=getattr(ana, "entry_price", None),
                sl=getattr(ana, "stop_loss", None),
                tp=getattr(ana, "take_profit", None),
                settings=settings,
            )
            calc_s = conf_res.get("computed_score")
            if isinstance(calc_s, (int, float)) and calc_s >= min_conf:
                hydrated_conf = int(calc_s)
        except Exception as calc_err:
            logger.debug(f"[{sym}] calculate_confluence inline fallback failed in debate_judge_node: {calc_err}")

    if hydrated_conf is None or hydrated_conf < min_conf:
        logger.warning(
            f"[{sym}] Rejecting trade: confluence score ({hydrated_conf}) < {min_conf} without synthetic elevation. Demoting to 'wait'."
        )
        verdict["final_decision"] = "wait"
        verdict["risk_multiplier"] = 0.0
        verdict["reason"] = f"Insufficient confluence score ({hydrated_conf or 0} < {min_conf})"
        ana.decision = "wait"
        ana.confluence_score = hydrated_conf or 0
        if isinstance(r, dict):
            r["confluence_score"] = hydrated_conf or 0
            r["decision"] = "wait"
        verdict["confluence_score"] = hydrated_conf or 0
        return "wait"

    ana.confluence_score = hydrated_conf
    if isinstance(r, dict):
        r["confluence_score"] = hydrated_conf
    verdict["confluence_score"] = hydrated_conf
    return final_dec


def _resolve_symbol_price_digits(sym: str) -> int:
    try:
        from monika.domain.market.instrument_identity import resolve_instrument_identity

        ident = resolve_instrument_identity(sym)
        if ident.point_size > 0:
            return max(0, int(round(-math.log10(ident.point_size))))
    except Exception:
        sym_u = sym.upper()
        if "JPY" in sym_u:
            return 3
        if any(k in sym_u for k in ("BTC", "ETH", "XAU", "GOLD", "OIL", "US30", "US500", "USTEC")):
            return 2
    return 5


def _try_proposed_claim_geometry(
    ana: Any,
    r: Any,
    prop_source: Any,
    entry_zone_data: Dict[str, Any],
    entry_px: Optional[float],
    curr_sl: Optional[float],
    curr_tp: Optional[float],
    valid_pair_fn: Any,
) -> Tuple[Optional[Tuple[float, float]], Optional[float], Optional[float], Optional[float]]:
    if not isinstance(prop_source, dict):
        return None, entry_px, curr_sl, curr_tp
    p_ent, p_sl, p_tp = (
        _num_val(prop_source.get("proposed_entry")),
        _num_val(prop_source.get("proposed_sl")),
        _num_val(prop_source.get("proposed_tp")),
    )
    valid_geom = valid_pair_fn(p_sl, p_tp, p_ent if p_ent is not None else entry_px)
    if valid_geom is not None:
        curr_sl, curr_tp = valid_geom
        if p_ent is not None:
            entry_px = p_ent
            entry_zone_data["price"] = p_ent
            ana.entry_zone = json.dumps(entry_zone_data)
            if isinstance(r, dict):
                r["entry_price"] = p_ent
        return valid_geom, entry_px, curr_sl, curr_tp
    if curr_sl is None and p_sl is not None:
        curr_sl = p_sl
    elif curr_tp is None and p_tp is not None:
        curr_tp = p_tp
    return None, entry_px, curr_sl, curr_tp


def _resolve_approved_trade_geometry(
    sym: str,
    ana: Any,
    r: Any,
    deb: Dict[str, Any],
    original_context: Dict[str, Any],
    fact_sheet: Dict[str, Any],
    verified_bull_claim: Any,
    bear_dissent: Any,
    verdict: Dict[str, Any],
    entry_zone_data: Dict[str, Any],
    final_dec: str,
) -> None:
    if str(ana.decision).lower() != final_dec:
        ana.decision = final_dec
        ana.was_debate_modified = True
    if isinstance(r, dict):
        r["decision"] = final_dec
        if verdict.get("confidence"):
            r["confidence"] = float(verdict["confidence"])
            ana.confidence = float(verdict["confidence"])

    entry_px = (
        _num_val(entry_zone_data.get("price") if isinstance(entry_zone_data, dict) else None)
        or _num_val(getattr(ana, "price_at_analysis", None))
        or _num_val(r.get("price_at_analysis") if isinstance(r, dict) else None)
        or _num_val(r.get("entry_price") if isinstance(r, dict) else None)
        or _num_val(original_context.get("price_at_analysis") if isinstance(original_context, dict) else None)
        or _num_val(original_context.get("entry_price") if isinstance(original_context, dict) else None)
        or _num_val(deb.get("curr_p"))
    )
    curr_sl = _num_val(getattr(ana, "stop_loss", None))
    curr_tp = _num_val(getattr(ana, "take_profit", None))

    def _valid_pair(
        sl_v: Optional[float], tp_v: Optional[float], ep_v: Optional[float]
    ) -> Optional[Tuple[float, float]]:
        if sl_v is None or tp_v is None:
            return None
        ok = (
            ((sl_v < ep_v < tp_v) if final_dec == "buy" else (tp_v < ep_v < sl_v))
            if ep_v is not None
            else ((sl_v < tp_v) if final_dec == "buy" else (tp_v < sl_v))
        )
        return (sl_v, tp_v) if ok else None

    valid_geom = _valid_pair(curr_sl, curr_tp, entry_px)
    if valid_geom is None:
        prop_source = verified_bull_claim if final_dec == "buy" else bear_dissent
        valid_geom, entry_px, curr_sl, curr_tp = _try_proposed_claim_geometry(
            ana, r, prop_source, entry_zone_data, entry_px, curr_sl, curr_tp, _valid_pair
        )

    if valid_geom is None:
        valid_geom, entry_px, curr_sl, curr_tp = _try_bracket_geometry_fallback(
            ana, r, original_context, fact_sheet, entry_zone_data, entry_px, curr_sl, curr_tp, final_dec, _valid_pair
        )

    if valid_geom is None:
        logger.warning(
            f"[{sym}] Rejecting trade: inverted or unresolvable trade geometry for {final_dec} (entry={entry_px}, sl={curr_sl}, tp={curr_tp}). Demoting to 'wait'."
        )
        verdict["final_decision"] = "wait"
        verdict["risk_multiplier"] = 0.0
        verdict["reason"] = f"GEOMETRIC_INVERSION: invalid wait geometry (entry={entry_px}, sl={curr_sl}, tp={curr_tp})"
        ana.decision = "wait"
        if isinstance(r, dict):
            r["decision"] = "wait"
        return

    curr_sl_f, curr_tp_f = valid_geom
    digits = _resolve_symbol_price_digits(sym)
    curr_sl, curr_tp = round(curr_sl_f, digits), round(curr_tp_f, digits)
    ana.stop_loss, ana.take_profit = float(curr_sl), float(curr_tp)
    if isinstance(r, dict):
        r["stop_loss"] = float(curr_sl)
        r["take_profit"] = float(curr_tp)
    if entry_px is not None:
        entry_px = round(float(entry_px), digits)
        if not entry_zone_data.get("price"):
            entry_zone_data["price"] = float(entry_px)
            ana.entry_zone = json.dumps(entry_zone_data)
        if isinstance(r, dict) and not r.get("entry_price"):
            r["entry_price"] = float(entry_px)


def _try_bracket_geometry_fallback(
    ana: Any,
    r: Any,
    original_context: Dict[str, Any],
    fact_sheet: Dict[str, Any],
    entry_zone_data: Dict[str, Any],
    entry_px: Optional[float],
    curr_sl: Optional[float],
    curr_tp: Optional[float],
    final_dec: str,
    valid_pair_fn: Any,
) -> Tuple[Optional[Tuple[float, float]], Optional[float], Optional[float], Optional[float]]:
    bracket_opts = (
        (r.get("bracket_options") if isinstance(r, dict) else None)
        or (original_context.get("bracket_options") if isinstance(original_context, dict) else None)
        or (fact_sheet.get("bracket_options") if isinstance(fact_sheet, dict) else None)
    )
    target_keys = ("long_option_a", "LONG_OPTION_A") if final_dec == "buy" else ("short_option_b", "SHORT_OPTION_B")
    chosen_b = None
    for source in (bracket_opts, r if isinstance(r, dict) else None):
        if isinstance(source, dict) and chosen_b is None:
            for tk in target_keys:
                if isinstance(source.get(tk), dict):
                    chosen_b = source[tk]
                    break
    if not isinstance(chosen_b, dict):
        return None, entry_px, curr_sl, curr_tp
    b_ent, b_sl, b_tp = (
        _num_val(chosen_b.get("entry")),
        _num_val(chosen_b.get("stop_loss")),
        _num_val(chosen_b.get("take_profit")),
    )
    valid_geom = valid_pair_fn(b_sl, b_tp, b_ent if b_ent is not None else entry_px)
    if valid_geom is not None:
        curr_sl, curr_tp = valid_geom
        if b_ent is not None:
            entry_px = b_ent
            entry_zone_data["price"] = b_ent
            ana.entry_zone = json.dumps(entry_zone_data)
            if isinstance(r, dict):
                r["entry_price"] = b_ent
    return valid_geom, entry_px, curr_sl, curr_tp


async def _persist_and_finalize_single_trade(
    state: TradingState,
    sym: str,
    r: Any,
    deb: Dict[str, Any],
    analysis_id: Any,
    verified_bull_claim: Any,
    bear_dissent: Any,
    bull_rebuttal: Any,
    original_context: Dict[str, Any],
    fact_sheet: Dict[str, Any],
    verdict: Dict[str, Any],
    settings: Dict[str, Any],
) -> Tuple[str, Optional[Tuple[str, Any]], Dict[str, Any]]:
    async with get_session() as session:
        store = _graph_store()
        ana: Any = await store.get_asset_analysis(analysis_id, tx=session)
        if not ana:
            return sym, (sym, r), verdict

        ana.debate_bull_thesis = json.dumps(verified_bull_claim) if verified_bull_claim else None
        ana.debate_bear_dissent = json.dumps(bear_dissent) if bear_dissent else None
        ana.debate_verdict = verdict.get("final_decision")
        ana.debate_reason = verdict.get("reason") if verdict.get("reason") else None
        ana.decision_source = "llm_debate"

        entry_zone_data = json.loads(ana.entry_zone) if ana.entry_zone else {}
        is_adj_valid, adj_error = await validate_and_apply_judge_adjustments(
            session, ana, verdict, settings, entry_zone_data
        )
        has_adjustment = any(verdict.get(k) is not None for k in ("adjusted_entry", "adjusted_sl", "adjusted_tp"))
        if has_adjustment and not is_adj_valid:
            logger.warning(f"[{sym}] Judge SL/TP adjustment DITOLAK: {adj_error}. Level asli Stage 2 dipertahankan.")
            ana.debate_reason = (
                ana.debate_reason or ""
            ) + f" [SYSTEM: Judge adjustment ditolak — {adj_error}. Level asli dipertahankan.]"
        elif has_adjustment:
            _apply_validated_adjustments(ana, r, verdict, entry_zone_data)

        adj_rm = (
            verdict.get("risk_multiplier")
            if verdict.get("risk_multiplier") is not None
            else verdict.get("recommended_multiplier")
        )
        if adj_rm is not None:
            new_rm = float(adj_rm)
            if abs(new_rm - (getattr(ana, "risk_multiplier", 1.0) or 1.0)) > 1e-4:
                ana.was_debate_modified = True
            ana.risk_multiplier = new_rm
            if isinstance(r, dict):
                r["risk_multiplier"] = new_rm

        try:
            await store.emit_trading_event(
                event_type="analysis.debate.verdict",
                payload={
                    "symbol": sym,
                    "analysis_id": analysis_id,
                    "final_decision": verdict.get("final_decision"),
                    "verdict": verdict,
                },
                correlation_id=state.get("cycle_id", f"debate_{analysis_id}"),
                actor="debate_judge",
                tx=session,
            )
        except Exception as exc:
            logger.debug("DebateJudge memory lesson lookup skipped: %s", exc)

        final_dec = await _verify_judge_decision_and_confluence(
            session, state, sym, ana, r, deb, original_context, fact_sheet, verdict, settings
        )

        try:
            await store.add_debate_transcript(
                cycle_id=str(state.get("cycle_id") or f"cycle_{analysis_id}"),
                symbol=sym,
                timeframe=str(getattr(ana, "timeframe", "H1") or "H1"),
                bull_perspective=verified_bull_claim,
                bear_perspective=bear_dissent,
                judge_adjudication=verdict,
                final_decision=str(verdict.get("final_decision", "avoid")).lower(),
                confidence=float(verdict.get("confidence") or getattr(ana, "confidence", 0.0) or 0.0),
                confluence_score=float(getattr(ana, "confluence_score", 0.0) or 0.0),
                risk_multiplier=float(verdict.get("risk_multiplier") or 0.0),
                meta={
                    "analysis_id": analysis_id,
                    "bull_rebuttal": bull_rebuttal,
                    "was_modified": getattr(ana, "was_debate_modified", False),
                },
                tx=session,
                flush=False,
            )
        except Exception as dt_err:
            logger.debug(f"[{sym}] Non-fatal error persisting DebateTranscript: {dt_err}")

        await store.commit_tx(tx=session)
        if final_dec in ("avoid", "wait"):
            logger.warning(f"Investment Judge Rejected {sym} ({final_dec}): {verdict.get('reason')}")
            combined_rationale = (
                (original_context.get("rationale") or "") + f"\n[Debate Judge Verdict: {verdict.get('reason', '')}]"
            ).strip()
            try:
                await DecisionLogger.log_paper_whatif(
                    session=session,
                    analysis_id=int(analysis_id or ana.id),
                    symbol=sym,
                    decision=original_context.get("decision", "wait"),
                    confidence=ana.confidence or 0.0,
                    confluence_score=ana.confluence_score,
                    rationale=combined_rationale,
                    reason=f"DEBATE_{final_dec.upper()}"[:50],
                )
            except Exception as dl_err:
                logger.debug(f"[{sym}] Non-fatal error logging paper what-if: {dl_err}")
            ana.decision = "wait"
            if isinstance(r, dict):
                r["decision"] = "wait"
            await store.commit_tx(tx=session)
            return sym, None, verdict

        if final_dec in ("buy", "sell"):
            _resolve_approved_trade_geometry(
                sym,
                ana,
                r,
                deb,
                original_context,
                fact_sheet,
                verified_bull_claim,
                bear_dissent,
                verdict,
                entry_zone_data,
                final_dec,
            )
            await store.commit_tx(tx=session)

        return sym, (sym, r), verdict


async def debate_judge_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Sub-agent node: Debate Judge.
    Mengevaluasi argumen bull vs bear, mengesahkan modifikasi SL/TP/Entry,
    dan menyaring trade yang ditolak ('avoid').
    """
    sync_facade_patches()
    actionable = state.get("actionable_trades", [])
    if not actionable:
        return {}

    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = (
        configurable.get("scheduler") if isinstance(configurable, dict) else getattr(configurable, "scheduler", None)
    )
    settings = scheduler.settings if scheduler else {}
    if not settings.get("agent_architecture", {}).get("enable_debate", True):
        return {}

    logger.info(f"[Debate:Judge] Adjudicating {len(actionable)} trades...")
    debate_states = dict(state.get("debate_states", {}))
    investment_verdicts = dict(state.get("investment_verdicts", {}))
    judge_client = get_client_for_task("debate_judge", settings)

    from monika.application.analysis.debate.analyst_brier_ledger import inject_brier_context
    from monika.domain.ports.runtime_ports import resolve_native_decision_client

    # Short-tx DB Brier snapshot strictly closed before any Judge LLM call runs.
    brier_snap = await load_brier_snapshot_short_tx(get_session, settings)
    configured_executor = configurable.get("tool_executor") if isinstance(configurable, dict) else None

    semaphore = asyncio.Semaphore(3)

    async def _process_single(sym: str, r: dict):
        deb = debate_states.get(sym, {})
        verified_bull_claim = deb.get("verified_bull_claim")
        bear_dissent = deb.get("bear_dissent")
        bull_rebuttal = (
            deb.get("bull_rebuttal") or deb.get("bear_rebuttal") or deb.get("rebuttal") or deb.get("pro_rebuttal")
        )
        original_context: Dict[str, Any] = deb.get("original_context") or {}
        invalid_res = _check_debate_inputs_valid(sym, original_context, verified_bull_claim, bear_dissent)
        if invalid_res is not None:
            return invalid_res

        fact_sheet = deb.get("fact_sheet") or {}
        enriched_context = inject_brier_context(original_context, brier_snap)
        sym_executor = configured_executor or PerCallToolExecutor(get_session, settings, sym)
        async with semaphore:
            try:
                verdict = await _run_judge_adjudication_with_retry(
                    judge_client,
                    sym,
                    enriched_context,
                    verified_bull_claim,
                    bear_dissent,
                    bull_rebuttal,
                    fact_sheet,
                    sym_executor,
                    settings,
                )
                lie_check = await run_lie_detector_check(
                    sym, verdict, fact_sheet, settings, resolve_native_decision_client
                )
                verdict["lie_detector"] = lie_check
                if lie_check.get("flagged"):
                    raw_prob = lie_check.get("deception_prob")
                    prob = (
                        float(raw_prob)
                        if isinstance(raw_prob, (int, float)) and not isinstance(raw_prob, bool)
                        else 0.0
                    )
                    verdict["lie_detector_flagged"] = True
                    if prob >= 0.90:
                        verdict["final_decision"] = "avoid"
                        verdict["risk_multiplier"] = 0.0
                        verdict["reason"] = f"{verdict.get('reason', '')} [LIE_DETECTOR_VETO: p={prob:.2f}]".strip()
                    else:
                        curr_rm = float(verdict.get("risk_multiplier") or verdict.get("recommended_multiplier") or 1.0)
                        verdict["risk_multiplier"] = min(curr_rm, 0.50)
                        verdict["reason"] = f"{verdict.get('reason', '')} [LIE_DETECTOR_CAUTION: p={prob:.2f}]".strip()
                _apply_desk_risk_veto_or_caution(sym, deb, fact_sheet, verdict)
                return await _persist_and_finalize_single_trade(
                    state,
                    sym,
                    r,
                    deb,
                    r.get("analysis_id"),
                    verified_bull_claim,
                    bear_dissent,
                    bull_rebuttal,
                    original_context,
                    fact_sheet,
                    verdict,
                    settings,
                )
            except Exception as e:
                logger.error(f"[{sym}] Judge adjudication failed (failing closed to avoid risk): {e}", exc_info=True)
                return (
                    sym,
                    None,
                    {"decision": "wait", "reason": f"Judge adjudication failed: {e}", "risk_multiplier": 0.0},
                )

    results = await asyncio.gather(*[_process_single(sym, r) for sym, r in actionable])
    surviving_trades = [survived for _, survived, _ in results if survived]
    for sym, _, verdict in results:
        if verdict:
            investment_verdicts[sym] = verdict

    summary = dict(state.get("summary", {}))
    rejected_by_judge = [sym for sym, survived, _ in results if not survived]
    raw_rejected = summary.get("debate_rejected")
    existing_rejected = list(raw_rejected) if isinstance(raw_rejected, list) else []
    summary["debate_rejected"] = existing_rejected + [s for s in rejected_by_judge if s not in existing_rejected]
    summary["debate_approved"] = [sym for sym, survived, _ in results if survived]

    return {
        "summary": summary,
        "actionable_trades": surviving_trades,
        "investment_verdicts": investment_verdicts,
        "debate_states": debate_states,
    }
