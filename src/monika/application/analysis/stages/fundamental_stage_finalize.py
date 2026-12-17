import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional

if TYPE_CHECKING:
    from monika.application.analysis.stages.fundamental_stage import FundamentalStage


import monika.core.primitives.clock as clock
from monika.application.analysis.prefetch.stage1_prefetcher import (
    CORE_STAGE1_PREFETCH_TOOLS,
    Stage1DataBundler,
    prune_stage1_tools,
)
from monika.application.analysis.prefetch.council_macro_context import build_council_macro_and_timesfm_context
from monika.core.config.strategy_profiles import is_macro_regime_council_mode
from monika.application.analysis.tools.tools_definitions import (
    MACRO_ANALYSIS_TOOLS,
    MACRO_BUNDLED_TOOLS,
    WEEKEND_CRYPTO_MACRO_TOOLS,
    WEEKEND_CRYPTO_BUNDLED_TOOLS,
    minify_tool_definitions,
)
from monika.application.analysis.validators.fundamental_verifier import verify_fundamental_brief
from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard
from monika.application.analytics.agent_performance_monitor import (
    compute_dynamic_escalation_threshold,
    get_currency_confidence_ceiling,
)
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.runtime_ports import (
    commit_session,
    create_llm_client as create_client,
    get_cache_breakpoint_manager_cls,
    get_client_for_task,
    get_cost_tracker_cls,
    get_data_feed_circuit_breaker,
    get_db_session_scope as get_session,
    get_quantized_thinking_allocator_cls,
    get_trading_event_store_cls,
    get_universal_execution_discipline,
    truncate_to_budget,
)

logger = logging.getLogger("TradingAgent.FundamentalStage")

from monika.application.analysis.stages.fundamental_stage_helpers import (
    _classify_stage1_with_prompt,
    _compile_stage1_subrole_prompt,
    ensure_brief_attached_and_loaded,
    logger,
)


