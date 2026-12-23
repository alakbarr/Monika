# ==============================================================================
# File: analysis/stages/per_asset/specialist_pipeline.py
# ==============================================================================

import asyncio
import json
import logging
from typing import Any, Optional

import monika.core.primitives.clock as clock


def _get_clock():
    return clock


from monika.application.analysis.stages.per_asset.context_builder import (
    SPECIALIST_PROMPTS,
    _render_specialist_prompt,
)
from monika.application.analysis.stages.per_asset.specialist_helpers import (
    compute_specialist_consensus_summary,
)
from monika.core.primitives.decision_primitives import (
    Noul,
    Score,
    extract_binary_prob,
    is_score_uncertain,
    normalize_decisions_questions,
    safe_finite_float,
)
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.runtime_ports import (
    clamp_thinking_budget_to_answer_room,
    extract_and_parse_json,
    get_adaptive_thinking_allocator_cls,
    get_client_for_task,
    resolve_native_decision_client,
)

logger = logging.getLogger("TradingAgent.PerAsset.SpecialistPipeline")

from monika.application.analysis.stages.per_asset.specialist_helpers import (
    SENTIMENT_CONTRARIAN_DISCIPLINE,
    _SpecialistPipelineHelpersComponent,
)


class SpecialistPipelineComponent(_SpecialistPipelineHelpersComponent):
    """Mixin encapsulating the Stage 2 specialist debate pipeline."""

    async def _pretriage_untradeable_wait(
        self,
        symbol: str,
        raw_bundle_data: dict,
    ) -> Optional[tuple[str, dict, dict, dict]]:
        """Impl #12: Skip specialist panel cleanly on unmistakable dead chop/blackout with 0% false drops."""
        trading_cfg = self.settings.get("trading") if isinstance(self.settings, dict) else None
        if isinstance(trading_cfg, dict) and trading_cfg.get("specialist_decision_pretriage_enabled") is False:
            return None
        dec_client = resolve_native_decision_client(
            settings=self.settings if isinstance(self.settings, dict) else None,
            gateway_role="stage2_prescreen",
            task_role="stage2_prescreen",
        )
        if dec_client is None:
            return None
        questions = normalize_decisions_questions(
            {
                "clearly_untradeable_wait": Noul(
                    instructions=(
                        f"Is {symbol} unmistakably UNTRADEABLE right now (must output WAIT regardless of technicals) "
                        "due to dead sideways chop (ADX < 14 with zero triggers), toxic spread >= 2.5x or VPIN >= 0.80, "
                        "imminent Tier-1 blackout (<= 30 min), weekend freeze, or exhausted priced-in extreme (>= 9 with zero triggers)?"
                    ),
                    criteria={
                        "true": "Unmistakable structural deadlock (ADX<14 chop with no triggers, spread>=2.5x, VPIN>=0.80, Tier-1 <=30m blackout, or exhausted>=9 with no triggers).",
                        "false": "Tradeable or ambiguous setup with valid volatility, acceptable spread, or active directional/pullback triggers.",
                    },
                ),
                "setup_potential": Score(
                    instructions=f"Immediate tradable setup potential for {symbol} (0=untradeable wait, 3=high-conviction catalyst/setup).",
                    criteria=[
                        "0: Clearly untradeable / dead chop / blackout -> SKIP_SPECIALISTS",
                        "1: Weak/unconfirmed noise",
                        "2: Tradeable setup warranting specialist debate",
                        "3: Clean institutional confluence setup",
                    ],
                ),
            },
            allow_indeterminate=True,
        )
        pre_snap = raw_bundle_data.get("pretriage_snapshot") if isinstance(raw_bundle_data, dict) else None
        if isinstance(pre_snap, dict):
            telemetry_snapshot = {
                "adx": pre_snap.get("adx_h4") if pre_snap.get("adx_h4") is not None else raw_bundle_data.get("adx"),
                "spread_ratio": pre_snap.get("spread_ratio"),
                "vpin": pre_snap.get("vpin"),
                "minutes_to_tier1_event": pre_snap.get("minutes_to_tier1_event"),
                "priced_in_score": pre_snap.get("priced_in_score"),
                "regime": pre_snap.get("regime_h4"),
                "triggers_detected": pre_snap.get("triggers_detected"),
                "weekend_freeze": pre_snap.get("weekend_freeze"),
                "macro_regime": pre_snap.get("macro_regime"),
                "orderbook_imbalance": pre_snap.get("orderbook_imbalance"),
                "cvd": pre_snap.get("cvd"),
                "kyle_lambda": pre_snap.get("kyle_lambda"),
                "amihud_illiquidity": pre_snap.get("amihud_illiquidity"),
                "roll_spread": pre_snap.get("roll_spread"),
                "order_flow_mode": pre_snap.get("order_flow_mode"),
            }
        else:
            telemetry_snapshot = {
                k: raw_bundle_data.get(k)
                for k in (
                    "adx",
                    "spread_ratio",
                    "vpin",
                    "minutes_to_tier1_event",
                    "priced_in_score",
                    "regime",
                    "triggers_detected",
                    "weekend_freeze",
                    "macro_regime",
                )
                if isinstance(raw_bundle_data, dict) and k in raw_bundle_data
            }
        state = {
            "symbol": symbol,
            "telemetry_snapshot": {k: v for k, v in telemetry_snapshot.items() if v is not None},
        }
        try:
            async with asyncio.timeout(8.0):
                res = await dec_client.classify_json(
                    prompt="",
                    state=state,
                    decision_questions=questions,
                    task_role="stage2_prescreen",
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[SpecialistPreTriage] Bypassed fail-open to full debate (%s): %s", symbol, exc)
            return None
        if not isinstance(res, dict) or not res:
            return None
        p_wait = extract_binary_prob(res, "clearly_untradeable_wait")
        pot = safe_finite_float(res.get("setup_potential"))
        uncertain = is_score_uncertain(res, "setup_potential", min_spread_confidence=0.45)
        if p_wait is not None and p_wait >= 0.85 and pot is not None and pot <= 1.0 and not uncertain:
            logger.info(
                "[SpecialistPreTriage] %s short-circuited cleanly as WAIT (p_wait=%.2f, potential=%.1f)",
                symbol,
                p_wait,
                pot,
            )
            return (
                "",
                {"technical": "neutral", "sentiment": "neutral", "macro": "neutral"},
                {"technical": "low", "sentiment": "low", "macro": "low"},
                {"technical": 0.5, "sentiment": 0.5, "macro": 0.5},
            )
        return None

    async def _execute_specialist_debate_pipeline(
        self,
        session: Any,
        symbol: str,
        raw_bundle_data: dict,
    ) -> tuple[str, dict, dict, dict]:
        """Mengeksekusi analisis spesialis (teknikal, sentimen, makro) dan menyusun sintesis adjudikasi."""
        pre_skip = await self._pretriage_untradeable_wait(symbol, raw_bundle_data)
        if pre_skip is not None:
            return pre_skip
        specialist_biases: dict[str, str] = {}
        specialist_confidence: dict[str, str] = {}
        specialist_trust: dict[str, float] = {}
        extra_context_str = ""

        try:
            tech_client = get_client_for_task("specialist_technical", self.settings)
            sent_client = get_client_for_task("specialist_sentiment", self.settings)
            macro_client = get_client_for_task("specialist_macro", self.settings)

            alloc_cls = get_adaptive_thinking_allocator_cls()

            # Configure domain specialist reasoning tokens and tag symbol for context isolation
            for role_name, sc in (
                ("specialist_technical", tech_client),
                ("specialist_sentiment", sent_client),
                ("specialist_macro", macro_client),
            ):
                if sc:
                    sc.symbol = symbol
                    sc_thinking = getattr(sc, "thinking_level", None)
                    if sc_thinking and str(sc_thinking).lower() not in ("none", "off") and alloc_cls is not None:
                        target_budget = alloc_cls.get_thinking_budget_for_task(
                            role_name,
                            symbol=symbol,
                            context=raw_bundle_data if isinstance(raw_bundle_data, dict) else None,
                        )
                        raw_sc_max = getattr(sc, "max_tokens", None)
                        if isinstance(raw_sc_max, int) and not isinstance(raw_sc_max, bool) and raw_sc_max > 0:
                            target_budget = clamp_thinking_budget_to_answer_room(
                                target_budget,
                                raw_sc_max,
                                min_answer_tokens=2048,
                            )
                        if hasattr(sc, "set_thinking_budget"):
                            sc.set_thinking_budget(target_budget)
                        elif hasattr(sc, "thinking_budget"):
                            sc.thinking_budget = target_budget

            # SOTA Memory Link: Ensure active structural macro events are present for domain specialists
            if isinstance(raw_bundle_data, dict) and "market_chronicle" not in raw_bundle_data:
                try:
                    from monika.application.analysis.memory.chronicle_writer import ChronicleWriter

                    c_bullets = await ChronicleWriter(self.settings).get_condensed_chronicle_bullets(
                        session, symbol=symbol, limit=3
                    )
                    if c_bullets:
                        raw_bundle_data["market_chronicle"] = c_bullets
                except Exception as exc:
                    logger.debug("SpecialistPipeline chronicle bullets preload skipped: %s", exc)

            data_port = get_analysis_data_port(session)
            if isinstance(raw_bundle_data, dict) and "user_market_intel" not in raw_bundle_data:
                try:
                    now_intel = _get_clock().now()
                    intel_rows = (
                        await data_port.get_active_user_market_intel(now_intel) if data_port is not None else []
                    )
                    rel_bullets = []
                    sym_clean = symbol.upper().replace("/", "")
                    for r in intel_rows:
                        aff = [s.upper().replace("/", "") for s in r.get("affected_symbols_list", [])]
                        if not aff or "ALL" in aff or sym_clean in aff:
                            rel_bullets.append(
                                f"[{str(r.get('intel_type', '')).upper()} - {r.get('directive', '')}]: {r.get('title', '')} — {r.get('summary', '')}"
                            )
                    if rel_bullets:
                        raw_bundle_data["user_market_intel"] = rel_bullets
                except Exception as exc:
                    logger.debug("SpecialistPipeline user market intel preload skipped: %s", exc)

            tech_data_view = self._build_structured_specialist_view(raw_bundle_data, "technical")
            sent_data_view = self._build_structured_specialist_view(raw_bundle_data, "sentiment")
            macro_data_view = self._build_structured_specialist_view(raw_bundle_data, "macro")

            from monika.application.protocol.context_coherence import get_base_quote_tags

            currencies = get_base_quote_tags(symbol).split(",")
            base_currency = currencies[0].strip() if currencies else "USD"
            quote_currency = currencies[1].strip() if len(currencies) > 1 else "USD"

            SPECIALIST_RESPONSE_SCHEMA_EXTENDED = {
                "type": "object",
                "properties": {
                    "directional_bias": {"type": "string", "enum": ["BULLISH", "BEARISH", "NEUTRAL"]},
                    "confidence": {"type": "string", "enum": ["HIGH", "MEDIUM", "LOW"]},
                    "invalidation_condition": {"type": "string"},
                    "key_evidence": {"type": "array", "items": {"type": "string"}},
                    "recommended_entry_zone": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "price_high": {"type": "number"},
                            "price_low": {"type": "number"},
                            "direction": {"type": "string"},
                            "score_rationale": {"type": "string"},
                        },
                    },
                    "nearest_entry_zone": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "price_high": {"type": "number"},
                            "price_low": {"type": "number"},
                            "direction": {"type": "string"},
                        },
                    },
                    "structural_sl": {
                        "type": "object",
                        "properties": {"price": {"type": "number"}, "basis": {"type": "string"}},
                    },
                    "cot_net_position": {
                        "type": "object",
                        "properties": {
                            "value": {"type": "number"},
                            "bias": {"type": "string"},
                            "is_extreme": {"type": "boolean"},
                        },
                    },
                    "retail_positioning": {
                        "type": "object",
                        "properties": {"long_pct": {"type": "number"}, "contrarian_signal": {"type": "string"}},
                    },
                    "base_currency_bias": {"type": "string"},
                    "quote_currency_bias": {"type": "string"},
                    "dxy_alignment": {"type": "string"},
                    "priced_in_risk": {"type": "string"},
                    "analysis": {
                        "type": "string",
                        "description": "Concise dense analytical summary (<= 300 words). Always output directional_bias, confidence, invalidation_condition, and key_evidence before this field.",
                    },
                },
                "propertyOrdering": [
                    "directional_bias",
                    "confidence",
                    "invalidation_condition",
                    "key_evidence",
                    "recommended_entry_zone",
                    "nearest_entry_zone",
                    "structural_sl",
                    "cot_net_position",
                    "retail_positioning",
                    "base_currency_bias",
                    "quote_currency_bias",
                    "dxy_alignment",
                    "priced_in_risk",
                    "analysis",
                ],
                "required": ["directional_bias", "confidence", "invalidation_condition", "key_evidence", "analysis"],
            }

            async def run_specialist_with_schema(client, role_desc, data_view, *, spec_task_role: str = ""):
                from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
                from monika.core.config.role_profiles import ROLE_CAPABILITY_PROFILES, resolve_canonical_task_role

                target_header = f"[TARGET ASSET]: {symbol} (Base: {base_currency}, Quote: {quote_currency})\n\n"
                telegraphic_specialist_directive = (
                    "\n[TELEGRAPHIC MANDATE]: Think strictly in dense analytical bullet points. "
                    "Output valid JSON strictly matching the schema. Populate directional_bias, confidence, invalidation_condition, and key_evidence first, "
                    "and keep analysis concise (<= 300 words) anchored by exact prices, levels, and indicators. "
                    "Zero conversational pleasantries, zero fluff."
                )
                client_role = getattr(client, "role", None)
                client_task_role = getattr(client, "task_role", None)
                role_candidate = (
                    spec_task_role
                    or (client_role if isinstance(client_role, str) else "")
                    or (client_task_role if isinstance(client_task_role, str) else "")
                    or "specialist_technical"
                )
                resolved_spec_role = resolve_canonical_task_role(role_candidate, warn=False)
                if resolved_spec_role not in ROLE_CAPABILITY_PROFILES:
                    resolved_spec_role = "specialist_technical"
                anchored_sys = PromptCompiler.compile_role_system_prompt(
                    f"{role_desc}{telegraphic_specialist_directive}",
                    task_role=resolved_spec_role,
                    client=client,
                    settings=self.settings,
                    domain_profile="trading",
                )
                raw_tok = getattr(client, "max_tokens", None)
                # Specialist JSON schema output typically requires <= 4096 tokens (target 500-600 words);
                # cap ceiling to 8192 to allow ample room while preventing 32k runaway degradation.
                call_max_tokens = min(int(raw_tok), 8192) if isinstance(raw_tok, (int, float)) and raw_tok > 0 else 8192
                result_str = await client.generate_content(
                    system_prompt=anchored_sys,
                    user_message=target_header + data_view,
                    response_schema=SPECIALIST_RESPONSE_SCHEMA_EXTENDED,
                    max_tokens=call_max_tokens,
                    task_role=resolved_spec_role,
                )
                try:
                    if isinstance(result_str, str) and len(result_str) > 20000:
                        result = await asyncio.to_thread(extract_and_parse_json, result_str)
                    else:
                        result = extract_and_parse_json(result_str) if isinstance(result_str, str) else result_str
                    if not result and isinstance(result_str, str):
                        try:
                            result = json.loads(result_str)
                        except Exception:
                            result = None
                    return result or {
                        "directional_bias": "UNAVAILABLE",
                        "confidence": "LOW",
                        "status": "FAILED",
                        "key_evidence": [],
                        "invalidation_condition": "N/A",
                        "analysis": "No analysis generated",
                    }
                except Exception as e:
                    return {
                        "directional_bias": "UNAVAILABLE",
                        "confidence": "LOW",
                        "status": "FAILED",
                        "key_evidence": [],
                        "invalidation_condition": "N/A",
                        "analysis": f"JSON parse error: {e}",
                    }

            # ── H3: Isolated Subagent Execution ──
            async def run_specialist_isolated(role, client, prompt, data_view):
                cfg_turn = float(
                    ((getattr(self, "settings", None) or {}).get("llm", {}) or {}).get(
                        "per_turn_timeout_seconds", 360.0
                    )
                    or 360.0
                )
                specialist_timeout = max(cfg_turn, 360.0)
                thinking_lvl = getattr(client, "thinking_level", None)
                thinking_budget = getattr(client, "thinking_budget", None)
                caps = getattr(client, "capabilities", None)
                supports_native_thinking = getattr(caps, "supports_native_thinking", False)
                if (
                    (thinking_lvl and str(thinking_lvl).lower() not in ("none", "off", ""))
                    or (thinking_budget and thinking_budget > 0)
                    or supports_native_thinking
                ):
                    specialist_timeout = max(cfg_turn + 120.0, 600.0)

                try:
                    return await asyncio.wait_for(
                        run_specialist_with_schema(
                            client,
                            prompt,
                            data_view,
                            spec_task_role=f"specialist_{role}",
                        ),
                        timeout=specialist_timeout,
                    )
                except asyncio.TimeoutError:
                    logger.error(f"[{symbol}] Specialist {role} timed out after {specialist_timeout:.0f}s")
                    return {
                        "directional_bias": "UNAVAILABLE",
                        "confidence": "LOW",
                        "status": "TIMEOUT",
                        "key_evidence": [],
                        "invalidation_condition": "N/A",
                        "analysis": "Specialist timed out",
                    }
                except Exception as e:
                    logger.error(f"[{symbol}] Specialist {role} raised error: {e}")
                    return {
                        "directional_bias": "UNAVAILABLE",
                        "confidence": "LOW",
                        "status": "FAILED",
                        "key_evidence": [],
                        "invalidation_condition": "N/A",
                        "analysis": str(e),
                    }

            tech_prompt = _render_specialist_prompt(
                SPECIALIST_PROMPTS["technical"], symbol, base_currency, quote_currency
            )
            risk_cfg = ((self.settings or {}).get("trading") or {}).get("risk") or {}
            min_rr_raw = risk_cfg.get("min_rr_ratio", 1.5) if isinstance(risk_cfg, dict) else 1.5
            min_rr_val = (
                float(min_rr_raw)
                if isinstance(min_rr_raw, (int, float, str)) and not isinstance(min_rr_raw, bool)
                else 1.5
            )
            rr_target_phrase = f"Ensure minimum {min_rr_val:.2f}:1 Reward-to-Risk"
            if "Ensure minimum 2:1 Reward-to-Risk" in tech_prompt:
                tech_prompt = tech_prompt.replace("Ensure minimum 2:1 Reward-to-Risk", rr_target_phrase)
            if "Ensure minimum 1.50:1 Reward-to-Risk" in tech_prompt:
                tech_prompt = tech_prompt.replace("Ensure minimum 1.50:1 Reward-to-Risk", rr_target_phrase)
            sent_prompt = _render_specialist_prompt(
                SPECIALIST_PROMPTS["sentiment"], symbol, base_currency, quote_currency
            )
            if "Contrarian Positioning & Crowd Exhaustion Specialist" not in sent_prompt:
                sent_prompt = sent_prompt + SENTIMENT_CONTRARIAN_DISCIPLINE
            macro_prompt = _render_specialist_prompt(SPECIALIST_PROMPTS["macro"], symbol, base_currency, quote_currency)

            tech_res, sent_res, macro_res = await asyncio.gather(
                run_specialist_isolated("technical", tech_client, tech_prompt, tech_data_view),
                run_specialist_isolated("sentiment", sent_client, sent_prompt, sent_data_view),
                run_specialist_isolated("macro", macro_client, macro_prompt, macro_data_view),
                return_exceptions=True,
            )

            for name, res in (("technical", tech_res), ("sentiment", sent_res), ("macro", macro_res)):
                if isinstance(res, BaseException):
                    logger.error(f"[{symbol}] Specialist {name} failed: {res}")

            tech_res = (
                tech_res
                if not isinstance(tech_res, BaseException)
                else {"directional_bias": "UNAVAILABLE", "confidence": "LOW", "status": "FAILED"}
            )
            sent_res = (
                sent_res
                if not isinstance(sent_res, BaseException)
                else {"directional_bias": "UNAVAILABLE", "confidence": "LOW", "status": "FAILED"}
            )
            macro_res = (
                macro_res
                if not isinstance(macro_res, BaseException)
                else {"directional_bias": "UNAVAILABLE", "confidence": "LOW", "status": "FAILED"}
            )

            # Harmonize recommended_entry_zone and nearest_entry_zone
            if isinstance(tech_res, dict):
                if "recommended_entry_zone" in tech_res and "nearest_entry_zone" not in tech_res:
                    tech_res["nearest_entry_zone"] = tech_res["recommended_entry_zone"]
                elif "nearest_entry_zone" in tech_res and "recommended_entry_zone" not in tech_res:
                    tech_res["recommended_entry_zone"] = tech_res["nearest_entry_zone"]

            for name, report in [("technical", tech_res), ("sentiment", sent_res), ("macro", macro_res)]:
                if isinstance(report, dict) and "directional_bias" in report:
                    bias = str(report["directional_bias"]).lower()
                    if bias in ("bullish", "bearish"):
                        specialist_biases[name] = bias
                    elif bias == "unavailable":
                        specialist_biases[name] = "unavailable"
                    else:
                        specialist_biases[name] = "mixed/neutral"
                    specialist_confidence[name] = str(report.get("confidence", "LOW")).lower()
                else:
                    specialist_biases[name] = "unavailable"
                    specialist_confidence[name] = "low"

            CONFIDENCE_LEVEL_WEIGHT = {"high": 1.0, "medium": 0.6, "low": 0.3}
            specialist_trust = await self._get_specialist_trust_weights(session)

            def _weight(n):
                return CONFIDENCE_LEVEL_WEIGHT.get(specialist_confidence.get(n, "low"), 0.3) * specialist_trust.get(
                    n, 1.0
                )

            weighted_bullish = sum(_weight(n) for n in specialist_biases if specialist_biases[n] == "bullish")
            weighted_bearish = sum(_weight(n) for n in specialist_biases if specialist_biases[n] == "bearish")
            distinct_biases = set(v for v in specialist_biases.values() if v in ("bullish", "bearish"))
            significant_disagreement = len(distinct_biases) >= 2 and weighted_bullish >= 0.6 and weighted_bearish >= 0.6
            if significant_disagreement and not _get_clock().is_simulated():
                try:
                    key = f"specialist_disagreement_{symbol}"
                    now_iso = _get_clock().now().isoformat()
                    val = json.dumps({"biases": specialist_biases, "flagged_at": now_iso, "timestamp": now_iso})
                    if data_port is not None:
                        await data_port.set_system_config(key, val)
                except Exception as e:
                    logger.debug(f"Failed to persist specialist disagreement flag: {e}")

            consensus_summary = compute_specialist_consensus_summary(specialist_biases)
            if not _get_clock().is_simulated():
                try:
                    biases_payload = json.dumps(
                        {
                            "biases": specialist_biases,
                            "confidence": specialist_confidence,
                            "synergy_state": consensus_summary["synergy_state"],
                            "consensus": consensus_summary["consensus"],
                            "unanimous_agreement": consensus_summary["unanimous_agreement"],
                            "majority_agreement": consensus_summary["majority_agreement"],
                            "trust_weights_used": {
                                k: round(specialist_trust.get(k, 1.0), 3) for k in specialist_biases
                            },
                            "computed_at": _get_clock().now().isoformat(),
                        }
                    )
                    _biases_key = f"pending_specialist_biases_{symbol}"
                    if data_port is not None:
                        await data_port.set_system_config(_biases_key, biases_payload)
                except Exception as e:
                    logger.debug(f"[{symbol}] Failed to persist specialist biases for trust tracking: {e}")

            # Specialist Distillation Contract: compact reports to prevent context bloat

            from monika.application.analysis.stages.per_asset.specialist_synthesis import (
                synthesize_specialist_reports,
            )

            extra_context_str = await synthesize_specialist_reports(
                self,
                session=session,
                symbol=symbol,
                raw_bundle_data=raw_bundle_data,
                tech_res=tech_res,
                sent_res=sent_res,
                macro_res=macro_res,
                specialist_biases=specialist_biases,
                specialist_trust=specialist_trust,
                consensus_summary=consensus_summary,
                extra_context_str=extra_context_str,
            )
            from monika.application.services.agent_room_service import AgentRoomService

            await AgentRoomService.emit_domain_report_safe(
                group_id="asset_analyst",
                agent_role="stage2_per_asset_primary",
                title=f"Specialist Synthesis {symbol}",
                summary=f"consensus={consensus_summary.get('consensus')} synergy={consensus_summary.get('synergy_state')}",
                payload={"biases": specialist_biases, "synergy": consensus_summary.get("synergy_state")},
                status="completed",
                symbol=symbol,
            )

        except Exception as e:
            logger.error(f"Specialist decomposition failed, falling back to monolithic: {e}")

        return extra_context_str, specialist_biases, specialist_confidence, specialist_trust


class SpecialistPipeline(SpecialistPipelineComponent):
    """Component for specialist debate pipeline orchestration via composition (H-1)."""

    def __init__(self, settings: Optional[dict] = None, runner: Optional[Any] = None):
        self.settings = settings or {}
        self.runner = runner


SpecialistPipelineMixin = SpecialistPipelineComponent
