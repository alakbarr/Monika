import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.core.paths import resolve_config_path
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.runtime_ports import (
    extract_and_parse_json,
    generate_gemini_embedding,
    get_client_for_task,
    get_trading_event_store,
    pad_system_prompt_to_threshold,
)

logger = logging.getLogger("TradingAgent.TradeReflector")

TRADE_REFLECTION_BASE_SYSTEM_PROMPT = (
    "You are an institutional trading post-mortem forensic analyst. Your mission is objective root-cause identification.\n"
    "MANDATORY INSTRUCTIONS:\n"
    "1. TAXONOMY DISCIPLINE: Use ONLY tags from the provided enum `LESSON_TAG_TAXONOMY`.\n"
    "2. ANTI-PLATITUDE CONSTRAINT: Generic platitudes ('be more careful', 'stick to the plan', 'market was choppy') are strictly prohibited. Every lesson must isolate a specific structural, timing, or macro cause (e.g. 'Entered before H4 FVG mitigation', 'Ignored DXY bullish impulse into resistance').\n"
    "3. FORENSIC ADJUDICATION: If `adversarial_check_verdict` is present in enrichment data, evaluate whether its adversarial warning was accurate or false alarm, and document this inside `alpha_lesson`.\n"
    "4. SEPARATION OF PROCESS VS OUTCOME: A losing trade can have a sound process, and a winning trade can be bad process (lucky).\n"
    "   - For EXECUTED trades: 'good_outcome' means the trade was profitable; 'bad_outcome' means the trade was a loss.\n"
    "   - For PAPER WHAT-IFs and BLOCKED/WAIT proposals: 'good_outcome' means the hypothetical trade setup hit TP or was profitable; 'bad_outcome' means the hypothetical setup hit SL or was a loss. (Evaluate the technical validity of the setup itself for 'outcome', and evaluate the decision to enter vs filter/block it for 'process'.)\n"
    "   - Classify `outcome_process_classification` strictly aligned with trade profitability:\n"
    "     * If profitable -> 'good_process_good_outcome' or 'bad_process_good_outcome_lucky'.\n"
    "     * If loss -> 'good_process_bad_outcome' or 'bad_process_bad_outcome'."
)

TRADE_REFLECTION_SYSTEM_PROMPT = pad_system_prompt_to_threshold(
    TRADE_REFLECTION_BASE_SYSTEM_PROMPT,
    task_role="trade_reflection",
    force=True,
)

LESSON_TAG_TAXONOMY = [
    "sl_too_tight",
    "sl_too_wide",
    "premature_entry",
    "late_entry",
    "news_spike_sl_hit",
    "spread_widening_sl_hit",
    "tp_too_greedy",
    "tp_too_conservative",
    "counter_trend_entry",
    "chased_price",
    "ignored_priced_in_risk",
    "correct_macro_wrong_timing",
    "correct_timing_wrong_macro",
    "regime_misread",
    "well_executed_setup",
    "correlation_overexposure",
]

REFLECTION_SCHEMA = {
    "type": "object",
    "properties": {
        "process_was_sound": {
            "type": "boolean",
            "description": (
                "TRUE if the original decision was logical based on information available AT THAT TIME, "
                "REGARDLESS of the final outcome. FALSE if the decision was process-flawed (e.g. "
                "confluence was actually weak, ignored evident red flags)."
            ),
        },
        "macro_thesis_correct": {
            "type": "boolean",
            "description": "True if core macro thesis proved correct, regardless of trade result",
        },
        "synthesis_adjudication_sound": {
            "type": "boolean",
            "description": (
                "TRUE if final synthesis (specialist conflict adjudication, trust_weight assignment, "
                "debate judge decision) was logical based on specialist reports available AT THAT TIME -- "
                "separate from whether the raw underlying data was accurate."
            ),
        },
        "outcome_process_classification": {
            "type": "string",
            "enum": [
                "good_process_good_outcome",
                "good_process_bad_outcome",
                "bad_process_good_outcome_lucky",
                "bad_process_bad_outcome",
            ],
            "description": (
                "Matrix of process quality vs factual trade outcome. "
                "Must strictly match the factual outcome: if trade/what-if was profitable, outcome MUST be '*_good_outcome' "
                "('good_process_good_outcome' or 'bad_process_good_outcome_lucky'). If trade/what-if was a loss, "
                "outcome MUST be '*_bad_outcome' ('good_process_bad_outcome' or 'bad_process_bad_outcome')."
            ),
        },
        "reflection_text": {"type": "string"},
        "specific_lesson": {"type": "string"},
        "next_trade_adjustment": {"type": "string"},
        "alpha_lesson": {"type": "string"},
        "lesson_tags": {"type": "array", "items": {"type": "string", "enum": LESSON_TAG_TAXONOMY}},
    },
    "required": [
        "reflection_text",
        "lesson_tags",
        "specific_lesson",
        "next_trade_adjustment",
        "process_was_sound",
        "outcome_process_classification",
        "macro_thesis_correct",
        "synthesis_adjudication_sound",
    ],
}


