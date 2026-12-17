# ==============================================================================
# File: graph/nodes/debate/debate_judge_node.py
# ==============================================================================

import asyncio
import inspect
import json
import logging
from typing import Any, AsyncContextManager, Dict, List, Optional, Tuple

from langchain_core.runnables.config import RunnableConfig

from monika.application.analysis.debate.adjustment_validator import validate_and_apply_judge_adjustments
from monika.application.analysis.debate.investment_judge import evaluate_debate, has_degraded_or_parse_error
from monika.application.analysis.memory.decision_log import DecisionLogger
from monika.application.graph.nodes.debate.helpers import (
    resolve_debate_timeout,
    sync_facade_patches,
)
from monika.application.graph.state import TradingState
from monika.domain.ports.graph_runtime_port import GraphRuntimePort
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.Debate.DebateJudgeNode")


def _graph_store() -> GraphStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def _graph_runtime() -> GraphRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


def get_client_for_task(task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
    return _graph_runtime().get_client_for_task(task_role, settings)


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
    debate_cfg = settings.get("agent_architecture", {})

    if not debate_cfg.get("enable_debate", True):
        return {}

    logger.info(f"[Debate:Judge] Adjudicating {len(actionable)} trades...")
    debate_states = dict(state.get("debate_states", {}))
    investment_verdicts = dict(state.get("investment_verdicts", {}))
    judge_client = get_client_for_task("debate_judge", settings)

    from monika.application.analysis.debate.analyst_brier_ledger import (
        compute_analyst_brier_snapshot,
        inject_brier_context,
    )

    opt_session = configurable.get("session") if isinstance(configurable, dict) else None
    brier_snap = await compute_analyst_brier_snapshot(opt_session, settings=settings)

    judge_tool_executor = configurable.get("tool_executor") if isinstance(configurable, dict) else None
    if judge_tool_executor is None and opt_session is not None:
        from monika.application.analysis.tools.tool_executor import ToolExecutor

        judge_tool_executor = ToolExecutor(opt_session, settings)

    surviving_trades: List[Tuple[str, dict]] = []
    semaphore = asyncio.Semaphore(3)

    async def _process_single(sym: str, r: dict):
        deb = debate_states.get(sym, {})
        verified_bull_claim = deb.get("verified_bull_claim")
        bear_dissent = deb.get("bear_dissent")
        bull_rebuttal = (
            deb.get("bull_rebuttal") or deb.get("bear_rebuttal") or deb.get("rebuttal") or deb.get("pro_rebuttal")
        )
        original_context = deb.get("original_context")
        analysis_id = r.get("analysis_id")

        if not original_context or not verified_bull_claim or not bear_dissent:
            missing_reason = (
                "missing_bull_advocacy"
                if not verified_bull_claim
                else ("missing_bear_dissent" if not bear_dissent else "missing_original_context")
            )
            logger.warning(f"[{sym}] {missing_reason} — failing closed.")
            return (
                sym,
                None,
                {
                    "final_decision": "avoid",
                    "decision": "wait",
                    "reason": missing_reason,
                    "risk_multiplier": 0.0,
                    "fail_closed_triggered": True,
                },
            )

        bull_degraded = has_degraded_or_parse_error(verified_bull_claim)
        bear_degraded = has_degraded_or_parse_error(bear_dissent)
        if bull_degraded or bear_degraded:
            degraded_reason = "degraded_bull_advocacy" if bull_degraded else "degraded_bear_dissent"
            logger.warning(f"[{sym}] {degraded_reason} — failing closed.")
            return (
                sym,
                None,
                {
                    "final_decision": "avoid",
                    "decision": "wait",
                    "reason": degraded_reason,
                    "risk_multiplier": 0.0,
                    "fail_closed_triggered": True,
                },
            )

        fact_sheet = deb.get("fact_sheet") or {}
        enriched_context = inject_brier_context(original_context, brier_snap)

        turn_timeout = resolve_debate_timeout(settings, judge_client)
        eval_params = inspect.signature(evaluate_debate).parameters
        accepts_exec = "tool_executor" in eval_params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in eval_params.values()
        )
        eval_kwargs: Dict[str, Any] = {"bull_rebuttal": bull_rebuttal, "fact_sheet": fact_sheet}
        if accepts_exec:
            eval_kwargs["tool_executor"] = judge_tool_executor

        async with semaphore:
            try:
                try:
                    async with asyncio.timeout(turn_timeout):
                        verdict = await evaluate_debate(
                            judge_client,
                            sym,
                            enriched_context,
                            verified_bull_claim,
                            bear_dissent,
                            **eval_kwargs,
                        )
                except Exception as judge_err:
                    logger.warning(
                        f"[{sym}] Judge adjudication attempt 1 failed ({judge_err}). Retrying with existing task_role client..."
                    )
                    async with asyncio.timeout(turn_timeout):
                        verdict = await evaluate_debate(
                            judge_client,
                            sym,
                            enriched_context,
                            verified_bull_claim,
                            bear_dissent,
                            **eval_kwargs,
                        )

                # Enforce Specialized Swarm Desk Risk Veto if triggered
                desk_verdict = deb.get("desk_specialist_verdict") or fact_sheet.get("desk_specialist_verdict", {})
                if desk_verdict.get("risk_veto"):
                    veto_reasons = "; ".join(
                        desk_verdict.get("veto_reasons") or ["Specialized desk risk veto enforced"]
                    )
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
                    verdict["reason"] = (
                        verdict.get("reason") or ""
                    ) + f" [DESK CAUTION (Risk halved): {caution_reasons}]"

                async with get_session() as session:
                    store = _graph_store()
                    ana: Any = await store.get_asset_analysis(analysis_id, tx=session)
                    if ana:
                        ana.debate_bull_thesis = json.dumps(verified_bull_claim) if verified_bull_claim else None
                        ana.debate_bear_dissent = json.dumps(bear_dissent) if bear_dissent else None
                        ana.debate_verdict = verdict.get("final_decision")
                        ana.debate_reason = verdict.get("reason") if verdict.get("reason") else None
                        ana.decision_source = "llm_debate"

                        entry_zone_data = json.loads(ana.entry_zone) if ana.entry_zone else {}
                        is_adj_valid, adj_error = await validate_and_apply_judge_adjustments(
                            session, ana, verdict, settings, entry_zone_data
                        )
                        has_adjustment = any(
                            verdict.get(k) is not None for k in ("adjusted_entry", "adjusted_sl", "adjusted_tp")
                        )
                        if has_adjustment and not is_adj_valid:
                            logger.warning(
                                f"[{sym}] Judge SL/TP adjustment DITOLAK: {adj_error}. Level asli Stage 2 dipertahankan."
                            )
                            ana.debate_reason = (
                                ana.debate_reason or ""
                            ) + f" [SYSTEM: Judge adjustment ditolak — {adj_error}. Level asli dipertahankan.]"
                        elif has_adjustment:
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

                        final_dec = str(verdict.get("final_decision", "")).strip().lower()
                        orig_decision = (
                            str(original_context.get("decision", getattr(ana, "decision", "wait"))).strip().lower()
                        )

                        trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
                        raw_min_conf = (
                            trading_cfg.get("auto_execute_min_confluence") if isinstance(trading_cfg, dict) else None
                        )
                        min_conf = (
                            int(raw_min_conf)
                            if isinstance(raw_min_conf, (int, float))
                            and not isinstance(raw_min_conf, bool)
                            and int(raw_min_conf) >= 5
                            else 5
                        )

                        # Bug #64 & #68: When Judge overrides WAIT -> BUY/SELL or flips direction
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
                                if isinstance(pre_map, dict) and sym in pre_map:
                                    pre_c = pre_map[sym]
                                    if isinstance(pre_c, dict):
                                        computed_score = int(pre_c.get(f"{final_dec}_score", computed_score))

                            raw_spec_consensus = (
                                fact_sheet.get("specialist_consensus") if isinstance(fact_sheet, dict) else None
                            )
                            spec_consensus = raw_spec_consensus if isinstance(raw_spec_consensus, dict) else {}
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

                                # Calibrate confidence from risk multiplier so it does not inherit WAIT confidence
                                rm = float(verdict.get("risk_multiplier") or 1.0)
                                calibrated_conf = min(ana.confidence or 0.80, max(0.50, round(rm * 0.85, 2)))
                                ana.confidence = calibrated_conf
                                if isinstance(r, dict):
                                    r["confidence"] = calibrated_conf

                        curr_conf_score = getattr(ana, "confluence_score", None)
                        if final_dec in ("buy", "sell") and (
                            not isinstance(curr_conf_score, (int, float)) or curr_conf_score < min_conf
                        ):
                            precomp_sources = [
                                state.get("precomputed_confluence"),
                                deb.get("precomputed_confluence"),
                                r.get("precomputed_confluence") if isinstance(r, dict) else None,
                                original_context.get("precomputed_confluence")
                                if isinstance(original_context, dict)
                                else None,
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
                                sym_entry = src.get(sym)
                                target_dict = sym_entry if isinstance(sym_entry, dict) else src
                                for sk in score_keys:
                                    val = target_dict.get(sk)
                                    if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= min_conf:
                                        hydrated_conf = int(val)
                                        break
                                if hydrated_conf is not None:
                                    break
                            if (hydrated_conf is None or hydrated_conf < min_conf) and hasattr(session, "execute"):
                                try:
                                    from monika.application.analysis.calculators.confluence_calculator import (
                                        calculate_confluence,
                                    )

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
                                    logger.debug(
                                        f"[{sym}] calculate_confluence inline fallback failed in debate_judge_node: {calc_err}"
                                    )

                            if hydrated_conf is None or hydrated_conf < min_conf:
                                logger.warning(
                                    f"[{sym}] Rejecting trade: confluence score ({hydrated_conf}) < {min_conf} without synthetic elevation. Demoting to 'wait'."
                                )
                                final_dec = "wait"
                                verdict["final_decision"] = "wait"
                                verdict["risk_multiplier"] = 0.0
                                verdict["reason"] = f"Insufficient confluence score ({hydrated_conf or 0} < {min_conf})"
                                ana.decision = "wait"
                                ana.confluence_score = hydrated_conf or 0
                                if isinstance(r, dict):
                                    r["confluence_score"] = hydrated_conf or 0
                                    r["decision"] = "wait"
                                verdict["confluence_score"] = hydrated_conf or 0
                            else:
                                ana.confluence_score = hydrated_conf
                                if isinstance(r, dict):
                                    r["confluence_score"] = hydrated_conf
                                verdict["confluence_score"] = hydrated_conf

                        try:
                            c_id = str(state.get("cycle_id") or f"cycle_{analysis_id}")
                            await store.add_debate_transcript(
                                cycle_id=c_id,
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
                            judge_reason_full = str(verdict.get("reason", ""))
                            combined_rationale = (
                                (original_context.get("rationale") or "")
                                + f"\n[Debate Judge Verdict: {judge_reason_full}]"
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
                            if str(ana.decision).lower() != final_dec:
                                ana.decision = final_dec
                                ana.was_debate_modified = True
                            if isinstance(r, dict):
                                r["decision"] = final_dec
                                if verdict.get("confidence"):
                                    r["confidence"] = float(verdict["confidence"])
                                    ana.confidence = float(verdict["confidence"])

                            def _num(v: Any) -> Optional[float]:
                                if isinstance(v, (int, float)) and not isinstance(v, bool):
                                    return float(v)
                                if isinstance(v, str):
                                    try:
                                        return float(v)
                                    except ValueError, TypeError:
                                        return None
                                return None

                            entry_px = (
                                _num(entry_zone_data.get("price") if isinstance(entry_zone_data, dict) else None)
                                or _num(getattr(ana, "price_at_analysis", None))
                                or _num(r.get("price_at_analysis") if isinstance(r, dict) else None)
                                or _num(r.get("entry_price") if isinstance(r, dict) else None)
                                or _num(
                                    original_context.get("price_at_analysis")
                                    if isinstance(original_context, dict)
                                    else None
                                )
                                or _num(
                                    original_context.get("entry_price") if isinstance(original_context, dict) else None
                                )
                                or _num(deb.get("curr_p"))
                            )
                            curr_sl = _num(getattr(ana, "stop_loss", None))
                            curr_tp = _num(getattr(ana, "take_profit", None))

                            def _valid_pair(
                                sl_v: Optional[float], tp_v: Optional[float], ep_v: Optional[float]
                            ) -> Optional[Tuple[float, float]]:
                                if sl_v is None or tp_v is None:
                                    return None
                                if ep_v is not None:
                                    ok = (sl_v < ep_v < tp_v) if final_dec == "buy" else (tp_v < ep_v < sl_v)
                                else:
                                    ok = (sl_v < tp_v) if final_dec == "buy" else (tp_v < sl_v)
                                return (sl_v, tp_v) if ok else None

                            valid_geom = _valid_pair(curr_sl, curr_tp, entry_px)

                            if valid_geom is None:
                                prop_source = verified_bull_claim if final_dec == "buy" else bear_dissent
                                if isinstance(prop_source, dict):
                                    p_ent = _num(prop_source.get("proposed_entry"))
                                    p_sl = _num(prop_source.get("proposed_sl"))
                                    p_tp = _num(prop_source.get("proposed_tp"))
                                    cand_ep = p_ent if p_ent is not None else entry_px
                                    valid_geom = _valid_pair(p_sl, p_tp, cand_ep)
                                    if valid_geom is not None:
                                        curr_sl, curr_tp = valid_geom
                                        if p_ent is not None:
                                            entry_px = p_ent
                                            entry_zone_data["price"] = p_ent
                                            ana.entry_zone = json.dumps(entry_zone_data)
                                            if isinstance(r, dict):
                                                r["entry_price"] = p_ent
                                    elif curr_sl is None and p_sl is not None:
                                        curr_sl = p_sl
                                    elif curr_tp is None and p_tp is not None:
                                        curr_tp = p_tp

                            if valid_geom is None:
                                bracket_opts = (
                                    (r.get("bracket_options") if isinstance(r, dict) else None)
                                    or (
                                        original_context.get("bracket_options")
                                        if isinstance(original_context, dict)
                                        else None
                                    )
                                    or (fact_sheet.get("bracket_options") if isinstance(fact_sheet, dict) else None)
                                )
                                target_keys = (
                                    ("long_option_a", "LONG_OPTION_A")
                                    if final_dec == "buy"
                                    else ("short_option_b", "SHORT_OPTION_B")
                                )
                                chosen_b = None
                                if isinstance(bracket_opts, dict):
                                    for tk in target_keys:
                                        if isinstance(bracket_opts.get(tk), dict):
                                            chosen_b = bracket_opts[tk]
                                            break
                                if chosen_b is None and isinstance(r, dict):
                                    for tk in target_keys:
                                        if isinstance(r.get(tk), dict):
                                            chosen_b = r[tk]
                                            break
                                if isinstance(chosen_b, dict):
                                    b_ent = _num(chosen_b.get("entry"))
                                    b_sl = _num(chosen_b.get("stop_loss"))
                                    b_tp = _num(chosen_b.get("take_profit"))
                                    cand_ep = b_ent if b_ent is not None else entry_px
                                    valid_geom = _valid_pair(b_sl, b_tp, cand_ep)
                                    if valid_geom is not None:
                                        curr_sl, curr_tp = valid_geom
                                        if b_ent is not None:
                                            entry_px = b_ent
                                            entry_zone_data["price"] = b_ent
                                            ana.entry_zone = json.dumps(entry_zone_data)
                                            if isinstance(r, dict):
                                                r["entry_price"] = b_ent

                            if valid_geom is None:
                                logger.warning(
                                    f"[{sym}] Rejecting trade: inverted or unresolvable trade geometry for {final_dec} (entry={entry_px}, sl={curr_sl}, tp={curr_tp}). Demoting to 'wait'."
                                )
                                final_dec = "wait"
                                verdict["final_decision"] = "wait"
                                verdict["risk_multiplier"] = 0.0
                                verdict["reason"] = (
                                    f"GEOMETRIC_INVERSION: invalid {final_dec} geometry (entry={entry_px}, sl={curr_sl}, tp={curr_tp})"
                                )
                                ana.decision = "wait"
                                if isinstance(r, dict):
                                    r["decision"] = "wait"
                            else:
                                curr_sl_f, curr_tp_f = valid_geom
                                digits = 5
                                try:
                                    import math

                                    from monika.domain.market.instrument_identity import resolve_instrument_identity

                                    ident = resolve_instrument_identity(sym)
                                    if ident.point_size > 0:
                                        digits = max(0, int(round(-math.log10(ident.point_size))))
                                except Exception:
                                    sym_u = sym.upper()
                                    if "JPY" in sym_u:
                                        digits = 3
                                    elif any(
                                        k in sym_u
                                        for k in ("BTC", "ETH", "XAU", "GOLD", "OIL", "US30", "US500", "USTEC")
                                    ):
                                        digits = 2

                                curr_sl = round(curr_sl_f, digits)
                                ana.stop_loss = float(curr_sl)
                                if isinstance(r, dict):
                                    r["stop_loss"] = float(curr_sl)
                                curr_tp = round(curr_tp_f, digits)
                                ana.take_profit = float(curr_tp)
                                if isinstance(r, dict):
                                    r["take_profit"] = float(curr_tp)
                                if entry_px is not None:
                                    entry_px = round(float(entry_px), digits)
                                    if not entry_zone_data.get("price"):
                                        entry_zone_data["price"] = float(entry_px)
                                        ana.entry_zone = json.dumps(entry_zone_data)
                                    if isinstance(r, dict) and not r.get("entry_price"):
                                        r["entry_price"] = float(entry_px)

                            await store.commit_tx(tx=session)

                    return sym, (sym, r), verdict
            except Exception as e:
                logger.error(f"[{sym}] Judge adjudication failed (failing closed to avoid risk): {e}", exc_info=True)
                return (
                    sym,
                    None,
                    {"decision": "wait", "reason": f"Judge adjudication failed: {e}", "risk_multiplier": 0.0},
                )

    tasks = [_process_single(sym, r) for sym, r in actionable]
    results = await asyncio.gather(*tasks)

    for sym, survived, verdict in results:
        if verdict:
            investment_verdicts[sym] = verdict
        if survived:
            surviving_trades.append(survived)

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
