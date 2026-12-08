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
    resolve_escalation_display_model,
    resolve_stage1_max_turns,
)


def _parse_brief_json(brief: Any) -> Dict[str, Any]:
    raw = getattr(brief, "structured_json", None) if brief is not None else None
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception as err:
        logger.debug(f"Brief JSON parse skipped (non-fatal): {err}")
        return {}


async def _fundamental_stage_escalation__maybe_escalate_brief(
    self: "FundamentalStage",
    *,
    session: Any,
    brief: Any,
    result: Dict[str, Any],
    analysis_cfg: Dict[str, Any],
    _debate_outcome: Dict[str, Any],
    verifier_result: Dict[str, Any],
    data_port: Any,
    macro_port: Any,
    system_prompt: str,
    actual_user_message: str,
    tools_to_use: Any,
    prefetch_satisfied_tools: Any,
    weekend_btc_only_mode: bool,
    stage1_max_turns: int,
    start_time: datetime,
) -> tuple[Any, Dict[str, Any], bool]:
    # Logika Eskalasi: Panggil model lebih pintar jika confidence rendah
    escalation_model = analysis_cfg.get("fundamental_model_escalation", "")
    escalation_display_model = resolve_escalation_display_model(self.settings, analysis_cfg)
    escalation_threshold = float(analysis_cfg.get("fundamental_escalation_threshold", 0.0))

    # Eskalasi aktif jika model dikonfigurasi
    escalated = False
    if (
        brief
        and escalation_model
        and escalation_model != self.client.model
        and not result.get("is_deterministic_fallback")
    ):
        should_escalate = False
        escalation_trigger_reason = ""

        if _debate_outcome.get("escalation_required"):
            should_escalate = True
            escalation_trigger_reason = (
                f"Macro Debate flagged escalation required (Winner: {_debate_outcome.get('winner')})"
            )
        elif _debate_outcome.get("internal_hallucination"):
            should_escalate = True
            escalation_trigger_reason = "Macro Debate detected internal hallucination in initial brief"

        if not verifier_result.get("internally_consistent", True):
            should_escalate = True
            escalation_trigger_reason = (
                f"Verifier flagged contradictions: {', '.join(verifier_result.get('contradictions_found', []))}"
            )
        elif not verifier_result.get("counter_thesis_is_substantive", True):
            should_escalate = True
            escalation_trigger_reason = "Verifier flagged that counter thesis is NOT substantive or falsifiable."

        if (
            brief
            and brief.content_markdown
            and "[SYSTEM FLAG: Brief force-accepted with unresolved errors" in brief.content_markdown
        ):
            should_escalate = True
            escalation_trigger_reason = (
                "Tool Executor flagged the brief as force-accepted with unresolved completeness/schema errors."
            )

        if not should_escalate:
            try:
                hour_key = f"tool_compliance_fundamental_{clock.now().strftime('%Y%m%d_%H')}"
                comp_val = await data_port.get_system_config(hour_key) if data_port is not None else None
                if comp_val:
                    comp_data = json.loads(comp_val)
                    if comp_data.get("compliance_rate", 1.0) < 0.8:
                        should_escalate = True
                        escalation_trigger_reason = f"tool_compliance_low_{comp_data.get('compliance_rate', 0):.0%}"
            except Exception as e:
                logger.debug(f"Compliance check for escalation failed: {e}")

        # Existing: low confidence
        brief_confidence = brief.confidence if brief.confidence is not None else 1.0
        if escalation_threshold > 0 and brief_confidence < escalation_threshold:
            should_escalate = True
            escalation_trigger_reason = f"low_confidence_{brief_confidence:.0%}"

        # NEW: Currency bias contradictions (more than 4 currencies "neutral")
        b_data_parsed = _parse_brief_json(brief)
        if b_data_parsed:
            currency_bias = b_data_parsed.get("currency_bias", {})
            neutral_count = sum(1 for v in currency_bias.values() if str(v).lower() == "neutral")
            if (
                not weekend_btc_only_mode and neutral_count > 4
            ):  # More than 4 of 6 major currencies neutral = unclear analysis (skip on weekend crypto mode)
                should_escalate = True
                escalation_trigger_reason = f"too_many_neutral_biases_{neutral_count}"

        # Aggressively trigger escalation if high-impact event is within 4 hours
        upcoming_4h_list = (
            await macro_port.get_economic_calendar(
                start_time=clock.now(),
                end_time=clock.now() + timedelta(hours=4),
                impacts=["high"],
                limit=1,
            )
            if macro_port is not None
            else []
        )
        upcoming_4h = upcoming_4h_list[0] if upcoming_4h_list else None

        if upcoming_4h:
            should_escalate = True
            escalation_trigger_reason = f"high_impact_event_within_4h_{str(upcoming_4h.get('event_name', ''))[:30]}"
        elif not b_data_parsed or "priced_in_assessment" not in b_data_parsed:
            upcoming_6h_list = (
                await macro_port.get_economic_calendar(
                    start_time=clock.now(),
                    end_time=clock.now() + timedelta(hours=6),
                    impacts=["high"],
                    limit=1,
                )
                if macro_port is not None
                else []
            )
            upcoming_6h = upcoming_6h_list[0] if upcoming_6h_list else None
            if upcoming_6h:
                should_escalate = True
                escalation_trigger_reason = (
                    f"missing_priced_in_assessment_with_upcoming_{str(upcoming_6h.get('event_name', ''))[:30]}"
                )

        if b_data_parsed.get("_data_quality_degraded"):
            should_escalate = True
            escalation_trigger_reason = "brief_force_accepted_with_validation_errors"

        if should_escalate:
            pass
        else:
            if b_data_parsed:
                currency_conf = b_data_parsed.get("currency_confidence", {})
                low_conf_count = sum(1 for v in currency_conf.values() if v < 0.5)
                if low_conf_count > 2:
                    should_escalate = True
                    escalation_trigger_reason = f"low_currency_confidence_{low_conf_count}"

            if not should_escalate:
                try:
                    _, _, contamination_risk = await BriefContaminationGuard.validate_brief_integrity(
                        session, b_data_parsed, self.settings
                    )
                    if 0.3 <= contamination_risk < 0.5:
                        should_escalate = True
                        escalation_trigger_reason = f"borderline_contamination_risk_{contamination_risk:.2f}"
                except Exception as e:
                    logger.debug(f"Contamination escalation check failed (non-fatal): {e}")

        if should_escalate:
            # Cek apakah sudah escalate hari ini
            today = clock.now().strftime("%Y-%m-%d")
            esc_key = f"fundamental_escalated_{today}"

            async with get_session() as check_session:
                check_port = get_analysis_data_port(check_session)
                esc_val = await check_port.get_system_config(esc_key) if check_port is not None else None

                escalation_limit = await compute_dynamic_escalation_threshold(check_session, base_limit=1)

            escalation_count = int(esc_val) if (esc_val is not None and esc_val.isdigit()) else 0

            force_bypass_budget = bool(b_data_parsed.get("_data_quality_degraded"))
            if escalation_count >= escalation_limit and not force_bypass_budget:
                logger.info(
                    f"Escalation to {escalation_display_model} skipped: already escalated {escalation_count} times today. "
                    f"Cost control limit is {escalation_limit}."
                )
            else:
                if force_bypass_budget and escalation_count >= escalation_limit:
                    logger.warning("Escalation budget exhausted TAPI brief degraded â€” bypass budget, tetap eskalasi.")
                logger.warning(
                    f"Escalation Triggered! Reason: {escalation_trigger_reason}. "
                    f"Escalating to {escalation_display_model} (checking budget first)."
                )
                pre_escalation_brief_id = getattr(brief, "id", None)
                # Periksa sisa budget sebelum eskalasi
                try:
                    is_paused = False
                    cost_cls = get_cost_tracker_cls()
                    if cost_cls is not None:
                        async with get_session() as budget_session:
                            is_paused = await cost_cls.is_budget_paused(budget_session, settings=self.settings)

                    if is_paused:
                        logger.info("Paid AI budget reached â€” executing stage1_escalation via free fallback chain.")
                    import monika.application.analysis.stages.fundamental_stage as _fs_mod

                    escalation_client = _fs_mod.get_client_for_task("stage1_escalation", self.settings)

                    esc_msg = (
                        actual_user_message
                        + f"""

--- ESCALATION REQUIRED ---
Trigger reason: {escalation_trigger_reason} (previous confidence: {brief_confidence:.2f}, threshold: {escalation_threshold}).
Your task is to re-evaluate the data from scratch with extreme scrutiny and produce an authoritative Fundamental Brief.

INSTRUCTIONS:
1. Re-weigh all fresh and pre-fetched macroeconomic data with zero confirmation bias.
2. Submit an authoritative NEW fundamental brief via `submit_fundamental_brief` that resolves all ambiguities.
   - For ANY non-neutral bias, ensure `invalidation_conditions` has >= 40 chars and concrete numerical levels.
   - For ANY sticky currency (bias held >=4 cycles), ensure `bias_continuity_justification` has >= 15 chars (recommended >= 40 chars) with concrete numeric evidence.
"""
                    )
                    esc_system_prompt = _compile_stage1_subrole_prompt(
                        system_prompt, "stage1_escalation", escalation_client, self.settings
                    )
                    stage1_esc_cfg = self.settings.get("llm", {}).get("task_roles", {}).get("stage1_escalation", {})
                    raw_esc_turns = stage1_esc_cfg.get("max_tool_turns") if isinstance(stage1_esc_cfg, dict) else None
                    has_esc_turns = (
                        isinstance(raw_esc_turns, int) and not isinstance(raw_esc_turns, bool) and raw_esc_turns > 0
                    )
                    is_agentic_esc = bool(analysis_cfg.get("agentic", {}).get("enabled", False))
                    escalation_max_turns = (
                        resolve_stage1_max_turns(
                            self.settings,
                            "stage1_escalation",
                            is_agentic=is_agentic_esc,
                            is_prefetch_healthy=True,
                        )
                        if has_esc_turns
                        else stage1_max_turns
                    )
                    esc_result = await escalation_client.run_agent(
                        session=session,
                        system_prompt=esc_system_prompt,
                        user_message=esc_msg,
                        tools=tools_to_use,
                        stage_name="fundamental",
                        prefetch_satisfied_tools=prefetch_satisfied_tools,
                        max_tool_turns=escalation_max_turns,
                        task_role="stage1_escalation",
                        domain_profile="trading",
                    )

                    if esc_result["success"]:
                        esc_brief = (
                            await data_port.get_latest_fundamental_brief_entity() if data_port is not None else None
                        )

                        if esc_brief and getattr(esc_brief, "id", None) != pre_escalation_brief_id:
                            old_brief = brief
                            brief = esc_brief
                            result = esc_result
                            try:
                                if data_port is not None and pre_escalation_brief_id is not None:
                                    await data_port.delete_fundamental_brief_by_id(pre_escalation_brief_id)
                                logger.info(
                                    f"Cleaned up pre-escalation draft brief (id={pre_escalation_brief_id}) in favor of authoritative escalated brief (id={getattr(brief, 'id', None)})"
                                )
                            except Exception as del_err:
                                logger.debug(f"Pre-escalation draft brief cleanup error (non-fatal): {del_err}")

                            try:
                                stage1_esc = (
                                    self.settings.get("llm", {}).get("task_roles", {}).get("stage1_escalation", {})
                                )
                                cross_check_model = (
                                    stage1_esc.get("fallback_1")
                                    or stage1_esc.get("fallback_2")
                                    or stage1_esc.get("fallback")
                                    or stage1_esc.get("primary")
                                )
                                esc_model_str = (
                                    escalation_display_model if isinstance(escalation_display_model, str) else ""
                                )
                                if cross_check_model and cross_check_model != esc_model_str:
                                    cross_client = create_client(cross_check_model, self.settings)
                                else:
                                    import monika.application.analysis.stages.fundamental_stage as _fs_mod

                                    cross_client = _fs_mod.get_client_for_task("stage1_shadow_check", self.settings)
                                cross_schema = {
                                    "type": "object",
                                    "properties": {
                                        "currency_bias": {"type": "object"},
                                        "confidence": {"type": "number"},
                                        "one_line_reasoning": {"type": "string"},
                                    },
                                    "required": ["currency_bias", "confidence", "one_line_reasoning"],
                                }
                                cross_prompt = (
                                    "Independently assess current USD/EUR/GBP/JPY/AUD/XAU directional bias (bullish/bearish/neutral) "
                                    "using the data context below. Do NOT reference any prior brief -- form your own view from raw data.\n\n"
                                    f"{esc_msg}"
                                )
                                cross_sys = _compile_stage1_subrole_prompt(
                                    (
                                        "You are an independent macroeconomic cross-check verifier. "
                                        "Assess directional currency bias strictly from raw executive data with zero prior-brief anchoring."
                                    ),
                                    "stage1_shadow_check",
                                    cross_client,
                                    self.settings,
                                )
                                cross_result = (
                                    await _classify_stage1_with_prompt(
                                        cross_client,
                                        prompt=cross_prompt,
                                        system_prompt=cross_sys,
                                        schema=cross_schema,
                                        decision_questions=None,
                                        task_role="stage1_shadow_check",
                                    )
                                    if cross_client
                                    else None
                                )
                                if cross_result:
                                    esc_bias = (
                                        json.loads(brief.structured_json).get("currency_bias", {})
                                        if brief.structured_json
                                        else {}
                                    )
                                    cross_bias = cross_result.get("currency_bias", {})
                                    disagreements = [
                                        c
                                        for c in esc_bias
                                        if c in cross_bias
                                        and esc_bias[c] != "neutral"
                                        and cross_bias[c] != "neutral"
                                        and esc_bias[c] != cross_bias[c]
                                    ]
                                    if len(disagreements) >= 2:
                                        logger.warning(
                                            f"[Stage1 Escalation] Cross-provider disagreement pada {disagreements} antara {escalation_display_model} dan {cross_check_model}. Confidence dibatasi."
                                        )
                                        brief.confidence = min(brief.confidence or 0.7, 0.65)
                                        b_data = json.loads(brief.structured_json) if brief.structured_json else {}
                                        b_data["confidence"] = brief.confidence
                                        b_data["macro_narrative"] = b_data.get("macro_narrative", "") + (
                                            f"\n\n[SYSTEM: Cross-provider check ({cross_check_model}) tidak sepakat pada {disagreements}. "
                                            f"Confidence dibatasi menunggu konfirmasi siklus berikutnya.]"
                                        )
                                        brief.structured_json = json.dumps(b_data)
                                        await commit_session(session)
                            except Exception as cross_err:
                                logger.debug(f"Cross-provider escalation sanity check gagal (non-fatal): {cross_err}")

                        # Update escalation count
                        if data_port is not None:
                            existing_val = await data_port.get_system_config(esc_key)
                            new_esc_val = str(int(existing_val) + 1) if existing_val is not None else "1"
                            await data_port.set_system_config(esc_key, new_esc_val)
                        escalated = True
                except Exception as e:
                    logger.warning(f"Escalation execution failed: {e}")
                    elapsed = (clock.now() - start_time).total_seconds()
                brief = await ensure_brief_attached_and_loaded(
                    session, brief, data_port=data_port, brief_id=pre_escalation_brief_id
                )
    return brief, result, escalated
