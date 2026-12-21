# ==============================================================================
# File: graph/nodes/risk/portfolio_synthesis.py
# Monika AI Portfolio Synthesis & Heat Reduction Sub-Node
# ==============================================================================

"""
Executes LLM-based portfolio-level cross-asset synthesis and dynamic correlation
heat reduction when multiple trades are proposed simultaneously.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, AsyncContextManager, Dict, List, Mapping, Optional, Sequence, Tuple

from monika.application.graph.nodes.risk.rejection_auditor import audit_trade_rejection
from monika.core.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.core.primitives.decision_primitives import (
    Choice,
    Noul,
    Score,
    extract_binary_prob,
    is_score_uncertain,
    normalize_decisions_questions,
)
from monika.domain.ports.runtime_ports import resolve_native_decision_client
from monika.domain.ports.graph_runtime_port import GraphRuntimePort
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.Risk.PortfolioSynthesis")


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


PORTFOLIO_SYNTHESIS_BASE_SYSTEM_PROMPT = (
    "You are an institutional Chief Risk Officer and Portfolio Synthesis Specialist.\n"
    "Your objective is to evaluate multi-asset portfolio risk, cross-asset correlation heat, "
    "and systemic concentration when multiple trade opportunities arise simultaneously.\n\n"
    "CORE PRINCIPLES:\n"
    "1. PRESERVE CAPITAL: Correlated positions in the same direction compound tail risk. Prefer diversifying or reducing exposure.\n"
    "2. SIZE ADJUSTMENTS OVER HARD EXCLUSION: Prefer reducing position sizes via proportional multipliers (0.1 to 1.0) "
    "when multiple trades have solid edge but moderate correlation.\n"
    "3. MACRO & DIRECTIVE CONGRUENCE: Honor operator directives and macro sentiment filters strictly.\n"
    "4. DETERMINISTIC JSON: Always output valid structured JSON conforming to the requested schema without commentary."
)

PORTFOLIO_SYNTHESIS_SYSTEM_PROMPT = CacheBreakpointManager.pad_system_prompt_to_threshold(
    PORTFOLIO_SYNTHESIS_BASE_SYSTEM_PROMPT,
    task_role="portfolio_synthesis",
    force=True,
)


_CROWDING_SCALE_TIERS: tuple[float, float, float, float] = (1.0, 0.80, 0.65, 0.50)


async def pretriage_portfolio_crowding_with_decision_model(
    proposed_trades: Sequence[Mapping[str, Any]],
    *,
    corr_context: Sequence[str],
    market_regime: str = "normal",
    settings: Optional[Mapping[str, Any]] = None,
    client: Any = None,
) -> Optional[Dict[str, Any]]:
    """1-Pass Decision pre-triage for hidden single-factor thematic crowding before CRO LLM."""
    analysis_cfg = settings.get("analysis") if isinstance(settings, Mapping) else None
    enabled = (
        bool(analysis_cfg.get("portfolio_crowding_pretriage_enabled", True))
        if isinstance(analysis_cfg, Mapping)
        else True
    )
    if not enabled or len(proposed_trades) < 2:
        return None

    dec_client = resolve_native_decision_client(
        settings=settings,
        primary_client=client,
        gateway_role="portfolio_synthesis",
        task_role="portfolio_synthesis",
        fallback_decision_role="decision_trigger_validator",
    )
    if dec_client is None:
        return None

    questions = normalize_decisions_questions(
        {
            "has_hidden_thematic_crowding": Noul(
                instructions=(
                    "Do these proposed positions share hidden single-factor thematic exposure (e.g. stacked long USD, "
                    "short real yields, energy shock, or high-beta risk-on) amplifying portfolio tail correlation?"
                )
            ),
            "dominant_crowded_factor": Choice(
                instructions="Identify the dominant shared macro factor if thematic crowding exists:",
                criteria={
                    "usd_beta": "Concentrated USD directional exposure across pairs/metals",
                    "gold_real_yields": "Stacked safe-haven / real-yield / stagflation duration exposure",
                    "energy_supply": "Concentrated crude / energy supply shock beta",
                    "risk_equity_beta": "Stacked high-beta risk-on indices/crypto exposure",
                    "independent_diverse": "Genuinely orthogonal or hedging exposures",
                },
            ),
            "crowding_scale_tier": Score(
                instructions="Recommended conservative size cap tier for hidden crowding (0=1.0x uncrowded, 3=0.50x severe):",
                criteria=[
                    "0: Diverse / orthogonal portfolio (1.0x)",
                    "1: Mild factor overlap (0.80x)",
                    "2: Material single-factor concentration (0.65x)",
                    "3: Severe single-factor thematic crowding (0.50x)",
                ],
            ),
        },
        allow_indeterminate=True,
    )
    try:
        res = await dec_client.classify_json(
            prompt="",
            state={
                "market_regime": market_regime,
                "proposed_trades": list(proposed_trades),
                "pairwise_correlations": list(corr_context),
            },
            decision_questions=questions,
            task_role="portfolio_synthesis",
        )
        if not isinstance(res, dict) or not res:
            return None
        p_crowd = extract_binary_prob(res, "has_hidden_thematic_crowding") or 0.0
        raw_tier = res.get("crowding_scale_tier", 0)
        tier_idx = max(0, min(3, int(round(float(raw_tier))))) if isinstance(raw_tier, (int, float)) else 0
        cap_mult = _CROWDING_SCALE_TIERS[tier_idx]
        crowd_uncertain = is_score_uncertain(
            res, "crowding_scale_tier", min_spread_confidence=0.55, missing_is_uncertain=False
        )
        rec_cap = min(cap_mult, 0.75) if crowd_uncertain else (cap_mult if p_crowd >= 0.58 else 1.0)
        return {
            "has_hidden_thematic_crowding": p_crowd >= 0.58,
            "crowding_probability": round(p_crowd, 4),
            "dominant_crowded_factor": str(res.get("dominant_crowded_factor") or "independent_diverse"),
            "recommended_scale_cap": rec_cap,
        }
    except Exception as exc:
        logger.debug("Portfolio crowding pretriage bypassed: %s", exc)
        return None


def _build_hidden_crowding_note(crowding_triage: Optional[Mapping[str, Any]]) -> str:
    if not isinstance(crowding_triage, Mapping):
        return ""
    return (
        f"\nHidden Thematic Crowding Pre-Triage: crowded={crowding_triage.get('has_hidden_thematic_crowding')}, "
        f"factor={crowding_triage.get('dominant_crowded_factor')}, "
        f"cap={crowding_triage.get('recommended_scale_cap')}x\n"
    )


async def ai_portfolio_synthesis(
    actionable: List[Tuple[str, Dict[str, Any]]],
    session: Any,
    settings: Dict[str, Any],
    market_regime: str = "normal",
    as_of: Optional[datetime] = None,
    user_market_intel: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Executes AI portfolio-level synthesis when multiple trades are proposed simultaneously.
    """
    from monika.domain.market.dynamic_correlation import get_rolling_correlation

    trade_summaries = []
    proposed_trades = []
    for sym, r in actionable:
        trade_summaries.append(f"- {sym} {r.get('decision', '?').upper()}: confidence={r.get('confidence', 0):.0%}")
        proposed_trades.append(
            {
                "symbol": sym,
                "decision": r.get("decision", "unknown"),
                "confidence": float(r.get("confidence", 0.0) or 0.0),
            }
        )

    corr_context = []
    n_trades = len(proposed_trades)
    corr_matrix_raw = [[1.0 if r == c else 0.0 for c in range(n_trades)] for r in range(n_trades)]
    for i in range(n_trades):
        for j in range(i + 1, n_trades):
            sym1, sym2 = proposed_trades[i]["symbol"], proposed_trades[j]["symbol"]
            try:
                corr, source = await get_rolling_correlation(session, sym1, sym2)
                corr_f = float(corr)
                corr_matrix_raw[i][j] = corr_f
                corr_matrix_raw[j][i] = corr_f
                d1, d2 = proposed_trades[i]["decision"], proposed_trades[j]["decision"]
                aligned = (d1 == d2 and corr_f > 0) or (d1 != d2 and corr_f < 0)
                if abs(corr_f) >= 0.3:
                    corr_context.append(
                        f"{sym1}({d1}) & {sym2}({d2}): Correlation={corr_f:.2f}[{source}] -> "
                        f"{'MULTIPLYING RISK' if aligned else 'HEDGING'}"
                    )
            except Exception as exc:
                logger.debug("Portfolio synthesis pairwise correlation check skipped for %s/%s: %s", sym1, sym2, exc)

    advisory_weights: Dict[str, float] = {}
    advisory_hrp_weights: Dict[str, float] = {}
    if n_trades >= 2:
        try:
            import numpy as np
            from monika.domain.risk.portfolio_optimizer import PortfolioOptimizer

            opt_syms = [t["symbol"] for t in proposed_trades]
            dirs = [1.0 if str(t["decision"]).lower() == "buy" else -1.0 for t in proposed_trades]
            pos_cov = PortfolioOptimizer.compute_position_return_covariance(
                np.asarray(corr_matrix_raw, dtype=float), dirs
            )
            optimizer = PortfolioOptimizer(opt_syms, pos_cov)
            opt_res = optimizer.solve_risk_parity_erc()
            if opt_res.converged and isinstance(opt_res.weights, dict):
                advisory_weights = {str(k): round(float(v), 4) for k, v in opt_res.weights.items()}
            hrp_res = optimizer.solve_hrp()
            if hrp_res.converged and isinstance(hrp_res.weights, dict):
                advisory_hrp_weights = {str(k): round(float(v), 4) for k, v in hrp_res.weights.items()}
        except Exception as opt_err:
            logger.debug("PortfolioOptimizer ERC/HRP advisory skipped: %s", opt_err)

    intel_context = []
    if user_market_intel:
        for item in user_market_intel:
            raw_syms = item.get("affected_symbols")
            syms = ", ".join(raw_syms) if isinstance(raw_syms, list) else str(raw_syms or "ALL")
            intel_context.append(
                f"- ID #{item.get('id')} [{item.get('intel_type', '').upper()}]: {item.get('title')}\n"
                f"  Directive: {item.get('directive', 'neutral')} | Scope: {syms} | Target Cycle: {item.get('target_cycle', 'continuous')}\n"
                f"  Summary: {item.get('summary')}"
            )

    store = _graph_store()
    brief: Any = await store.get_latest_fundamental_brief(as_of=as_of, tx=session)
    vix_close = await store.get_latest_vix_close(as_of=as_of, tx=session)

    crowding_triage = await pretriage_portfolio_crowding_with_decision_model(
        proposed_trades,
        corr_context=corr_context,
        market_regime=market_regime,
        settings=settings,
    )
    crowding_note = _build_hidden_crowding_note(crowding_triage)

    prompt = f"""Portfolio Review: {len(actionable)} trades proposed simultaneously.

Proposed Trades:
{chr(10).join(trade_summaries)}

Macro Context:
- Market Regime (from early cycle check): {market_regime}
- Risk sentiment: {brief.risk_sentiment if brief else "unknown"}
- Brief confidence: {brief.confidence if brief else "unknown"}
- VIX: {vix_close if vix_close is not None else "unknown"}

Operator Market Intelligence & Directives:
{chr(10).join(intel_context) if intel_context else "- (No active operator directives)"}

Pairwise Correlation Assessment:
{chr(10).join(corr_context) if corr_context else "- (No relevant pairs found or only 1 trade)"}
{crowding_note}
Question: Should we execute ALL these trades simultaneously, or REDUCE the portfolio?

Consider:
1. Correlation between assets
2. Overall portfolio risk
3. Macro conditions and Operator directives (e.g. avoid_trade, favor_buy/sell)
4. Prefer reducing position size via "size_adjustments" (multiplier 0.1-1.0, e.g. 0.5) over completely dropping a trade when setups are valid but moderately correlated.

Respond in JSON:
{{
  "recommendation": "execute_all" or "reduce",
  "keep": ["SYMBOL1", "SYMBOL2"],
  "size_adjustments": {{"SYMBOL1": 0.5}},
  "reasoning": "brief explanation"
}}
"""
    PORTFOLIO_SYNTHESIS_SCHEMA = {
        "type": "object",
        "properties": {
            "recommendation": {"type": "string", "enum": ["execute_all", "reduce"]},
            "keep": {"type": "array", "items": {"type": "string"}},
            "size_adjustments": {
                "type": "object",
                "description": "Optional per-symbol risk multiplier (0.1-1.0) as an alternative "
                "to fully dropping a trade — prefer this over hard exclusion when "
                "the correlation risk is moderate rather than severe.",
                "additionalProperties": {"type": "number"},
            },
            "reasoning": {"type": "string"},
        },
        "required": ["recommendation", "keep", "reasoning"],
    }

    from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

    client = get_client_for_task("portfolio_synthesis", settings)
    padded_sys = PromptCompiler.compile_role_system_prompt(
        PORTFOLIO_SYNTHESIS_BASE_SYSTEM_PROMPT,
        task_role="portfolio_synthesis",
        client=client,
        settings=settings,
        domain_profile="trading",
        force_anchor_for_capable=True,
    )
    result = await client.classify_json(
        prompt=prompt,
        system_prompt=padded_sys,
        schema=PORTFOLIO_SYNTHESIS_SCHEMA,
        temperature=0.0,
        task_role="portfolio_synthesis",
    )
    if result:
        if isinstance(result, Mapping):
            result = dict(result)
        if advisory_weights and isinstance(result, dict):
            result.setdefault("advisory_erc_weights", advisory_weights)
        if advisory_hrp_weights and isinstance(result, dict):
            result.setdefault("advisory_hrp_weights", advisory_hrp_weights)
        if isinstance(crowding_triage, Mapping) and isinstance(result, dict):
            result.setdefault("hidden_crowding_triage", dict(crowding_triage))
            cap_mult = float(crowding_triage.get("recommended_scale_cap", 1.0))
            if crowding_triage.get("has_hidden_thematic_crowding") and cap_mult < 1.0:
                existing_adj = result.get("size_adjustments")
                adj_map = dict(existing_adj) if isinstance(existing_adj, Mapping) else {}
                for pt in proposed_trades:
                    psym = str(pt["symbol"])
                    cur_v = adj_map.get(psym, 1.0)
                    cur_f = float(cur_v) if isinstance(cur_v, (int, float)) else 1.0
                    adj_map[psym] = min(cur_f, cap_mult)
                result["size_adjustments"] = adj_map
                result["recommendation"] = "reduce"
        return result

    # Fail-closed institutional fallback: under LLM synthesis outage, damp portfolio risk.
    # Keep only the single highest-confidence candidate and scale size to 0.5x
    top_candidate = (
        max(proposed_trades, key=lambda t: float(t.get("confidence", 0.0) or 0.0))
        if proposed_trades
        else {"symbol": ""}
    )
    return {
        "recommendation": "reduce",
        "keep": [top_candidate["symbol"]] if top_candidate.get("symbol") else [],
        "size_adjustments": {t["symbol"]: 0.5 for t in proposed_trades},
        "reasoning": "fail_closed_fallback: portfolio synthesis call failed, constrained to top candidate at 0.5x size",
    }


