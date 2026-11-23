# ==============================================================================
# File: application/analysis/tools/mixins/submission_persister.py
# ==============================================================================

"""AssetAnalysis payload normalization, proximity warnings, and database persistence."""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.mixins.base import logger
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT
from monika.domain.ports.tool_submission_store_port import (
    ToolAssetAnalysisPayload,
    ToolSubmissionStorePort,
)


class SubmissionPersister:
    """Normalizes validated analysis payloads and persists AssetAnalysis rows + triggers."""

    def __init__(self, get_store: Callable[[], ToolSubmissionStorePort]) -> None:
        self._get_store = get_store

    async def persist_submission(
        self,
        ctx: Any,
        *,
        symbol: str,
        decision: str,
        confidence: float,
        rationale: str,
        reeval_trigger: Any,
        entry_price: Optional[float],
        atr_value: Optional[float],
        context_snapshot_id: Optional[str],
        context_cds_score: Optional[float],
        inp: dict,
    ) -> dict[str, Any]:
        """Build payload, persist or idempotently update AssetAnalysis, and enqueue triggers."""
        store = self._get_store()
        brief = await store.get_latest_fundamental_brief_id(tx=ctx.session)

        entry_cond = inp.get("entry_condition")
        if inp.get("adopted_bracket") and isinstance(entry_cond, dict) and not entry_cond.get("adopted_bracket"):
            entry_cond["adopted_bracket"] = str(inp["adopted_bracket"]).strip().upper()
        reeval_trigger = reeval_trigger or inp.get("reevaluation_trigger")
        if reeval_trigger and not reeval_trigger.get("symbol"):
            reeval_trigger["symbol"] = symbol

        priced_in_override_justification = _serialize_pi_override(inp.get("priced_in_override_justification"))
        playbook_id = _clean_playbook_id(inp.get("playbook_id") or inp.get("source_strategy_id"))
        if playbook_id:
            logger.info(f"[{symbol}] AssetAnalysis linked to empirical playbook: {playbook_id}")
        is_actionable_dec = str(decision or "").lower() in ("buy", "sell")
        stored_strategy_id = AI_DISCRETIONARY_SLOT if is_actionable_dec else playbook_id
        if is_actionable_dec and playbook_id and f"[Playbook: {playbook_id}]" not in rationale:
            rationale = f"{rationale}\n\n[Playbook: {playbook_id}]".strip()

        if decision in ("buy", "sell") and entry_price and atr_value:
            proximity_warnings = await ctx._validate_smc_entry_proximity(
                symbol=symbol,
                entry_price=entry_price,
                direction=decision,
                stop_loss=float(inp["stop_loss"]) if inp.get("stop_loss") is not None else 0.0,
                atr=atr_value,
                confluence_factors=inp.get("confluence_factors"),
            )
            if proximity_warnings:
                for w in proximity_warnings:
                    logger.warning(f"[{symbol}] {w}")
                rationale = rationale + "\n\n[SYSTEM VALIDATION WARNINGS]\n" + "\n".join(proximity_warnings)

        specialist_biases_json = None
        try:
            cfg_val = await store.get_system_config_value(f"pending_specialist_biases_{symbol}", tx=ctx.session)
            if cfg_val:
                specialist_biases_json = cfg_val
        except Exception as e:
            logger.debug(f"Failed to fetch staged specialist biases: {e}")

        final_rationale = _compose_final_rationale(rationale, inp)
        common_fields = _build_common_payload_fields(
            symbol=symbol,
            brief=brief,
            decision=decision,
            confidence=confidence,
            entry_cond=entry_cond,
            reeval_trigger=reeval_trigger,
            final_rationale=final_rationale,
            priced_in_override_justification=priced_in_override_justification,
            specialist_biases_json=specialist_biases_json,
            context_snapshot_id=context_snapshot_id,
            context_cds_score=context_cds_score,
            stored_strategy_id=stored_strategy_id,
            playbook_id=playbook_id,
            inp=inp,
        )

        if ctx._submitted_analysis_id is not None:
            updated = await store.update_existing_asset_analysis(
                analysis_id=ctx._submitted_analysis_id,
                payload=ToolAssetAnalysisPayload(**common_fields),
                tx=ctx.session,
            )
            if updated is not None:
                logger.info(
                    f"Updating existing AssetAnalysis ID {updated.analysis_id} in current execution session for {symbol}"
                )
                return {
                    "status": "saved",
                    "analysis_id": updated.analysis_id,
                    "symbol": symbol,
                    "decision": updated.decision,
                    "message": "Analysis updated (idempotent retry in same session).",
                }

        price_at_analysis: Optional[float] = None
        try:
            price_at_analysis = await store.get_latest_price_close(
                symbol=symbol, timeframe="M15", as_of=clock.now(), tx=ctx.session
            )
        except Exception as e:
            logger.warning(f"Failed to fetch price_at_analysis for {symbol}: {e}")

        analysis_id = await store.create_asset_analysis_and_flush(
            payload=ToolAssetAnalysisPayload(**common_fields, price_at_analysis=price_at_analysis),
            tx=ctx.session,
        )
        ctx._submitted_analysis_id = analysis_id

        await _sync_trade_triggers(store, ctx.session, symbol, analysis_id, reeval_trigger)
        await store.commit_tx(tx=ctx.session)

        conf_display = f"{confidence:.2f}" if isinstance(confidence, (int, float)) else str(confidence)
        logger.info(f"Asset analysis saved: {symbol} → {decision} (confidence={conf_display})")

        msg = "Analysis saved successfully."
        if decision == "wait" and "System override: Forced WAIT" in rationale:
            msg = f"Analysis FORCEFULLY saved as WAIT due to validation errors. DO NOT RETRY. Errors: {rationale}"

        return {"status": "saved", "analysis_id": analysis_id, "symbol": symbol, "decision": decision, "message": msg}