class TradeReflector:
    def __init__(self, settings: Optional[dict] = None, llm_client: Optional[Any] = None):
        if settings is None:
            import yaml

            try:
                cfg_path = resolve_config_path("settings.yaml")
                with open(cfg_path, "r", encoding="utf-8") as f:
                    settings = yaml.safe_load(f)
            except Exception:
                settings = {}
        self.settings: dict = settings or {}
        self.llm_client = llm_client

    async def _fetch_enrichment_context(self, session, reflection) -> dict:
        """Kumpulkan konteks kaya: AssetAnalysis asli + temuan trade_autopsy."""
        enrichment = {}
        ana_port = get_analysis_data_port(session)
        macro_port = get_macro_data_port(session)
        try:
            ana = (
                await ana_port.get_analysis_by_id(reflection.analysis_id)
                if (ana_port is not None and getattr(reflection, "analysis_id", None) is not None)
                else None
            )
            if ana:
                enrichment["confluence_score"] = ana.get("confluence_score")
                cf_json = ana.get("confluence_factors_json")
                enrichment["confluence_factors"] = json.loads(cf_json) if cf_json else []
                try:
                    sb_json = ana.get("specialist_biases_json")
                    if sb_json:
                        enrichment["specialist_biases"] = json.loads(sb_json)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
                enrichment["priced_in_score"] = ana.get("priced_in_score")
                enrichment["entry_zone"] = ana.get("entry_zone")
                enrichment["stop_loss"] = ana.get("stop_loss")
                enrichment["take_profit"] = ana.get("take_profit")
                enrichment["invalidation"] = ana.get("invalidation")
                enrichment["debate_verdict"] = ana.get("debate_verdict")
                if ana.get("debate_bull_thesis"):
                    enrichment["debate_bull_thesis"] = str(ana["debate_bull_thesis"])[:500]
                if ana.get("debate_bear_dissent"):
                    enrichment["debate_bear_dissent"] = str(ana["debate_bear_dissent"])[:500]
                if ana.get("risk_multiplier") is not None:
                    enrichment["risk_multiplier_applied"] = ana.get("risk_multiplier")
        except Exception as e:
            logger.debug(f"AssetAnalysis enrichment fetch failed: {e}")

        try:
            position_id = getattr(reflection, "position_id", None)
            if position_id and ana_port is not None:
                key = f"autopsy_{reflection.symbol}_{position_id}"
                cfg_val = await ana_port.get_system_config(key)
                if cfg_val:
                    autopsy_data = json.loads(cfg_val)
                    enrichment["autopsy_patterns"] = autopsy_data.get("patterns", [])
        except Exception as e:
            logger.debug(f"Autopsy fetch failed: {e}")

        try:
            if ana_port is not None and getattr(reflection, "analysis_id", None) is not None:
                adv_key = f"adversarial_outcome_{reflection.analysis_id}"
                adv_val = await ana_port.get_system_config(adv_key)
                if adv_val:
                    adv_data = json.loads(adv_val)
                    enrichment["adversarial_check_verdict"] = {
                        "hard_block": adv_data.get("hard_block"),
                        "recommend_block": adv_data.get("recommend_block"),
                        "quality": adv_data.get("quality"),
                    }
        except Exception as e:
            logger.debug(f"Adversarial verdict fetch for reflection failed (non-fatal): {e}")

        try:
            vix_row = await macro_port.get_latest_vix() if macro_port is not None else None
            if vix_row and isinstance(vix_row.get("close"), (int, float)):
                enrichment["vix_close"] = float(vix_row["close"])
        except Exception as e:
            logger.debug(f"VIX context fetch for reflection failed: {e}")

        return enrichment

    def _verify_reflection_quality(self, data: Any, was_profitable: Optional[bool]) -> tuple[bool, str]:
        """
        Self-Critique Audit Gate for Reflection.
        Verifies that lessons are actionable, non-platitude, and factually aligned with trade outcome.
        """
        if not isinstance(data, dict):
            return False, "Response was not a valid dictionary structure."

        specific = str(data.get("specific_lesson", "")).strip().lower()
        if len(specific) < 20:
            return False, "specific_lesson is too terse (<20 characters); provide concrete technical context."

        PLATITUDES = [
            "be more careful",
            "follow the plan",
            "bad luck",
            "market was volatile",
            "do better next time",
            "stick to rules",
            "risk management is important",
            "sometimes market wins",
            "just noise",
        ]
        for plat in PLATITUDES:
            if plat in specific:
                return False, f"specific_lesson contains generic platitude '{plat}'. Must state exact technical rule."

        tags = data.get("lesson_tags", [])
        if not tags or not isinstance(tags, list):
            return False, "lesson_tags cannot be empty."

        invalid_tags = [t for t in tags if t not in LESSON_TAG_TAXONOMY]
        if invalid_tags:
            return False, f"lesson_tags contains invalid tags: {invalid_tags}. Use only LESSON_TAG_TAXONOMY."

        outcome_cls = data.get("outcome_process_classification")
        if was_profitable is True and outcome_cls in ("good_process_bad_outcome", "bad_process_bad_outcome"):
            return (
                False,
                f"Outcome conflict: trade was profitable but classified as '{outcome_cls}'. "
                "Must be 'good_process_good_outcome' or 'bad_process_good_outcome_lucky'.",
            )
        if was_profitable is False and outcome_cls in ("good_process_good_outcome", "bad_process_good_outcome_lucky"):
            return (
                False,
                f"Outcome conflict: trade was a loss but classified as '{outcome_cls}'. "
                "Must be 'good_process_bad_outcome' or 'bad_process_bad_outcome'.",
            )

        return True, ""

    def _parse_reflection_payload(self, resp: Any) -> Optional[dict]:
        """Safely extract and parse JSON reflection dictionary from LLM response."""
        if isinstance(resp, dict):
            return resp
        if not resp or not isinstance(resp, str) or not resp.strip():
            return None
        # extract_and_parse_json imported from domain.ports.runtime_ports

        parsed = extract_and_parse_json(resp)
        if isinstance(parsed, dict):
            return parsed
        return None

    def _generate_deterministic_fallback(self, reflection, enrichment: dict) -> dict:
        """
        Generate a factual, structured reflection fallback when LLM output is unavailable or unparseable.
        Prevents reflections from stalling in pending state and guarantees audit-compliant metrics.
        """
        was_profit = bool(getattr(reflection, "was_profitable", False))
        symbol = str(getattr(reflection, "symbol", "UNKNOWN"))
        decision = str(getattr(reflection, "decision", "HOLD")).upper()
        pnl = float(getattr(reflection, "outcome_pnl_usd", 0.0) or 0.0)
        reason = str(getattr(reflection, "exit_reason", "") or ("take_profit" if was_profit else "stop_loss"))
        hours = float(getattr(reflection, "holding_hours", 0.0) or 0.0)
        alpha = getattr(reflection, "alpha_return", None)
        bench = getattr(reflection, "benchmark_name", None)
        is_whatif = bool(getattr(reflection, "is_paper_whatif", False))
        whatif_pips = getattr(reflection, "whatif_hypothetical_pnl_pips", None)
        whatif_reason = getattr(reflection, "whatif_reason", "") or "filter_blocked"

        alpha_str = f" Alpha vs {bench}: {alpha:.2f}%." if bench and alpha is not None else ""

        if is_whatif:
            pips_str = f" ({whatif_pips} pips)" if whatif_pips is not None else ""
            if was_profit:
                reflection_text = (
                    f"Paper what-if proposal {decision} on {symbol} was not executed ({whatif_reason}). "
                    f"Hypothetical setup proved profitable{pips_str} via {reason}.{alpha_str}"
                )
                specific_lesson = (
                    f"Hypothetical {decision} setup on {symbol} achieved profitable target via {reason}; "
                    "entry setup respected market structure."
                )
                lesson_tags = ["well_executed_setup"]
                next_adjustment = "Maintain disciplined confluence verification and take profit targets."
                process_was_sound = True
                outcome_cls = "good_process_good_outcome"
            else:
                reflection_text = (
                    f"Paper what-if proposal {decision} on {symbol} was not executed ({whatif_reason}). "
                    f"Hypothetical setup hit loss{pips_str} via {reason}.{alpha_str}"
                )
                specific_lesson = (
                    f"Hypothetical {decision} setup on {symbol} stopped out via {reason}; "
                    "re-evaluate invalidation level and entry timing."
                )
                lesson_tags = ["sl_too_tight"]
                next_adjustment = (
                    "Verify support/resistance buffer and avoid entering without clear structural confirmation."
                )
                process_was_sound = True
                outcome_cls = "good_process_bad_outcome"
        else:
            if was_profit:
                reflection_text = f"Trade {decision} on {symbol} closed with profit (${pnl:.2f}) via {reason} after {hours:.1f}h.{alpha_str}"
                specific_lesson = f"Trade {decision} on {symbol} achieved profitable target via {reason}; entry setup respected market structure."
                lesson_tags = ["well_executed_setup"]
                next_adjustment = "Maintain disciplined confluence verification and take profit targets."
                process_was_sound = True
                outcome_cls = "good_process_good_outcome"
            else:
                reflection_text = f"Trade {decision} on {symbol} closed with loss (${pnl:.2f}) via {reason} after {hours:.1f}h.{alpha_str}"
                specific_lesson = f"Trade {decision} on {symbol} stopped out via {reason}; re-evaluate invalidation level and entry timing."
                lesson_tags = ["sl_too_tight"]
                next_adjustment = (
                    "Verify support/resistance buffer and avoid entering without clear structural confirmation."
                )
                process_was_sound = False
                outcome_cls = "bad_process_bad_outcome"

        return {
            "reflection_text": reflection_text,
            "lesson_tags": lesson_tags,
            "specific_lesson": specific_lesson,
            "next_trade_adjustment": next_adjustment,
            "alpha_lesson": f"Outcome aligned with strategy execution.{alpha_str}",
            "process_was_sound": process_was_sound,
            "outcome_process_classification": outcome_cls,
            "macro_thesis_correct": was_profit,
            "synthesis_adjudication_sound": process_was_sound,
        }

    async def record_pending_reflection(
        self,
        session,
        analysis_id: int,
        symbol: str,
        decision: str,
        confidence: float,
        confluence_score: Optional[int],
        rationale: str,
        is_paper: bool = False,
        position_id: Optional[int] = None,
    ) -> Optional[int]:
        """
        Immediately append pending reflection at trade entry (I5).
        Decouples upfront decision capture from deferred post-mortem evaluation.
        """
        try:
            mem_port = get_memory_store_port(session)
            if mem_port is None:
                return None
            return await mem_port.create_decision_reflection(
                {
                    "analysis_id": analysis_id,
                    "symbol": symbol,
                    "decision": decision,
                    "confidence": confidence,
                    "confluence_score": confluence_score,
                    "rationale_summary": rationale,
                    "is_paper_whatif": is_paper,
                    "position_id": position_id,
                    "status": "pending",
                }
            )
        except Exception as e:
            logger.error(f"Failed to record pending reflection: {e}")
            return None

    async def deferred_evaluate_outcome(
        self,
        session,
        reflection_id: int,
        exit_price: float,
        exit_reason: str,
        pnl_usd: float,
        holding_hours: float,
        was_profitable: bool,
    ) -> None:
        """
        Update trade outcome metrics asynchronously when trade closes,
        then trigger reflective post-mortem analysis (I5).
        """
        mem_port = get_memory_store_port(session)
        reflection = await mem_port.get_reflection_by_id(reflection_id) if mem_port is not None else None
        if not reflection:
            logger.warning(f"Deferred reflection evaluation: reflection #{reflection_id} not found.")
            return

        if mem_port is not None:
            await mem_port.update_reflection(
                reflection_id,
                {
                    "outcome_pnl_usd": pnl_usd,
                    "exit_reason": exit_reason,
                    "holding_hours": holding_hours,
                    "was_profitable": was_profitable,
                },
                label="deferred_outcome_metrics",
            )

        # Now trigger the LLM post-mortem reflection
        await self.reflect_on_trade(session, reflection_id)

    async def reflect_on_trade(self, session, reflection_id: int):
        mem_port = get_memory_store_port(session)
        refl_dict = await mem_port.get_reflection_by_id(reflection_id) if mem_port is not None else None
        if not refl_dict:
            return
        reflection = SimpleNamespace(**refl_dict)

        enrichment = await self._fetch_enrichment_context(session, reflection)
        client = self.llm_client or get_client_for_task("trade_reflection", self.settings or {})

        alpha_text = (
            f"Alpha vs {reflection.benchmark_name}: {reflection.alpha_return:.2f}%"
            if reflection.benchmark_name and reflection.alpha_return is not None
            else "No Alpha data."
        )

        is_whatif = getattr(reflection, "is_paper_whatif", False)
        if is_whatif:
            outcome_label = "Profitable" if reflection.was_profitable else "Loss"
            pips_val = getattr(reflection, "whatif_hypothetical_pnl_pips", None)
            pips_str = f" ({pips_val} pips)" if pips_val is not None else ""
            outcome_str = f"Hypothetical Outcome: {outcome_label}{pips_str}"
            exit_reason = getattr(reflection, "exit_reason", None) or (
                "take_profit" if reflection.was_profitable else "stop_loss"
            )
            exit_str = f"Exit Reason: {exit_reason} (Paper What-If)"
            holding_str = "Holding: <=24h (Paper What-If)"
        else:
            outcome_str = (
                f"Outcome: {'Profitable' if reflection.was_profitable else 'Loss'} (${reflection.outcome_pnl_usd})"
            )
            exit_str = f"Exit Reason: {reflection.exit_reason}"
            holding_str = f"Holding: {reflection.holding_hours}h"

        user_msg = (
            f"Trade Rationale: {reflection.rationale_summary}\n"
            f"Decision: {reflection.decision} (Confidence: {reflection.confidence})\n"
            f"{outcome_str}\n"
            f"{exit_str}\n{holding_str}\n{alpha_text}\n"
            f"Enrichment Data: {json.dumps(enrichment)}"
        )

        from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

        padded_sys = PromptCompiler.compile_role_system_prompt(
            TRADE_REFLECTION_BASE_SYSTEM_PROMPT,
            task_role="trade_reflection",
            client=client,
            settings=getattr(self, "settings", None),
            domain_profile="trading",
            force_anchor_for_capable=True,
        )

        if hasattr(client, "generate_content"):
            resp = await client.generate_content(
                system_prompt=padded_sys,
                user_message=user_msg,
                response_schema=REFLECTION_SCHEMA,
                task_role="trade_reflection",
            )
        else:
            resp = await client.classify_json(
                prompt=user_msg,
                system_prompt=padded_sys,
                schema=REFLECTION_SCHEMA,
                task_role="trade_reflection",
            )

        data = self._parse_reflection_payload(resp)

        # Self-Correcting Reflection Critique Loop
        is_valid, critique = self._verify_reflection_quality(data, reflection.was_profitable)
        if not is_valid:
            logger.warning(
                f"Reflection critique triggered for #{reflection_id}: {critique}. Requesting self-correction."
            )
            refine_msg = (
                f"{user_msg}\n\n"
                f"CRITIQUE ON PREVIOUS DRAFT:\n"
                f"Your previous reflection was rejected by the audit gate: {critique}\n"
                f"Provide an improved, strictly concrete reflection with non-generic lessons matching actual outcome."
            )
            try:
                if hasattr(client, "generate_content"):
                    resp = await client.generate_content(
                        system_prompt=padded_sys,
                        user_message=refine_msg,
                        response_schema=REFLECTION_SCHEMA,
                        task_role="trade_reflection",
                    )
                else:
                    resp = await client.classify_json(
                        prompt=refine_msg,
                        system_prompt=padded_sys,
                        schema=REFLECTION_SCHEMA,
                        task_role="trade_reflection",
                    )
                data = self._parse_reflection_payload(resp)
                is_valid, critique = self._verify_reflection_quality(data, reflection.was_profitable)
            except Exception as retry_err:
                logger.warning(f"Reflection self-correction request failed: {retry_err}")

        # If LLM failed to produce structured dictionary, use deterministic fallback
        if not isinstance(data, dict):
            logger.warning(
                f"[TradeReflector] LLM reflection failed to produce valid JSON for reflection #{reflection_id}. Using deterministic structured post-mortem fallback."
            )
            data = self._generate_deterministic_fallback(reflection, enrichment)
        elif not is_valid:
            logger.warning(
                f"[TradeReflector] LLM reflection #{reflection_id} failed quality critique ({critique}). Retaining parsed fields and applying fallback for missing metrics."
            )
            fallback = self._generate_deterministic_fallback(reflection, enrichment)
            data["specific_lesson"] = fallback["specific_lesson"]
            data["lesson_tags"] = fallback["lesson_tags"]
            data["outcome_process_classification"] = fallback["outcome_process_classification"]
            data["process_was_sound"] = fallback["process_was_sound"]
            for k, v in fallback.items():
                if not data.get(k):
                    data[k] = v

        try:
            reflection.reflection_text = data.get("reflection_text", "")
            reflection.lesson_tags = json.dumps(data.get("lesson_tags", []))
            reflection.specific_lesson = data.get("specific_lesson", "")
            reflection.next_trade_adjustment = data.get("next_trade_adjustment", "")
            reflection.alpha_lesson = data.get("alpha_lesson", "")
            reflection.process_was_sound = data.get("process_was_sound")
            reflection.outcome_process_classification = data.get("outcome_process_classification")
            reflection.status = "resolved"
            reflection.resolved_at = clock.now()

            # Generate and store embedding for semantic precedent search
            try:
                embed_text = f"Symbol: {reflection.symbol} | Decision: {reflection.decision} | Rationale: {reflection.rationale_summary or ''} | Lesson: {reflection.specific_lesson} | Outcome: {reflection.exit_reason or ''}"
                vec = await generate_gemini_embedding(embed_text, settings=self.settings)
                if vec:
                    reflection.embedding = vec
                    logger.info(
                        f"[TradeReflector] Generated vector embedding ({len(vec)} dim) for reflection #{reflection_id}"
                    )
            except Exception as emb_err:
                logger.debug(f"[TradeReflector] Embedding generation non-fatal error: {emb_err}")
        except Exception as e:
            logger.error(f"Reflector record update error: {e}")

        if mem_port is not None:
            updates = {
                "reflection_text": getattr(reflection, "reflection_text", None),
                "lesson_tags": getattr(reflection, "lesson_tags", None),
                "specific_lesson": getattr(reflection, "specific_lesson", None),
                "next_trade_adjustment": getattr(reflection, "next_trade_adjustment", None),
                "alpha_lesson": getattr(reflection, "alpha_lesson", None),
                "process_was_sound": getattr(reflection, "process_was_sound", None),
                "outcome_process_classification": getattr(reflection, "outcome_process_classification", None),
                "status": getattr(reflection, "status", None),
                "resolved_at": getattr(reflection, "resolved_at", None),
            }
            if hasattr(reflection, "embedding"):
                updates["embedding"] = reflection.embedding
            await mem_port.update_reflection(reflection_id, updates, label="trade_reflector")
        try:
            from monika.application.analysis.memory.session_search import SessionSearchEngine

            search_engine = SessionSearchEngine()
            await search_engine.index_reflection(session, reflection_id)
        except Exception as idx_err:
            logger.debug(f"[TradeReflector] FTS indexing error for reflection #{reflection_id}: {idx_err}")
        try:
            TradingEventStore = get_trading_event_store()
            if TradingEventStore is not None:
                await TradingEventStore.emit(
                    session=session,
                    event_type="learning.reflection",
                    payload={
                        "reflection_id": reflection_id,
                        "symbol": reflection.symbol,
                        "was_profitable": reflection.was_profitable,
                        "status": reflection.status,
                    },
                    correlation_id=f"reflection_{reflection_id}",
                    actor="trade_reflector",
                )
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        # Subsystem 6: Dual-Branch Closed-Loop Memory (Win -> Playbook Promotion, Loss -> Negative Constraint)
        if reflection.status == "resolved":
            if getattr(reflection, "was_profitable", False):
                # Branch A: Win -> Skill Crystallization & Playbook Promotion
                try:
                    from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

                    crystallizer = SkillCrystallizer(self.settings)
                    await crystallizer.evaluate_and_crystallize(session, symbol=reflection.symbol)
                except Exception as cry_err:
                    logger.debug(f"Skill crystallization non-fatal error: {cry_err}")
            else:
                # Branch B: Loss -> Negative Constraint Generation & Storage
                try:
                    lesson_str = getattr(reflection, "specific_lesson", "") or ""
                    pnl_r_val = getattr(reflection, "pnl_r", None)
                    pnl_pct_val = getattr(reflection, "pnl_pct", None)
                    is_breakeven_or_flat = (pnl_r_val is not None and pnl_r_val >= -0.05) or (
                        pnl_pct_val is not None and pnl_pct_val >= 0.0
                    )

                    if lesson_str and lesson_str != "unspecified execution failure":
                        tags = json.loads(getattr(reflection, "lesson_tags", "[]") or "[]")
                        primary_tag = tags[0] if tags else "execution_flaw"

                        if (
                            is_breakeven_or_flat
                            or primary_tag == "well_executed_setup"
                            or getattr(reflection, "process_was_sound", False) is True
                            or getattr(reflection, "outcome_process_classification", "") == "good_process_bad_outcome"
                        ):
                            logger.info(
                                f"[TradeReflector] Skipping negative constraint for {reflection.symbol} "
                                f"(pnl_r={pnl_r_val}, primary_tag={primary_tag}, "
                                f"process_was_sound={getattr(reflection, 'process_was_sound', None)}, "
                                f"classification={getattr(reflection, 'outcome_process_classification', None)})"
                            )
                        else:
                            constraint_text = (
                                f"[NEGATIVE_CONSTRAINT]: For {reflection.symbol} ({reflection.decision}), avoid setup when: "
                                f"'{lesson_str}' (Primary Tag: {primary_tag})."
                            )

                            now_ts = int(clock.now().timestamp())
                            constraint_payload = {
                                "symbol": reflection.symbol,
                                "direction": reflection.decision,
                                "lesson": lesson_str,
                                "tags": tags,
                                "constraint_text": constraint_text,
                                "reflection_id": reflection_id,
                                "created_at": now_ts,
                            }

                            try:
                                TradingEventStore = get_trading_event_store()
                                if TradingEventStore is not None:
                                    await TradingEventStore.emit(
                                        session=session,
                                        event_type="learning.negative_constraint",
                                        payload=constraint_payload,
                                        correlation_id=f"neg_constraint_{reflection.symbol}_{now_ts}",
                                        actor="trade_reflector",
                                    )
                            except Exception:
                                logging.getLogger("monika.suppressed").debug("suppressed")

                            logger.info(
                                f"[TradeReflector] Generated and stored Negative Constraint for {reflection.symbol}: {constraint_text}"
                            )
                except Exception as neg_err:
                    logger.debug(f"Negative constraint generation non-fatal error: {neg_err}")
