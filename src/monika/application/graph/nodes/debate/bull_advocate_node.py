# ==============================================================================
# File: graph/nodes/debate/bull_advocate_node.py
# ==============================================================================

import asyncio
import json
import logging
from typing import Any, AsyncContextManager, Dict, Optional

from langchain_core.runnables.config import RunnableConfig

from monika.application.analysis.debate.bull_analyst import generate_bull_advocacy
from monika.application.analysis.debate.fact_sheet import build_fact_sheet
from monika.application.graph.nodes.debate.helpers import (
    _is_grounded,
    inject_coherence_and_intel,
    resolve_debate_timeout,
    sync_facade_patches,
)
from monika.application.graph.state import TradingState
from monika.domain.ports.graph_runtime_port import GraphRuntimePort
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.Debate.BullAdvocateNode")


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


async def bull_advocate_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Sub-agent node: Bull Advocate.
    Memeriksa tesis awal, membangun fact sheet, menginjeksi coherence/intel,
    dan menghasilkan verified_bull_claim untuk setiap actionable trade.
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
        logger.info("Debate is disabled in settings. Bypassing bull advocate node.")
        return {}

    logger.info(f"[Debate:BullAdvocate] Generating bull advocacy for {len(actionable)} trades...")
    debate_states = dict(state.get("debate_states", {}))
    user_market_intel = state.get("user_market_intel") or []

    bull_client = get_client_for_task("debate_bull", settings)
    if not bull_client:
        bull_client = get_client_for_task("debate_bear", settings)

    semaphore = asyncio.Semaphore(3)

    async def _process_single(sym: str, r: dict):
        analysis_id = r.get("analysis_id")
        if analysis_id is None:
            logger.warning(f"[Debate:BullAdvocate] Missing analysis_id for {sym}, skipping debate advocacy.")
            return sym, None
        async with semaphore:
            try:
                async with get_session() as session:
                    ana: Any = await _graph_store().get_asset_analysis(analysis_id, tx=session)
                    if not ana:
                        return sym, None

                    bull_thesis = ana.rationale or ""
                    decision = ana.decision.upper()

                    bull_thesis, rel_intel = await inject_coherence_and_intel(
                        session, sym, bull_thesis, user_market_intel
                    )

                    fact_sheet = await build_fact_sheet(session, analysis_id)

                    # Dynamic Swarm Desk Swarm Execution (only if not pre-populated by upstream desk node)
                    desk_verdict: Dict[str, Any] = dict(
                        fact_sheet.get("desk_specialist_verdict") or (state.get("desk_verdicts") or {}).get(sym) or {}
                    )
                    if not desk_verdict and settings.get("trading", {}).get("inline_bull_desk_swarm", True):
                        try:
                            from monika.application.graph.team_compiler import TeamCompiler, resolve_desk_for_symbol

                            desk_id = resolve_desk_for_symbol(sym)
                            desk_verdict = await TeamCompiler.execute_desk_swarm(desk_id, sym, fact_sheet, settings)
                        except Exception as desk_err:
                            logger.debug(f"[{sym}] Desk swarm execution note: {desk_err}")
                    if desk_verdict:
                        fact_sheet["desk_specialist_verdict"] = desk_verdict

                    entry_zone_data = json.loads(ana.entry_zone) if ana.entry_zone else {}
                    market_regime = (
                        getattr(ana, "market_regime_at_analysis", None)
                        or state.get("market_regime")
                        or (state.get("macro_analysis") or {}).get("risk_sentiment")
                        or (state.get("fundamental_brief") or {}).get("risk_sentiment")
                        or "unknown"
                    )
                    vix_val = fact_sheet.get("vix") or state.get("vix_level") or state.get("vix") or 0.0
                    original_context = {
                        "decision": decision,
                        "rationale": bull_thesis,
                        "confluence_score": ana.confluence_score,
                        "confluence_factors": json.loads(ana.confluence_factors_json)
                        if ana.confluence_factors_json
                        else [],
                        "entry_price": entry_zone_data.get("price"),
                        "stop_loss": ana.stop_loss,
                        "take_profit": ana.take_profit,
                        "invalidation": ana.invalidation,
                        "user_market_intel": rel_intel,
                        "market_regime": market_regime,
                        "regime": market_regime,
                        "vix": vix_val,
                        "desk_specialist_verdict": desk_verdict,
                    }

                    turn_timeout = resolve_debate_timeout(settings, bull_client)
                    try:
                        async with asyncio.timeout(turn_timeout):
                            verified_bull_claim = await generate_bull_advocacy(
                                bull_client, sym, original_context, fact_sheet
                            )
                    except Exception as first_err:
                        logger.warning(
                            f"[{sym}] Bull advocacy attempt 1 failed ({first_err}). Retrying with existing task_role client..."
                        )
                        async with asyncio.timeout(turn_timeout):
                            verified_bull_claim = await generate_bull_advocacy(
                                bull_client, sym, original_context, fact_sheet
                            )

                    if not verified_bull_claim or verified_bull_claim.get("parse_error"):
                        logger.warning(
                            f"[{sym}] Bull advocacy parsing incomplete. Synthesizing grounded claim from Stage 2 context."
                        )
                        verified_bull_claim = {
                            "bull_thesis": original_context.get("rationale")
                            or f"Stage 2 verified {decision.upper()} thesis",
                            "strength_score": 6,
                            "evidence_cited": ["Stage 2 validated technical structure"],
                            "parse_error": True,
                            "degraded_fallback": True,
                            "is_fallback": True,
                        }

                    curr_p = float(ana.price_at_analysis or 0.0)
                    if not _is_grounded(verified_bull_claim, curr_p, reference=fact_sheet):
                        verified_bull_claim["strength_score"] = max(1, verified_bull_claim.get("strength_score", 5) - 2)
                        verified_bull_claim["ungrounded_penalty"] = True

                    return sym, {
                        "analysis_id": analysis_id,
                        "decision": decision,
                        "bull_thesis": bull_thesis,
                        "entry_zone_data": entry_zone_data,
                        "original_context": original_context,
                        "fact_sheet": fact_sheet,
                        "verified_bull_claim": verified_bull_claim,
                        "desk_specialist_verdict": desk_verdict,
                        "rel_intel": rel_intel,
                        "curr_p": curr_p,
                    }
            except Exception as e:
                logger.error(f"[{sym}] Bull advocacy failed: {e}", exc_info=True)
                return sym, None

    tasks = [_process_single(sym, r) for sym, r in actionable]
    results = await asyncio.gather(*tasks)

    updated_debate_states = dict(debate_states)
    for sym, res in results:
        if res:
            existing = dict(updated_debate_states.get(sym, {}))
            existing.update(res)
            updated_debate_states[sym] = existing

    return {"debate_states": updated_debate_states}
