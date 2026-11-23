# ==============================================================================
# File: graph/nodes/debate/bear_dissent_node.py
# ==============================================================================

import asyncio
import logging
from typing import Any, Dict, Optional

from langchain_core.runnables.config import RunnableConfig

from monika.application.analysis.debate.bear_analyst import generate_bear_dissent
from monika.application.graph.nodes.debate.helpers import (
    _is_grounded,
    resolve_debate_timeout,
    sync_facade_patches,
)
from monika.application.graph.state import TradingState
from monika.domain.ports.graph_runtime_port import GraphRuntimePort

logger = logging.getLogger("TradingAgent.Graph.Debate.BearDissentNode")


def _graph_runtime() -> GraphRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def get_client_for_task(task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
    return _graph_runtime().get_client_for_task(task_role, settings)


async def bear_dissent_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Sub-agent node: Bear Dissent.
    Menantang klaim bull, mendeteksi risiko tersembunyi, dan mengukur level ketidaksepakatan (disagreement).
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

    debate_states = dict(state.get("debate_states", {}))
    bear_client = get_client_for_task("debate_bear", settings)

    semaphore = asyncio.Semaphore(3)

    async def _process_single(sym: str, r: dict):
        deb = debate_states.get(sym, {})
        verified_bull_claim = deb.get("verified_bull_claim")
        original_context = deb.get("original_context")
        fact_sheet = deb.get("fact_sheet") or ""
        curr_p = deb.get("curr_p", 0.0)

        if not verified_bull_claim or not original_context:
            return sym, None

        turn = deb.get("turn", 1)
        rebuttal_claim = (
            deb.get("bull_rebuttal") or deb.get("bear_rebuttal") or deb.get("rebuttal") or deb.get("pro_rebuttal")
        )
        rebuttal_completed = bool(rebuttal_claim or deb.get("rebuttal_completed", False))

        turn_timeout = resolve_debate_timeout(settings, bear_client)
        async with semaphore:
            try:
                try:
                    async with asyncio.timeout(turn_timeout):
                        bear_dissent = await generate_bear_dissent(
                            bear_client,
                            sym,
                            original_context,
                            verified_bull_claim,
                            fact_sheet,
                            rebuttal=rebuttal_claim,
                        )
                except Exception as first_err:
                    logger.warning(
                        f"[{sym}] Bear dissent attempt 1 failed ({first_err}). Retrying with existing task_role client..."
                    )
                    async with asyncio.timeout(turn_timeout):
                        bear_dissent = await generate_bear_dissent(
                            bear_client,
                            sym,
                            original_context,
                            verified_bull_claim,
                            fact_sheet,
                            rebuttal=rebuttal_claim,
                        )

                if not bear_dissent or bear_dissent.get("parse_error"):
                    logger.warning(
                        f"[{sym}] Bear dissent parsing incomplete. Synthesizing grounded dissent from Fact Sheet."
                    )
                    bear_dissent = {
                        "bear_dissent": "Fallback: Evaluating standard structural counter-risks from Fact Sheet.",
                        "risk_severity": 5,
                        "evidence_cited": ["Standard structural risk parameters"],
                        "parse_error": True,
                        "degraded_fallback": True,
                        "is_fallback": True,
                    }

                if not _is_grounded(
                    bear_dissent, curr_p, reference=fact_sheet if isinstance(fact_sheet, dict) else None
                ):
                    bear_dissent["risk_severity"] = max(1, bear_dissent.get("risk_severity", 5) - 2)
                    bear_dissent["ungrounded_penalty"] = True

                if rebuttal_claim:
                    bull_strength = rebuttal_claim.get(
                        "rebuttal_strength", verified_bull_claim.get("strength_score", 5)
                    )
                else:
                    bull_strength = verified_bull_claim.get("strength_score", 5)
                bear_severity = bear_dissent.get("risk_severity", 5)
                disagreement = abs(bull_strength - (10 - bear_severity))
                divergence = round(disagreement / 10.0, 2)
                max_rounds = int(debate_cfg.get("debate_rounds", 2) or 2)
                needs_rebuttal = divergence > 0.40 and turn < max_rounds and max_rounds >= 2

                if needs_rebuttal:
                    logger.info(
                        f"[{sym}] High debate divergence ({divergence:.2f}) at turn {turn}/{max_rounds} — cyclic dialectic rebuttal required"
                    )

                return sym, {
                    "bear_dissent": bear_dissent,
                    "disagreement": disagreement,
                    "divergence": divergence,
                    "turn": turn,
                    "max_rounds": max_rounds,
                    "needs_rebuttal": needs_rebuttal,
                    "rebuttal_completed": turn >= max_rounds,
                }
            except Exception as e:
                logger.error(f"[{sym}] Bear dissent failed: {e}", exc_info=True)
                return sym, None

    tasks = [_process_single(sym, r) for sym, r in actionable]
    results = await asyncio.gather(*tasks)

    for sym, res in results:
        if res:
            existing = debate_states.get(sym, {})
            existing.update(res)
            debate_states[sym] = existing

    return {"debate_states": debate_states}