async def _fundamental_stage_finalize__finalize_stage1_brief(
    self: "FundamentalStage",
    *,
    session: Any,
    brief: Any,
    result: Dict[str, Any],
    analysis_cfg: Dict[str, Any],
    data_port: Any,
    system_prompt: str,
    actual_user_message: str,
    bundled_raw_data: Any,
    prefetched_json: Any,
    weekend_btc_only_mode: bool,
    _debate_outcome: Dict[str, Any],
    start_time: datetime,
    escalated: bool,
) -> Dict[str, Any]:
    elapsed = (clock.now() - start_time).total_seconds()
    brief = await ensure_brief_attached_and_loaded(session, brief, data_port=data_port)
    _quality_flag = False
    if brief and brief.structured_json:
        try:
            _bd_sc = json.loads(brief.structured_json)
            _quality_flag = bool(_bd_sc.get("_data_quality_degraded"))
        except Exception as exc:
            logger.debug("FundamentalStage finalize quality flag check skipped: %s", exc)

    # IMP-15: Non-polluting in-memory self-consistency check (0 DB write) when escalation did not run
    if brief and not escalated and self.settings.get("trading", {}).get("stage1_self_consistency_enabled", True):
        if brief.confidence is not None and brief.confidence < 0.6 or _quality_flag:
            logger.info(
                f"Stage 1 self-consistency check triggered (confidence={brief.confidence}, degraded={_quality_flag})."
            )
            import monika.application.analysis.stages.fundamental_stage as _fs_mod

            shadow_client = _fs_mod.get_client_for_task("stage1_shadow_check", self.settings)
            if not shadow_client:
                shadow_client = self.client
            shadow_schema = {
                "type": "object",
                "properties": {
                    "currency_bias": {"type": "object"},
                    "confidence": {"type": "number"},
                    "rationale": {"type": "string"},
                },
                "required": ["currency_bias", "confidence"],
            }
            terminal_dash = (
                bundled_raw_data.get("_tier1_executive_macro_terminal") if isinstance(bundled_raw_data, dict) else None
            )
            shadow_context = (
                json.dumps(terminal_dash, indent=2)
                if terminal_dash
                else (prefetched_json[:4000] if prefetched_json else (brief.content_markdown or "")[:4000])
            )
            from monika.core.primitives.decision_primitives import build_macro_bias_questions

            shadow_questions = build_macro_bias_questions()
            shadow_prompt = (
                f"Independently assess current USD/EUR/GBP/JPY/AUD/XAU directional bias (bullish/bearish/neutral) "
                f"using the executive data context below. Do NOT reference any prior brief â€” form your own view from raw data.\n\n"
                f"{shadow_context}"
            )
            try:
                shadow_sys = _compile_stage1_subrole_prompt(
                    (
                        "You are an independent macroeconomic self-consistency verifier. "
                        "Evaluate currency directional bias strictly from raw executive data without anchoring to any prior brief."
                    ),
                    "stage1_shadow_check",
                    shadow_client,
                    self.settings,
                )
                shadow_res = await _classify_stage1_with_prompt(
                    shadow_client,
                    prompt=shadow_prompt,
                    system_prompt=shadow_sys,
                    schema=shadow_schema,
                    decision_questions=shadow_questions,
                    task_role="stage1_shadow_check",
                    state=shadow_context,
                )
                if shadow_res and isinstance(shadow_res, dict):
                    s_bias = shadow_res.get("currency_bias", {})
                    f_bias = json.loads(brief.structured_json).get("currency_bias", {}) if brief.structured_json else {}
                    diff_count = sum(
                        1
                        for c, v in f_bias.items()
                        if c in s_bias and s_bias[c] != "neutral" and v != "neutral" and s_bias[c] != v
                    )
                    if diff_count >= 2:
                        brief.confidence = min(brief.confidence or 0.7, 0.60)
                        b_data = json.loads(brief.structured_json) if brief.structured_json else {}
                        b_data["confidence"] = brief.confidence
                        b_data["macro_narrative"] = (
                            b_data.get("macro_narrative", "")
                            + "\n\n[SELF-CONSISTENCY NOTE]: Variance detected across shadow check. Confidence moderated to 0.60."
                        )
                        if brief.content_markdown:
                            brief.content_markdown += "\n\n[SELF-CONSISTENCY NOTE]: Variance detected across shadow check. Confidence moderated to 0.60."
                        brief.structured_json = json.dumps(b_data)
                        await commit_session(session)
                        logger.warning("Self-consistency check flagged variance. Moderated confidence to 0.60.")
            except Exception as e:
                logger.debug(f"Self-consistency check error: {e}")

    # ALWAYS-ON lightweight cross-check untuk brief ber-confidence tinggi (yang belum dicek oleh self-consistency)
    if (
        brief
        and brief.confidence
        and brief.confidence >= 0.60
        and not escalated
        and self.settings.get("trading", {}).get("stage1_self_consistency_enabled", True)
    ):
        try:
            import monika.application.analysis.stages.fundamental_stage as _fs_mod

            cheap_check_client = _fs_mod.get_client_for_task("stage1_shadow_check", self.settings)
            b_data = json.loads(brief.structured_json) if brief.structured_json else {}
            shadow_schema = {
                "type": "object",
                "properties": {
                    "currency_bias": {"type": "object"},
                    "rationale": {"type": "string"},
                },
                "required": ["currency_bias"],
            }
            terminal_dash = (
                bundled_raw_data.get("_tier1_executive_macro_terminal") if isinstance(bundled_raw_data, dict) else None
            )
            shadow_context = (
                json.dumps(terminal_dash, indent=2)
                if terminal_dash
                else (prefetched_json[:4000] if prefetched_json else (brief.content_markdown or "")[:4000])
            )
            from monika.core.primitives.decision_primitives import build_macro_bias_questions

            shadow_questions = build_macro_bias_questions()
            shadow_prompt = (
                "Independently assess current USD/EUR/GBP/JPY/AUD/XAU directional bias "
                "(bullish/bearish/neutral) ONLY from the executive macroeconomic data below. "
                "Do NOT reference any prior brief — form an unanchored, objective view strictly from raw data.\n\n"
                f"{shadow_context}"
            )
            always_shadow_sys = (
                _compile_stage1_subrole_prompt(
                    (
                        "You are an independent macroeconomic shadow verifier checking high-confidence briefs "
                        "against raw executive data for unanchored directional agreement."
                    ),
                    "stage1_shadow_check",
                    cheap_check_client,
                    self.settings,
                )
                if cheap_check_client
                else ""
            )
            shadow_result = (
                await _classify_stage1_with_prompt(
                    cheap_check_client,
                    prompt=shadow_prompt,
                    system_prompt=always_shadow_sys,
                    schema=shadow_schema,
                    decision_questions=shadow_questions,
                    task_role="stage1_shadow_check",
                    state=shadow_context,
                )
                if cheap_check_client
                else None
            )
            if shadow_result and isinstance(shadow_result, dict):
                s_bias = shadow_result.get("currency_bias", {})
                f_bias = b_data.get("currency_bias", {})
                tracked_keys = [k for k in ("USD", "EUR", "GBP", "JPY", "AUD", "XAU") if k in f_bias and k in s_bias]
                matching_keys = [k for k in tracked_keys if f_bias[k] == s_bias[k]]
                flagged = [
                    k
                    for k in tracked_keys
                    if f_bias[k] != "neutral" and s_bias[k] != "neutral" and f_bias[k] != s_bias[k]
                ]
                agreement_pct = (len(matching_keys) / len(tracked_keys) * 100.0) if tracked_keys else 100.0
                if agreement_pct < 60.0 or len(flagged) >= 2:
                    logger.warning(
                        f"[Stage1 Shadow Check] Low agreement ({agreement_pct:.1f}%) "
                        f"pada {flagged}. Confidence disesuaikan."
                    )
                    brief.confidence = min(brief.confidence, 0.70)
                    b_data["confidence"] = brief.confidence
                    curr_narrative = b_data.get("macro_narrative") or ""
                    b_data["macro_narrative"] = curr_narrative + (
                        f"\n\n[SYSTEM: Shadow cross-check independen berbeda "
                        f"pada {flagged} (agreement {agreement_pct:.0f}%). Confidence disesuaikan ke 0.70.]"
                    )
                    brief.structured_json = json.dumps(b_data)
                    await commit_session(session)
        except Exception as e:
            logger.debug(f"Stage1 always-on shadow check failed (non-fatal): {e}")

    brief_id = brief.id if brief else None
    if brief_id is None:
        if self.settings.get("analysis", {}).get("enable_fallback_brief", False):
            logger.warning(
                "Stage 1 completed but no brief was found in DB. "
                "Generating deterministic fallback brief to prevent pipeline stall."
            )
            brief = await self._generate_deterministic_fallback_brief(session, prefetched_json, weekend_btc_only_mode)
            brief_id = brief.id if brief else None
            if brief_id is None:
                result["success"] = False
                result["error"] = (
                    "Brief submission missing â€” LLM did not call submit tool and fallback generation failed"
                )
                return result
            result["success"] = True
            result["is_deterministic_fallback"] = True
        else:
            logger.error(
                "Stage 1 completed but no brief was found in DB. LLM may not have called submit_fundamental_brief."
            )
            result["success"] = False
            result["error"] = "Brief submission missing â€” LLM did not call submit tool"
            return result

    if (
        brief
        and not result.get("is_deterministic_fallback")
        and (escalated or not _debate_outcome or not _debate_outcome.get("ran"))
    ):
        _debate_outcome = await self._run_macro_debate(session, brief, prefetched_data=prefetched_json)
        brief = await ensure_brief_attached_and_loaded(session, brief, data_port=data_port, brief_id=brief_id)
        MINIMUM_USABLE_CONFIDENCE = 0.50
        if brief.confidence is not None and brief.confidence < MINIMUM_USABLE_CONFIDENCE and not _quality_flag:
            logger.info(
                f"Applying confidence floor {MINIMUM_USABLE_CONFIDENCE} to prevent sub-functional level (was {brief.confidence})"
            )
            brief.confidence = MINIMUM_USABLE_CONFIDENCE
            try:
                b_data = json.loads(brief.structured_json or "{}")
                b_data["confidence"] = brief.confidence
                brief.structured_json = json.dumps(b_data)
                await commit_session(session)
            except Exception as exc:
                logger.debug("FundamentalStage finalize confidence calibration sync skipped: %s", exc)

    if brief is not None and is_macro_regime_council_mode(self.settings):
        try:
            b_data = json.loads(brief.structured_json) if brief.structured_json else {}
            if not isinstance(b_data, dict):
                b_data = {}
            pillars_payload = (
                bundled_raw_data.get("council_macro_pillars") if isinstance(bundled_raw_data, dict) else None
            )
            timesfm_payload = (
                bundled_raw_data.get("timesfm_pillar_matrix") if isinstance(bundled_raw_data, dict) else None
            )
            if not pillars_payload and not timesfm_payload:
                cm_ctx = await build_council_macro_and_timesfm_context(session, self.settings)
                pillars_payload = cm_ctx.get("council_macro_pillars")
                timesfm_payload = cm_ctx.get("timesfm_pillar_matrix")
            updated = False
            if pillars_payload and "council_macro_pillars" not in b_data:
                b_data["council_macro_pillars"] = pillars_payload
                updated = True
            if timesfm_payload and "timesfm_pillar_matrix" not in b_data:
                b_data["timesfm_pillar_matrix"] = timesfm_payload
                updated = True
            if updated:
                brief.structured_json = json.dumps(b_data)
                await commit_session(session)
        except Exception as cm_err:
            logger.debug(f"Council brief metadata enrichment failed (non-fatal): {cm_err}")

    msg = (
        f"Stage 1 complete: {result['tool_calls_made']} tool calls, "
        f"{result['turns']} turns, {elapsed:.1f}s | brief_id={brief_id}"
    )
    logger.info(msg)
    await self._log(session, msg)

    try:
        es_cls = get_trading_event_store_cls()
        if es_cls is not None:
            await es_cls.emit(
                session=session,
                event_type="analysis.stage1.completed",
                payload={
                    "brief_id": brief_id,
                    "elapsed_seconds": elapsed,
                    "tool_calls_made": result.get("tool_calls_made", 0),
                    "turns": result.get("turns", 0),
                },
                correlation_id=f"cycle_stage1_{brief_id or clock.now().strftime('%Y%m%d%H%M%S')}",
                actor="fundamental_stage",
            )
    except Exception as es_err:
        logger.debug(f"Event store emit analysis.stage1.completed error: {es_err}")

    result["brief_id"] = brief_id
    result["elapsed_seconds"] = elapsed

    try:
        from monika.application.analysis.event_broadcaster import emit_analysis_event

        emit_analysis_event(
            "analysis_step_complete",
            {
                "step": "fundamental_brief",
                "stage": 1,
                "brief_id": brief_id,
                "duration_s": elapsed,
                "input_tokens": result.get("input_tokens", 0),
                "output_tokens": result.get("output_tokens", 0),
            },
        )
    except Exception as exc:
        logger.debug("FundamentalStage finalize event broadcast skipped: %s", exc)

    return result