def _serialize_pi_override(raw_pi_override: Any) -> Optional[str]:
    if raw_pi_override is None:
        return None
    if isinstance(raw_pi_override, dict):
        return json.dumps(raw_pi_override) if raw_pi_override else None
    if isinstance(raw_pi_override, str):
        return raw_pi_override.strip() or None
    if hasattr(raw_pi_override, "model_dump") and callable(getattr(raw_pi_override, "model_dump")):
        dumped = getattr(raw_pi_override, "model_dump")(mode="json")
        return json.dumps(dumped) if dumped else None
    return str(raw_pi_override)


def _clean_playbook_id(raw_playbook_id: Any) -> Optional[str]:
    if not raw_playbook_id:
        return None
    s_pb = str(raw_playbook_id).strip()
    if (
        not s_pb
        or s_pb.lower() in ("none", "null", "n/a", "no", "false")
        or s_pb.lower().startswith(("none_", "none ", "no_"))
    ):
        return None
    match = re.match(r"^([a-zA-Z0-9_-]+)", s_pb)
    return (match.group(1).strip() if match else s_pb)[:50]


def _compose_final_rationale(rationale: str, inp: dict) -> str:
    final_rationale = rationale or ""
    key_news = inp.get("key_news_events_considered", [])
    news_impact = inp.get("news_impact_assessment", "")
    if key_news:
        news_strs = [str(x).strip() for x in key_news if str(x).strip()]
        if news_strs:
            final_rationale += f"\n\nNews Events Considered: {', '.join(news_strs)}"
    if news_impact:
        final_rationale += f"\nNews Impact Assessment: {str(news_impact).strip()}"
    return final_rationale


def _build_common_payload_fields(
    *,
    symbol: str,
    brief: Optional[int],
    decision: str,
    confidence: float,
    entry_cond: Any,
    reeval_trigger: Any,
    final_rationale: str,
    priced_in_override_justification: Optional[str],
    specialist_biases_json: Optional[str],
    context_snapshot_id: Optional[str],
    context_cds_score: Optional[float],
    stored_strategy_id: Optional[str],
    playbook_id: Optional[str],
    inp: dict,
) -> dict[str, Any]:
    raw_invalidation = inp.get("invalidation")
    invalidation_str = (
        json.dumps(raw_invalidation)
        if isinstance(raw_invalidation, dict)
        else (str(raw_invalidation) if raw_invalidation is not None else None)
    )
    confluence_factors = inp.get("confluence_factors")
    return {
        "symbol": symbol,
        "generated_at": clock.now(),
        "brief_id": brief,
        "decision": str(decision or "wait"),
        "confidence": confidence,
        "entry_zone": json.dumps(entry_cond) if entry_cond else None,
        "stop_loss": inp.get("stop_loss"),
        "take_profit": inp.get("take_profit"),
        "invalidation": invalidation_str,
        "invalidation_price": inp.get("invalidation_price"),
        "invalidation_direction": inp.get("invalidation_direction"),
        "reevaluation_trigger": json.dumps(reeval_trigger) if reeval_trigger else None,
        "rationale": final_rationale,
        "priced_in_score": inp.get("priced_in_score"),
        "priced_in_override_justification": priced_in_override_justification,
        "confluence_score": inp.get("confluence_score"),
        "confluence_factors_json": json.dumps(confluence_factors) if confluence_factors else None,
        "specialist_biases_json": specialist_biases_json,
        "context_snapshot_id": context_snapshot_id,
        "ssvp_cds_score_at_analysis": context_cds_score,
        "decision_source": "llm_stage2",
        "source_strategy_id": stored_strategy_id,
        "has_playbook_id": bool(playbook_id),
    }


async def _sync_trade_triggers(
    store: ToolSubmissionStorePort, session: Any, symbol: str, analysis_id: Optional[int], reeval_trigger: Any
) -> None:
    try:
        cancelled_count = await store.cancel_superseded_pending_triggers(
            symbol=symbol, exclude_analysis_id=analysis_id, tx=session
        )
        if cancelled_count:
            logger.info(f"Cancelled {cancelled_count} superseded pending triggers for {symbol}")
    except Exception as e:
        logger.warning(f"Failed to cancel superseded triggers for {symbol}: {e}")

    if not reeval_trigger:
        return
    if isinstance(reeval_trigger, dict) and "symbol" not in reeval_trigger and symbol:
        reeval_trigger = dict(reeval_trigger)
        reeval_trigger["symbol"] = symbol
    raw_type = reeval_trigger.get("type", "time") if isinstance(reeval_trigger, dict) else "time"
    norm_type = "price_level" if raw_type in ("price", "price_level") else raw_type
    await store.add_trade_trigger(
        asset_analysis_id=analysis_id,
        trigger_type=norm_type,
        condition_json=json.dumps(reeval_trigger),
        status="pending",
        tx=session,
    )
