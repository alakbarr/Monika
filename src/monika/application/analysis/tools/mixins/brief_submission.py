# ==============================================================================
# File: application/analysis/tools/mixins/brief_submission.py
# ==============================================================================

"""
Fundamental Brief Submission and Validation Mixin for ToolExecutor.
Encapsulates anti-anchoring guards, DXY checks, COT verification, and brief persistence.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta

from pydantic import ValidationError

import monika.core.primitives.clock as clock
from monika.core.serialization import (
    coerce_risk_event_list,
    coerce_str_dict,
    finite_float_or_none,
    safe_json_loads,
    sanitize_nonfinite_nested,
)
from monika.application.analysis.schemas import SubmitFundamentalBriefSchema
from monika.application.analysis.tools.mixins.base import _ToolExecutorBase, logger
from monika.application.analysis.tools.mixins.brief_formatters import (
    _BIAS_TO_SIGN,
    _FX_BASE_QUOTE,
    _NARRATIVE_REGIME_KEYWORDS,
    _REGIME_PUNCT_STRIP,
    STANDARD_FX_PAIRS_BASE_QUOTE,
    VALID_MACRO_REGIMES,
    _extract_priced_in_baseline_score,
    _resolve_bias_sign,
    cap_empirical_priced_in_scores,
    format_macro_intelligence_dossier,
    reconcile_fx_pair_macro_matrix,
    sanitize_macro_regime,
)
from monika.application.analysis.tools.mixins.brief_validators import (
    check_anchoring_and_require_justification,
    cross_check_all_currencies_priced_in,
    validate_fundamental_brief_completeness,
    validate_key_data_points,
)
from monika.domain.ports.tool_submission_store_port import ToolSubmissionStorePort


def _get_tool_submission_store() -> ToolSubmissionStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_submission_store", ToolSubmissionStorePort)


__all__ = [
    "FundamentalBriefComponent",
    "FundamentalBriefMixin",
    "STANDARD_FX_PAIRS_BASE_QUOTE",
    "VALID_MACRO_REGIMES",
    "_BIAS_TO_SIGN",
    "_FX_BASE_QUOTE",
    "_NARRATIVE_REGIME_KEYWORDS",
    "_REGIME_PUNCT_STRIP",
    "_extract_priced_in_baseline_score",
    "_get_tool_submission_store",
    "_resolve_bias_sign",
    "cap_empirical_priced_in_scores",
    "format_macro_intelligence_dossier",
    "reconcile_fx_pair_macro_matrix",
    "sanitize_macro_regime",
]


class FundamentalBriefComponent(_ToolExecutorBase):
    """Mixin providing fundamental brief validation and submission logic."""

    async def _validate_fundamental_brief_completeness(self, inp: dict) -> list[str]:
        """Check if fundamental brief contains all required analysis components."""
        return await validate_fundamental_brief_completeness(self, inp, store_getter=_get_tool_submission_store)

    async def _check_anchoring_and_require_justification(
        self, current_bias: dict, justification_map: dict
    ) -> list[str]:
        return await check_anchoring_and_require_justification(self, current_bias, justification_map)

    async def _validate_key_data_points(self, inp: dict) -> list[str]:
        """Cross-checks quantitative figures restated by the model against empirical tool outputs."""
        return await validate_key_data_points(self, inp, store_getter=_get_tool_submission_store)

    async def _cross_check_all_currencies_priced_in(self, inp: dict) -> list[str]:
        return await cross_check_all_currencies_priced_in(self, inp, store_getter=_get_tool_submission_store)

    async def _tool_submit_fundamental_brief(self, inp: dict) -> dict:
        """Persists institutional macro narrative and currency biases to DB (marking completion of Stage 1)."""
        inp.pop("submit_attempts", None)  # Tolerate supplementary LLM arguments

        for wrapper in ("input", "brief", "data", "parameters", "args", "payload"):
            if wrapper in inp and isinstance(inp[wrapper], dict) and len(inp) == 1:
                inp = inp[wrapper]
                break

        # Contamination guard
        stage2_tools = {
            "get_smc_zones",
            "get_technical_indicators",
            "get_swing_points",
            "get_fvg_zones",
            "get_order_blocks",
        }
        effective_stage1_called = set(self.called_tools)
        if "get_crypto_context" in effective_stage1_called:
            # get_technical_indicators is a constituent subtool of get_crypto_context
            # providing cross-asset BTC context, not Stage 2 single-asset technical bias.
            effective_stage1_called.discard("get_technical_indicators")

        contaminated = stage2_tools.intersection(effective_stage1_called)
        if contaminated:
            logger.warning(f"Stage 1 contamination detected: {contaminated}. Blocking submission.")
            return {
                "status": "rejected",
                "errors": [f"You called Stage 2 tools ({', '.join(contaminated)}) during Stage 1."],
                "error_classification": "CONTAMINATION_ERROR",
                "guidance": "Stage 1 must ONLY use macro/fundamental tools. Do NOT call technical/SMC tools. Restart your reasoning focusing purely on fundamental drivers.",
            }

        # Deterministic priced-in check using EURUSD as a baseline proxy for USD
        try:
            warnings = await self._cross_check_all_currencies_priced_in(inp)
            if warnings:
                inp["macro_narrative"] = inp.get("macro_narrative", "") + (
                    "\n\n[SYSTEM WARNING: Deterministic Priced-In Check triggered.\n"
                    + "\n".join(warnings)
                    + "\nStage 2 agents must exercise caution and increase confluence thresholds.]"
                )
        except Exception as e:
            logger.error(f"Deterministic priced-in check failed: {e}")

        raw_auto_pi = inp.get("automated_priced_in")
        has_raw_regime = "macro_regime" in inp
        raw_narr = inp.get("macro_narrative")
        sanitized_regime = (
            sanitize_macro_regime(inp.get("macro_regime"), raw_narr)
            if has_raw_regime
            else sanitize_macro_regime("mixed", raw_narr)
        )
        if has_raw_regime:
            inp["macro_regime"] = sanitized_regime

        try:
            validated_data = SubmitFundamentalBriefSchema.model_validate(inp)
            inp = validated_data.model_dump(mode="json")
        except ValidationError as e:
            error_msgs = [f"Field '{'.'.join(str(x) for x in err['loc'])}': {err['msg']}" for err in e.errors()]
            logger.warning(f"Pydantic validation failed for submit_fundamental_brief: {error_msgs}")
            guidance = "Please fix the schema formatting errors above and call the tool again."
            if any("priced_in_assessment" in msg for msg in error_msgs):
                guidance += (
                    " Required `priced_in_assessment` object shape: "
                    '{"dominant_driver": "<macro driver>", "priced_in_score": <1-10>, '
                    '"sell_the_news_risk": "low"|"medium"|"high", '
                    '"cot_positioning_percentile": <0-100>, "retail_sentiment_percentile": <0-100>}.'
                )
            return {
                "status": "validation_failed",
                "errors": error_msgs,
                "error_classification": "SCHEMA_ERROR",
                "guidance": guidance,
            }

        inp["macro_regime"] = (
            sanitized_regime
            if has_raw_regime
            else sanitize_macro_regime(inp.get("macro_regime"), inp.get("macro_narrative"))
        )
        inp["per_asset_macro_matrix"] = reconcile_fx_pair_macro_matrix(
            inp.get("currency_bias", {}),
            inp.get("per_asset_macro_matrix", {}),
        )

        # Validate Completeness
        completeness_errors = await self._validate_fundamental_brief_completeness(inp)
        data_anchor_errors = await self._validate_key_data_points(inp)
        completeness_errors.extend(data_anchor_errors)

        merged_justifications = {
            **safe_json_loads(inp.get("bias_change_justification"), {}, expected_type=dict),
            **safe_json_loads(inp.get("bias_continuity_justification"), {}, expected_type=dict),
        }
        anchoring_errors = await self._check_anchoring_and_require_justification(
            inp.get("currency_bias", {}), merged_justifications
        )
        if anchoring_errors:
            completeness_errors.extend(anchoring_errors)

        non_neutral_currencies = [c for c, b in inp.get("currency_bias", {}).items() if b != "neutral"]
        invalidation_map = inp.get("invalidation_conditions", {})
        missing_invalidation = [
            c for c in non_neutral_currencies if c not in invalidation_map or not invalidation_map.get(c, "").strip()
        ]
        if missing_invalidation:
            completeness_errors.append(
                f"MISSING_INVALIDATION: The following currencies carry directional biases but lack "
                f"invalidation_conditions: {missing_invalidation}. Every directional thesis "
                f"MUST establish a falsifiable invalidation boundary."
            )

        # Checklist verification
        checklist = inp.get("checklist", {})
        if checklist.get("contradiction_existed"):
            counter_thesis = inp.get("strongest_counter_thesis", "")
            if not any(ch.isdigit() for ch in counter_thesis):
                completeness_errors.append(
                    "CONTRADICTION_UNRESOLVED_NO_EVIDENCE: contradiction_existed=True, but strongest_counter_thesis lacks verifiable numerical evidence (price levels, percentages, dates, basis points) resolving the contradiction."
                )

        # Ceiling check
        try:
            from monika.application.analytics.agent_performance_monitor import get_currency_confidence_ceiling

            ceilings = await get_currency_confidence_ceiling(self.session)
            currency_conf = inp.get("currency_confidence", {})
            for cur, conf in currency_conf.items():
                ceiling = ceilings.get(cur, 0.95)
                if conf > ceiling:
                    completeness_errors.append(
                        f"CONFIDENCE_CEILING_EXCEEDED: Your confidence for {cur} ({conf}) exceeds the historical accuracy ceiling ({ceiling}). "
                        f"Please lower your confidence to max {ceiling}."
                    )
        except Exception as e:
            logger.error(f"Error checking confidence ceilings: {e}")

        if completeness_errors:
            self.submit_attempts += 1
            logger.warning(f"Brief rejected (incomplete, attempt {self.submit_attempts}): {completeness_errors}")
            return {
                "status": "rejected",
                "errors": completeness_errors,
                "error_classification": "INCOMPLETE_ANALYSIS",
                "attempt": self.submit_attempts,
                "guidance": (
                    "Your brief is incomplete and CANNOT be force-accepted. "
                    "Fix EVERY listed error above and resubmit via submit_fundamental_brief."
                ),
            }

        from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard

        brief_data_for_check = {
            "currency_bias": inp.get("currency_bias", {}),
            "risk_sentiment": inp.get("risk_sentiment", "mixed"),
            "confidence": inp.get("confidence", 0.5),
            "macro_narrative": inp.get("macro_narrative", ""),
            "macro_catalysts": inp.get("macro_catalysts", []),
        }
        is_safe, contamination_issues, contamination_risk = await BriefContaminationGuard.validate_brief_integrity(
            self.session, brief_data_for_check, self.settings
        )
        CONTAMINATION_HARD_BLOCK_THRESHOLD = 0.4

        if not is_safe or contamination_risk >= CONTAMINATION_HARD_BLOCK_THRESHOLD:
            self.submit_attempts += 1
            logger.warning(
                f"Brief REJECTED (contamination_risk={contamination_risk:.2f}, attempt {self.submit_attempts}): "
                f"{contamination_issues}"
            )
            return {
                "status": "rejected",
                "errors": contamination_issues,
                "error_classification": "INTERNAL_CONTRADICTION",
                "attempt": self.submit_attempts,
                "guidance": (
                    "The brief contains unresolved internal contradictions (see errors above) "
                    "and cannot be accepted (fail-closed safety constraint). "
                    "You MUST harmonize currency_bias with risk_sentiment or explicitly articulate "
                    "in macro_narrative which data source is authoritative and WHY before resubmitting."
                ),
            }

        store = _get_tool_submission_store()

        # Deterministic confidence ceiling
        try:
            declared_confidence = float(inp.get("confidence", 0.7))
            ceiling_reasons = []
            hard_ceiling = 1.0

            if contamination_risk >= 0.35:
                hard_ceiling = min(hard_ceiling, 0.65)
                ceiling_reasons.append(f"contamination_risk={contamination_risk:.2f}")

            vix_close = await store.get_latest_vix_close(tx=self.session)
            if vix_close is not None and vix_close >= 28:
                hard_ceiling = min(hard_ceiling, 0.70)
                ceiling_reasons.append(f"vix={vix_close:.1f}>=28")

            now_2h = clock.now()
            upcoming_2h = await store.list_high_impact_events(
                start_time=now_2h,
                end_time=now_2h + timedelta(hours=2),
                limit=5,
                tx=self.session,
            )
            if upcoming_2h:
                event_currencies = set()
                for ev in upcoming_2h:
                    if ev.currency:
                        event_currencies.add(ev.currency.upper())
                inp["_upcoming_event_currencies"] = list(event_currencies)
                hard_ceiling = min(hard_ceiling, 0.70)
                ev_names = ", ".join(str(e.event_name)[:25] for e in upcoming_2h[:3])
                ceiling_reasons.append(f"high_impact_event_within_2h({ev_names})")

            if declared_confidence > hard_ceiling:
                logger.warning(
                    f"[ConfidenceCeiling] Stage1 confidence clamped {declared_confidence:.2f} -> {hard_ceiling:.2f}. Reasons: {ceiling_reasons}"
                )
                inp["confidence"] = hard_ceiling
                inp["macro_narrative"] = (
                    inp.get("macro_narrative", "")
                    + f"\n\n[SYSTEM: Confidence auto-capped to {hard_ceiling:.2f} (declared {declared_confidence:.2f}) due to: {', '.join(ceiling_reasons)}.]"
                )
        except Exception as e:
            logger.debug(f"Deterministic confidence ceiling check failed (non-fatal): {e}")

        # Empirical Priced-In Cap when automated_priced_in baseline is available and <= 4 without imminent event
        auto_pi_source = raw_auto_pi
        if auto_pi_source is None:
            cand_self = getattr(self, "automated_priced_in", None)
            if isinstance(cand_self, (dict, int, float)) and not isinstance(cand_self, bool):
                auto_pi_source = cand_self
        if auto_pi_source is None:
            ctx_d = getattr(self, "context_data", None)
            if isinstance(ctx_d, dict):
                cand_ctx = ctx_d.get("automated_priced_in")
                if isinstance(cand_ctx, (dict, int, float)) and not isinstance(cand_ctx, bool):
                    auto_pi_source = cand_ctx
        if auto_pi_source is not None:
            has_imminent_2h = bool(inp.get("_upcoming_event_currencies"))
            inp["asset_priced_in_scores"] = cap_empirical_priced_in_scores(
                inp.get("asset_priced_in_scores", {}),
                auto_pi_source,
                has_imminent_high_impact=has_imminent_2h,
            )

        now = clock.now()
        validity = self.settings.get("data_quality", {}).get("brief_validity_hours", 12.0)
        valid_until = now + timedelta(hours=validity)

        priced_in = inp["priced_in_assessment"]
        pi_score = int(priced_in["priced_in_score"])
        priced_in["priced_in_score"] = pi_score

        if pi_score <= 3:
            now_utc = clock.now()
            total_high_events = await store.count_recent_breaking_news_and_high_events(
                since=now_utc - timedelta(hours=24),
                until=now_utc,
                tx=self.session,
            )
            if total_high_events >= 5:
                logger.warning(
                    f"Sanity Check Failed: pi_score={pi_score} but {total_high_events} high/breaking news found."
                )
                inp["macro_narrative"] = inp.get("macro_narrative", "") + (
                    f"\n\n[SYSTEM WARNING: priced_in_score is low ({pi_score}) despite {total_high_events} recent "
                    f"HIGH/BREAKING events. The market may have already priced these in! Stage 2 should exercise caution.]"
                )

        current_risk = priced_in.get("sell_the_news_risk")
        if pi_score >= 8:
            priced_in["sell_the_news_risk"] = "high"
        elif pi_score in (5, 6, 7):
            if current_risk not in ("medium", "high"):
                priced_in["sell_the_news_risk"] = "medium"
        elif pi_score in (3, 4):
            if current_risk not in ("low", "medium"):
                priced_in["sell_the_news_risk"] = "low"
        else:
            if current_risk not in ("not_applicable", "low"):
                priced_in["sell_the_news_risk"] = "not_applicable"
        inp["priced_in_assessment"] = priced_in

        dossier_markdown = format_macro_intelligence_dossier(inp, now=now, valid_until=valid_until)

        structured_payload = sanitize_nonfinite_nested(
            {
                "generated_at": now.isoformat(),
                "macro_narrative": inp.get("macro_narrative") or "",
                "key_drivers": safe_json_loads(inp.get("key_drivers"), [], expected_type=list),
                "currency_bias": safe_json_loads(inp.get("currency_bias"), {}, expected_type=dict),
                "currency_confidence": safe_json_loads(inp.get("currency_confidence"), {}, expected_type=dict),
                "invalidation_conditions": safe_json_loads(inp.get("invalidation_conditions"), {}, expected_type=dict),
                "per_asset_macro_matrix": safe_json_loads(inp.get("per_asset_macro_matrix"), {}, expected_type=dict),
                "asset_priced_in_scores": safe_json_loads(inp.get("asset_priced_in_scores"), {}, expected_type=dict),
                "yield_curve_regime": inp.get("yield_curve_regime"),
                "systemic_liquidity_trend": inp.get("systemic_liquidity_trend"),
                "strongest_counter_thesis": inp.get("strongest_counter_thesis") or "",
                "key_upcoming_risks": coerce_risk_event_list(inp.get("key_upcoming_risks")),
                "risk_sentiment": inp.get("risk_sentiment") or "mixed",
                "macro_regime": sanitize_macro_regime(
                    inp.get("macro_regime") or "mixed",
                    inp.get("macro_narrative"),
                ),
                "confidence": finite_float_or_none(inp.get("confidence"))
                if finite_float_or_none(inp.get("confidence")) is not None
                else 0.5,
                "priced_in_assessment": inp.get("priced_in_assessment"),
                "key_data_points_used": safe_json_loads(inp.get("key_data_points_used"), {}, expected_type=dict),
                "checklist": safe_json_loads(inp.get("checklist"), {}, expected_type=dict),
                "bias_continuity_justification": safe_json_loads(
                    inp.get("bias_continuity_justification"), {}, expected_type=dict
                ),
                "_data_quality_degraded": bool(inp.get("_data_quality_degraded", False)),
                "_degradation_reasons": safe_json_loads(inp.get("_degradation_reasons"), [], expected_type=list),
            }
        )
        conf_val = structured_payload["confidence"]

        created_brief = await store.create_fundamental_brief(
            generated_at=now,
            valid_until=valid_until,
            content_markdown=dossier_markdown,
            structured_json=json.dumps(structured_payload),
            confidence=conf_val,
            risk_sentiment=structured_payload["risk_sentiment"],
            tx=self.session,
        )
        saved_brief_id = created_brief.brief_id

        try:
            from monika.application.analysis.memory.chronicle_writer import ChronicleWriter

            prev_brief = await store.get_previous_fundamental_brief_record(
                exclude_brief_id=saved_brief_id,
                tx=self.session,
            )
            if prev_brief:
                await ChronicleWriter(self.settings).maybe_record_regime_shift(
                    self.session, created_brief.record, prev_brief
                )
        except Exception as chronicle_err:
            logger.debug(f"Failed to record chronicle regime shift (non-fatal): {chronicle_err}")

        priced_in = inp["priced_in_assessment"]
        priced_in_summary = (
            f", priced_in_score={priced_in.get('priced_in_score')}, "
            f"sell_news_risk={priced_in.get('sell_the_news_risk')}"
        )

        logger.info(
            f"Fundamental brief saved (id={saved_brief_id}, sentiment={inp.get('risk_sentiment')}{priced_in_summary})"
        )

        try:
            recent_briefs = await store.list_recent_fundamental_briefs(limit=6, tx=self.session)
            streak_warnings = []
            flip_flop_warnings = []
            new_bias = inp.get("currency_bias", {})
            for currency, bias in new_bias.items():
                if bias == "neutral":
                    continue
                history = []
                for prev in recent_briefs[1:4]:
                    if not prev.structured_json:
                        continue
                    parsed_prev = safe_json_loads(prev.structured_json, {}, expected_type=dict)
                    pb = coerce_str_dict(parsed_prev.get("currency_bias")).get(currency, "neutral")
                    history.append(pb)

                if len(history) >= 2:
                    if bias != "neutral" and history[0] != "neutral" and bias != history[0] and bias == history[1]:
                        flip_flop_warnings.append(
                            f"{currency} flip-flop detected: {history[1]} -> {history[0]} -> {bias}"
                        )

                streak = 1
                for prev in recent_briefs[1:]:
                    if not prev.structured_json:
                        break
                    parsed_prev = safe_json_loads(prev.structured_json, None, expected_type=dict)
                    if parsed_prev is None:
                        break
                    prev_bias = coerce_str_dict(parsed_prev.get("currency_bias")).get(currency)
                    if prev_bias == bias:
                        streak += 1
                    else:
                        break
                if streak >= 4:
                    streak_warnings.append(f"{currency}={bias} unchanged for {streak} consecutive briefs")

            alerts = []
            if streak_warnings:
                alerts.extend(streak_warnings)
            if flip_flop_warnings:
                alerts.extend(
                    [
                        f"[FLIP-FLOP WARNING] {w} — Rapidly reversing directional bias cycle-to-cycle without fresh macroeconomic catalysts risks whipsaw losses. Provide robust institutional justification or maintain a NEUTRAL stance."
                        for w in flip_flop_warnings
                    ]
                )

            if alerts:
                key = f"anchoring_streak_alert_{clock.now().strftime('%Y%m%d_%H')}"
                await store.upsert_system_config(key, json.dumps(alerts), tx=self.session, commit=True)
        except Exception as e:
            try:
                await store.rollback_tx(tx=self.session)
            except Exception as rollback_exc:
                logger.debug("Rollback failed during anti-anchoring check cleanup: %s", rollback_exc)
            logger.debug(f"Anti-anchoring streak check failed (non-fatal): {e}")

        return {
            "status": "saved",
            "brief_id": saved_brief_id,
            "valid_until": valid_until.isoformat(),
        }


FundamentalBriefMixin = FundamentalBriefComponent