async def apply_portfolio_synthesis_reduction(
    actionable: List[Tuple[str, Dict[str, Any]]],
    scheduler: Any,
    state: Mapping[str, Any],
) -> Tuple[List[Tuple[str, Dict[str, Any]]], List[Dict[str, Any]]]:
    """
    Invokes AI portfolio synthesis when >= 3 trades are proposed, applies size adjustments,
    and records paper what-ifs for trimmed positions.
    """
    if len(actionable) < 3:
        return actionable, []

    newly_rejected: List[Dict[str, Any]] = []
    store = _graph_store()

    try:
        async with get_session() as session:
            portfolio_summary = await ai_portfolio_synthesis(
                actionable,
                session,
                scheduler.settings,
                market_regime=state.get("market_regime", "normal"),
                user_market_intel=state.get("user_market_intel"),
            )

        if portfolio_summary.get("recommendation") == "reduce":
            size_adj = portfolio_summary.get("size_adjustments", {})
            keep_symbols = portfolio_summary.get("keep", [sym for sym, _ in actionable])

            if size_adj:
                async with get_session() as adj_session:
                    for sym, r in actionable:
                        if sym in size_adj and sym in keep_symbols:
                            try:
                                mult = max(0.1, min(1.0, float(size_adj[sym])))
                            except TypeError, ValueError:
                                continue
                            analysis_id = r.get("analysis_id")
                            new_mult = round(float(r.get("risk_multiplier", 1.0) or 1.0) * mult, 3)
                            r["risk_multiplier"] = new_mult
                            if analysis_id:
                                ana: Any = await store.get_asset_analysis(int(analysis_id), tx=adj_session)
                                if ana:
                                    ana.risk_multiplier = new_mult
                                    logger.info(f"[PortfolioSynthesis] {sym} risk_multiplier -> {new_mult} (persisted)")
                                else:
                                    logger.info(
                                        f"[PortfolioSynthesis] {sym} risk_multiplier -> {new_mult} (in-memory, id {analysis_id} not in db)"
                                    )
                            else:
                                logger.info(f"[PortfolioSynthesis] {sym} risk_multiplier -> {new_mult} (in-memory)")
                    await store.commit_tx(tx=adj_session)

            removed_trades = [(sym, r) for sym, r in actionable if sym not in keep_symbols]
            if removed_trades:
                async with get_session() as reject_session:
                    for sym, r in removed_trades:
                        reasons = ["portfolio_synthesis: heat reduced"]
                        newly_rejected.append({"symbol": sym, "trade": r, "reasons": reasons})
                        await audit_trade_rejection(
                            reject_session,
                            symbol=sym,
                            trade_data=r,
                            reasons=reasons,
                            stage="portfolio_synthesis",
                        )

            actionable = [(sym, r) for sym, r in actionable if sym in keep_symbols]
            logger.info(f"[PortfolioSynthesis] Reduced trades to: {[s for s, _ in actionable]}")
    except Exception as e:
        logger.warning(
            f"[PortfolioSynthesis] Synthesis failed: {e}. Enforcing conservative 0.5x risk mitigation.",
            exc_info=True,
        )
        damped_actionable = []
        for sym, r in actionable:
            d_r = dict(r) if isinstance(r, dict) else {}
            old_rm = float(d_r.get("risk_multiplier", 1.0) or 1.0)
            d_r["risk_multiplier"] = round(old_rm * 0.50, 2)
            damped_actionable.append((sym, d_r))
        actionable = damped_actionable

    return actionable, newly_rejected
