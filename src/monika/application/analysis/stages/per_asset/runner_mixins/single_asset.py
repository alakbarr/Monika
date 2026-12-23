# File: analysis/stages/per_asset/runner_mixins/single_asset.py
# Description: Single asset analysis execution mixin for PerAssetRunner

import asyncio
import logging
import re
from datetime import timedelta
from typing import Any, Optional

from monika.application.analysis.stages.per_asset.context_builder import SYMBOL_TO_COT
from monika.application.analysis.stages.per_asset.specialist_helpers import attach_pretriage_snapshot
from monika.application.analysis.stages.per_asset.runner_mixins.base import _get_clock, _RunnerComponentBase
from monika.application.analysis.stages.per_asset.runner_mixins.single_asset_helpers import (
    compute_prompt_invariants,
    finalize_single_asset_result,
    handle_billing_fallback,
    record_prescreen_outcome,
)
from monika.application.analysis.stages.preflight_gate import PreFlightTurnGate
from monika.application.analysis.tools.tools_definitions import ASSET_RESTRICTED_TOOLS, minify_tool_definitions
from monika.core.config.risk_defaults import DEFAULT_MAX_CONFLUENCE_SCORE
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.runtime_ports import (
    commit_session,
    get_adaptive_thinking_allocator_cls,
    get_claude_rate_limiter_cls,
    get_timesfm_engine,
)

logger = logging.getLogger("TradingAgent.PerAssetStage")


class SingleAssetAnalysisComponent(_RunnerComponentBase):
    """Mixin implementing full single-asset analysis execution lifecycle (run_one)."""

    async def run_one(
        self,
        session: Any,
        symbol: str,
        extra_context: Optional[str] = None,
        skip_cooldown: bool = False,
        is_secondary: bool = False,
        bypass_prescreen: bool = False,
        use_session_trigger_client: bool = False,
        stage1_confidence: float | None = None,
    ) -> dict:
        """Mengeksekusi analisis lengkap (SMC, teknikal, makro) untuk satu simbol tunggal."""
        logger.info(f"Starting per-asset analysis for {symbol}...")
        start_time = _get_clock().now()
        active_client = (
            self.session_trigger_client
            if use_session_trigger_client
            else (self.secondary_client if is_secondary else self.primary_client)
        )

        if not skip_cooldown:
            last_run = self._last_analysis_time.get(symbol)
            if last_run:
                elapsed_minutes = (start_time - last_run).total_seconds() / 60
                if elapsed_minutes < self._min_reanalysis_minutes:
                    logger.info(
                        f"[{symbol}] Cooldown active: last analysis {elapsed_minutes:.0f}min ago "
                        f"(cooldown={self._min_reanalysis_minutes}min). Skipping."
                    )
                    return {
                        "success": True,
                        "symbol": symbol,
                        "decision": "skip",
                        "confidence": 0.0,
                        "analysis_id": None,
                        "rationale": f"Cooldown: last analysis {elapsed_minutes:.0f}min ago.",
                        "elapsed_seconds": 0,
                        "skipped_by_cooldown": True,
                    }
        # Pre-flight Turn Gate (Zero-token rejection on unviable market conditions)
        if self.settings.get("analysis", {}).get("enable_preflight_gate", True) and not getattr(
            self, "_skip_preflight", False
        ):
            preflight_ok, preflight_reason = await PreFlightTurnGate.evaluate_preconditions(
                session=session,
                symbol=symbol,
                settings=self.settings,
                mt5_client=getattr(self, "mt5_client", None),
                override_time=start_time,
            )
            if not preflight_ok:
                logger.info(f"[{symbol}] PreFlightTurnGate REJECT: {preflight_reason}")
                return {
                    "success": True,
                    "symbol": symbol,
                    "decision": "wait",
                    "confidence": 0.0,
                    "analysis_id": None,
                    "rationale": f"PreFlightGate: {preflight_reason}",
                    "elapsed_seconds": (_get_clock().now() - start_time).total_seconds(),
                    "skipped_by_preflight": True,
                }

        # Check brief freshness and quality
        early_brief_res, brief_check, initial_context_blocks = await self._check_brief_freshness_and_quality(
            session, symbol, start_time
        )
        if early_brief_res:
            return early_brief_res

        # SSVP Context Coherence Check
        coherence_injection = await self._compute_ssvp_coherence(session, symbol, brief_check)

        # Phase 4: Dynamic Threshold calculation (Unified SSoT)
        from monika.application.analysis.calculators.unified_threshold_calculator import (
            compute_unified_confluence_threshold,
        )
        from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT

        raw_brief_conf = getattr(brief_check, "confidence", None) if brief_check else None
        brief_conf = (
            float(raw_brief_conf)
            if isinstance(raw_brief_conf, (int, float)) and not isinstance(raw_brief_conf, bool)
            else None
        )
        effective_threshold, threshold_reason = await compute_unified_confluence_threshold(
            session,
            symbol,
            self.settings,
            stage1_confidence=brief_conf,
            source_strategy_id=AI_DISCRETIONARY_SLOT,
        )
        self._last_threshold_reason = threshold_reason  # Store for debugging if needed
        logger.info(
            f"[{symbol}] Adaptive Threshold: {effective_threshold}/{DEFAULT_MAX_CONFLUENCE_SCORE} ({threshold_reason})"
        )

        # Fetch bundle DULU (sebelum skill compose)
        from monika.domain.market.instrument_identity import resolve_instrument_identity

        ident = resolve_instrument_identity(symbol)
        cot_code = ident.cot_code or SYMBOL_TO_COT.get(ident.canonical_symbol, "")
        data_bundle, raw_bundle_data, bundle_success, tool_order_guidance = await self._fetch_stage2_bundle(
            session, symbol, cot_code
        )
        attach_pretriage_snapshot(symbol, raw_bundle_data)
        curr_px, atr_f, adr_f = await compute_prompt_invariants(
            self.settings, symbol, raw_bundle_data, initial_context_blocks, session=session
        )
        precomputed_invariants = (
            raw_bundle_data.get("precomputed_invariants", {}) if isinstance(raw_bundle_data, dict) else {}
        )
        precomputed_bracket_options = (
            precomputed_invariants.get("bracket_options") if isinstance(precomputed_invariants, dict) else None
        )
        from monika.application.analysis.stages.per_asset.evaluation_context import (
            AssetEvaluationContext,
            reset_active_evaluation_context,
            set_active_evaluation_context,
        )

        eval_ctx = AssetEvaluationContext(
            symbol=symbol,
            session=session,
            settings=self.settings,
            precomputed_invariants=precomputed_invariants if isinstance(precomputed_invariants, dict) else {},
            bracket_options=precomputed_bracket_options if isinstance(precomputed_bracket_options, dict) else None,
        )
        eval_ctx_token = set_active_evaluation_context(eval_ctx)
        try:
            from monika.application.analysis.tools.tool_executor import ToolExecutor

            executor = getattr(self, "tool_executor", None) or getattr(self, "executor", None)
            if executor is None:
                executor = ToolExecutor(session=session, settings=self.settings, symbol=symbol)
                setattr(self, "tool_executor", executor)
            setattr(executor, "bracket_options", precomputed_bracket_options)
        except Exception as te_err:
            logger.debug(f"[{symbol}] ToolExecutor bracket_options attachment non-fatal: {te_err}")

        # TimesFM 3.0 Quantile Skewness Alpha Injection
        try:
            from monika.application.analysis.calculators.timesfm_alpha import TimesFMAlphaCalculator

            tfm_cls = get_timesfm_engine()
            if tfm_cls is not None:
                tfm_engine = tfm_cls(self.settings)
                tfm_fc = await tfm_engine.get_latest_forecast(session, symbol, timeframe="H1", max_age_hours=8.0)
                if tfm_fc and not tfm_fc.get("is_fallback", False) and tfm_fc.get("quantiles"):
                    alpha_res = TimesFMAlphaCalculator.calculate_skew_from_quantiles(
                        tfm_fc["quantiles"], current_price=float(curr_px) if curr_px is not None else None
                    )
                    if alpha_res.get("valid"):
                        tfm_prompt_block = TimesFMAlphaCalculator.format_for_prompt(alpha_res)
                        initial_context_blocks.append(("TIMESFM 3.0 PROBABILISTIC SKEW ALPHA", tfm_prompt_block))
        except Exception as tfm_alpha_err:
            logger.debug(f"[{symbol}] TimesFM alpha prompt injection non-fatal: {tfm_alpha_err}")

        # Initialize WorkingScratchpad for symbol
        try:
            from monika.application.analysis.memory.working_scratchpad import WorkingScratchpad

            WorkingScratchpad.clear(symbol)
            seed_data = {}
            if atr_f is not None:
                seed_data["h4_atr"] = float(atr_f)
            if adr_f is not None:
                seed_data["daily_adr"] = float(adr_f)
            WorkingScratchpad.update_scratchpad(symbol, seed_data)
        except Exception as ws_err:
            logger.debug(f"[{symbol}] WorkingScratchpad init non-fatal: {ws_err}")

        # Extract detected regime and active playbook from bundle data or classify
        detected_regime = ""
        active_playbook = ""
        if isinstance(raw_bundle_data, dict):
            active_playbook = str(raw_bundle_data.get("active_playbook_id", "") or "")
            mr = raw_bundle_data.get("market_regime")
            if isinstance(mr, dict):
                sym_reg = mr.get(symbol)
                if isinstance(sym_reg, dict):
                    detected_regime = sym_reg.get("regime", "")
                elif isinstance(sym_reg, str):
                    detected_regime = sym_reg
                else:
                    detected_regime = mr.get("regime", "")
        if not detected_regime:
            try:
                from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime

                rc = await classify_market_regime(session, symbol, self.settings)
                detected_regime = rc.get("regime") or rc.get("final_regime") or rc.get("label") or ""
            except Exception as e:
                logger.debug(f"[{symbol}] Regime classification fallback non-fatal: {e}")

        system_prompt: str | tuple[str, str] = ""
        core_instructions: str = ""
        is_agentic = bool(self.settings.get("analysis", {}).get("agentic", {}).get("enabled", True))

        stage2_role = (
            "stage2_session_trigger"
            if use_session_trigger_client
            else "stage2_per_asset_secondary"
            if is_secondary
            else "stage2_per_asset_primary"
        )
        s2_model = str(getattr(active_client, "model", None) or getattr(active_client, "model_name", None) or "")
        s2_prov = str(getattr(active_client, "provider_name", None) or getattr(active_client, "provider", None) or "")

        abort_prompt_res = None
        if is_agentic:
            try:
                from monika.application.analysis.prompt.prompt_assembler import PromptAssembler
                from monika.application.analysis.memory.layered_memory import LayeredMemoryManager

                core_memory = await LayeredMemoryManager(self.settings).get_core_memory(session)
                assembler = PromptAssembler(self.settings)
                agentic_sys, agentic_user = assembler.assemble_stage2_agentic(
                    symbol=symbol,
                    cot_code=cot_code or "N/A",
                    effective_threshold=effective_threshold,
                    detected_regime=detected_regime,
                    active_playbook=active_playbook,
                    core_memory=core_memory,
                    model_name=s2_model,
                    provider_name=s2_prov,
                    task_role=stage2_role,
                    has_prefetched_bundle=bool(bundle_success and data_bundle),
                )
                system_prompt = agentic_sys
                core_instructions = agentic_user
            except Exception as pa_err:
                logger.warning(f"[{symbol}] Agentic Stage 2 prompt fallback: {pa_err}")
                is_agentic = False

        if not is_agentic:
            # Compose system prompt
            system_prompt, abort_prompt_res = self._compose_stage2_system_prompt(
                symbol,
                cot_code,
                effective_threshold,
                tool_order_guidance,
                detected_regime=detected_regime,
                active_playbook=active_playbook,
            )
            if abort_prompt_res:
                return abort_prompt_res

            core_instructions = self._build_user_message(symbol)

        # Build context blocks
        context_blocks = initial_context_blocks + await self._build_stage2_context_blocks(
            session, symbol, brief_check, start_time, extra_context, stage1_confidence, coherence_injection or ""
        )

        data_ok, data_reason = await self._check_minimum_data_quality(session, symbol)
        if not data_ok:
            logger.warning(f"[{symbol}] Data quality gate failed: {data_reason}")
            return {
                "success": True,
                "symbol": symbol,
                "decision": "wait",
                "confidence": 0.0,
                "rationale": f"Insufficient data quality: {data_reason}",
                "analysis_id": None,
                "elapsed_seconds": 0,
                "skipped_by_data_quality": True,
            }

        # Task 4.1: Data coherence check
        cost_mode = self.settings.get("trading", {}).get("cost_mode", "standard")
        if cost_mode != "lite":
            is_coherent, coh_msg = await self._check_data_coherence_for_analysis(session, symbol)
            if not is_coherent:
                logger.warning(f"[{symbol}] Data coherence gate failed: {coh_msg}")
                return {
                    "success": True,
                    "symbol": symbol,
                    "decision": "wait",
                    "confidence": 0.0,
                    "rationale": f"Data coherence failed: {coh_msg}",
                    "analysis_id": None,
                    "elapsed_seconds": 0,
                    "skipped_by_data_quality": True,
                }
        else:
            logger.info(f"[{symbol}] Data coherence gate BYPASSED (lite mode)")

        # Pre-screen dengan Haiku sebelum menggunakan Sonnet 5 yang lebih mahal
        if bypass_prescreen:
            should_analyze, screen_reason = True, "bypassed via trigger"
        else:
            should_analyze, screen_reason = await self._run_prescreen(session, symbol)

        await record_prescreen_outcome(session, symbol, should_analyze, screen_reason)

        if not should_analyze:
            logger.info(f"[{symbol}] Pre-screen SKIP: {screen_reason}")
            await self._log(session, f"Haiku pre-screen skip {symbol}: {screen_reason}")
            return {
                "success": True,
                "symbol": symbol,
                "decision": "skip",
                "confidence": 0.0,
                "rationale": f"Haiku pre-screen: {screen_reason}",
                "analysis_id": None,
                "tool_calls_made": 1,
                "turns": 1,
                "elapsed_seconds": (_get_clock().now() - start_time).total_seconds(),
                "skipped_by_prescreen": True,
            }

        # Mark analysis start time now that prescreen has passed
        self._last_analysis_time[symbol] = start_time

        # === ASSEMBLE FINAL MESSAGE ===
        message_parts = [core_instructions]

        if context_blocks:
            message_parts.append("\n\n--- ADDITIONAL CONTEXT (Read before executing tools) ---")
            for label, content in context_blocks:
                message_parts.append(f"\n[{label}]\n{content}")

        user_message = "\n".join(message_parts)

        # Bundling data teknikal untuk mengurangi panggilan tool
        if bundle_success and data_bundle:
            trimmed_msg = self._build_trimmed_user_message(symbol) if not is_agentic else core_instructions
            parts = [trimmed_msg]
            if context_blocks:
                parts.append("\n".join(f"[{label}]\n{content}" for label, content in context_blocks))
            parts.append(f"[PRE-FETCHED SYMBOL DATA]\n{data_bundle or ''}")
            if tool_order_guidance:
                parts.append(f"[TOOL ORDER GUIDANCE]\n{tool_order_guidance}")
            user_message = "\n\n".join(parts)
            logger.info(
                f"[{symbol}] Data bundle injected ({len(data_bundle or '')} chars), verbose instructions removed"
            )
        elif is_agentic:
            # Lean user message without pre-fetched dump
            parts = [core_instructions]
            if context_blocks:
                parts.append("\n".join(f"[{label}]\n{content}" for label, content in context_blocks))
            user_message = "\n\n".join(parts)
            logger.info(f"[{symbol}] Agentic active — lean prompt ready")
        else:
            logger.warning(f"[{symbol}] Data bundle empty — AI will call all tools manually")

        # Task 2.2: Verify data freshness right before sending to AI
        is_fresh, fresh_msg = await self._verify_data_currency(session, symbol)
        if not is_fresh:
            logger.info(f"[{symbol}] Data staleness check failed: {fresh_msg}")
            return {
                "success": True,
                "symbol": symbol,
                "decision": "wait",
                "confidence": 0.0,
                "analysis_id": None,
                "skipped_by_data_quality": True,
                "rationale": fresh_msg,
                "elapsed_seconds": (_get_clock().now() - start_time).total_seconds(),
            }

        precomputed_context = await self._fetch_precomputed_data(session, symbol)
        if precomputed_context:
            user_message += f"\n\n--- PRE-COMPUTED MACRO SIGNALS (for context) ---\n{precomputed_context}"

        try:
            from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime

            regime_res = await classify_market_regime(session, symbol, self.settings)
            if regime_res and regime_res.get("regime"):
                user_message += (
                    f"\n\n[MARKET REGIME DETECTED]: {regime_res['regime'].upper()} "
                    f"(Quality: {regime_res.get('composite_quality', 'NORMAL')}). Adjust strategy accordingly."
                )
        except Exception as e:
            logger.debug(f"Failed to fetch market regime for prompt injection: {e}")

        # SOTA Frozen Tool Selection: Deterministic pinned tools preserving 100% KV-Cache prefix hit rate
        dynamic_tools = minify_tool_definitions(ASSET_RESTRICTED_TOOLS)

        ineffective_factors_note = ""
        try:
            from monika.application.analytics.analysis_tracker import compute_factor_effectiveness
            from monika.application.analysis.stages.per_asset.runner_mixins.single_asset_helpers import (
                extract_ineffective_factors,
            )

            eff = await compute_factor_effectiveness(session, days_back=30)
            dropped_factors = extract_ineffective_factors(eff)
            if dropped_factors:
                ineffective_factors_note = (
                    f"\n[NOTE: Statistically ineffective factors to avoid: {', '.join(dropped_factors)}]\n"
                )
        except Exception as e:
            logger.debug(f"Failed to filter ineffective factors: {e}")

        # Injeksi AI Decision Memory
        extra_context_str = ineffective_factors_note
        try:
            from monika.application.analysis.memory.decision_log import DecisionLogger

            lessons = await DecisionLogger.get_recent_lessons(session, symbol, limit=3)
            global_lessons = await DecisionLogger.get_global_lessons(session, exclude_symbol=symbol, limit=2)
            if lessons["real_trades"] or lessons["paper_whatifs"]:
                extra_context_str += "--- AI Decision Memory (Recent Lessons) ---\n"
                if lessons["real_trades"]:
                    extra_context_str += "Real Trades Outcome:\n"
                    for r in lessons["real_trades"]:
                        adj_str = f" | Next Adjustment: {r['next_adjustment']}" if r.get("next_adjustment") else ""
                        extra_context_str += (
                            f"- Decision: {r['decision']} | Profitable: {r['profitable']} | Tags: {r['tags']}{adj_str}\n"
                            f"  Specific Lesson: {r.get('specific_lesson', r['reflection'])}\n"
                        )
                if lessons["paper_whatifs"]:
                    extra_context_str += "Paper What-Ifs (Dodged/Missed):\n"
                    for r in lessons["paper_whatifs"]:
                        adj_str = f" | Next Adjustment: {r['next_adjustment']}" if r.get("next_adjustment") else ""
                        extra_context_str += (
                            f"- Blocked Decision: {r['decision']} (Reason: {r['reason_rejected']}) | "
                            f"Direction Correct: {r['direction_correct']} | Tags: {r['tags']}{adj_str}\n"
                            f"  Specific Lesson: {r.get('specific_lesson', r['reflection'])}\n"
                        )
            if global_lessons:
                if not extra_context_str:
                    extra_context_str = "--- AI Decision Memory (Recent Lessons) ---\n"
                extra_context_str += "\nCross-Symbol Structural Lessons (may generalize):\n"
                for gl in global_lessons:
                    extra_context_str += f"- [{gl['symbol']}] {gl['lesson']}\n"

            if isinstance(raw_bundle_data, dict):
                raw_bundle_data["recent_lessons"] = {"symbol_lessons": lessons, "global_lessons": global_lessons}

            try:
                from monika.application.analysis.memory.chronicle_writer import ChronicleWriter

                c_writer = ChronicleWriter(self.settings)
                chronicle_ctx = await c_writer.get_chronicle_for_symbol(session, symbol, days_back=30, limit=5)
                if not chronicle_ctx or "No specific macro chronicle" in chronicle_ctx:
                    chronicle_ctx = await c_writer.get_chronicle_context(session, days_back=30, limit=5)
                if chronicle_ctx:
                    if not extra_context_str:
                        extra_context_str = ""
                    extra_context_str += f"\n{chronicle_ctx}\n"
                    if isinstance(raw_bundle_data, dict):
                        raw_bundle_data["market_chronicle"] = chronicle_ctx
            except Exception as e:
                logger.debug(f"Failed to load chronicle context: {e}")

            mem_port = get_memory_store_port(session)
            compressed_logs = (
                await mem_port.get_activity_logs_by_category("compressed_memory", limit=2)
                if mem_port is not None
                else []
            )
            if compressed_logs:
                if not extra_context_str:
                    extra_context_str = "--- AI Decision Memory (Recent Lessons) ---\n"
                extra_context_str += "\n--- LONG-TERM AI COMPRESSED MEMORY ---\n"
                for clog in compressed_logs:
                    extra_context_str += f"{clog.get('description', '')}\n"
        except Exception as e:
            logger.debug(f"Failed to load memory context: {e}")

        # Specialist Agent Decomposition
        specialist_biases: dict[str, str] = {}
        specialist_confidence: dict[str, str] = {}
        specialist_trust: dict[str, float] = {}
        use_specialists = self.settings.get("agent_architecture", {}).get("specialist_decomposition", True)
        if use_specialists and not bundle_success:
            logger.warning(
                f"[{symbol}] Specialist decomposition skipped — pre-fetch data bundle failed; "
                f"running specialists without context could mislead the adjudicator with false 'NEUTRAL' signals."
            )
            use_specialists = False

        # Conditional Specialist Gate: Skip 3 LLM calls if asset is confirmed flat/ranging with low momentum
        if use_specialists and isinstance(raw_bundle_data, dict):
            f_brief = raw_bundle_data.get("get_fundamental_brief", {})
            s1_conf = stage1_confidence or (f_brief.get("confidence") if isinstance(f_brief, dict) else 0.5)
            r_data = raw_bundle_data.get("get_volatility_regime", {})
            regime_name = str(r_data.get("regime") or raw_bundle_data.get("regime") or "").lower()
            adx_val = None
            tech_ind = raw_bundle_data.get("get_technical_indicators", {})
            if isinstance(tech_ind, dict):
                adx_val = tech_ind.get("adx") or tech_ind.get("ADX")

            if (s1_conf is not None and s1_conf < 0.40) or (
                adx_val is not None and adx_val < 18.0 and regime_name in ("range", "squeeze_consolidation", "ranging")
            ):
                logger.info(
                    f"[{symbol}] Skipping specialist pipeline (ADX={adx_val}, regime={regime_name}, s1_conf={s1_conf}) — "
                    f"zero LLM tokens burned for flat/ranging asset"
                )
                use_specialists = False

        if use_specialists:
            (
                spec_extra_ctx,
                specialist_biases,
                specialist_confidence,
                specialist_trust,
            ) = await self._execute_specialist_debate_pipeline(session, symbol, raw_bundle_data)
            extra_context_str += spec_extra_ctx
            if isinstance(specialist_biases, dict):
                eval_ctx.specialist_biases = specialist_biases
            try:
                executor_inst = getattr(self, "tool_executor", None) or getattr(self, "executor", None)
                if executor_inst is not None:
                    setattr(executor_inst, "specialist_biases", specialist_biases)
            except Exception as sb_err:
                logger.debug(f"[{symbol}] ToolExecutor specialist_biases attachment non-fatal: {sb_err}")

        # Compute prefetch_satisfied_tools from raw_bundle_data
        prefetch_satisfied_tools = set()
        if isinstance(raw_bundle_data, dict):
            for k, v in raw_bundle_data.items():
                is_valid = False
                if isinstance(v, dict):
                    is_valid = bool(v) and not v.get("error")
                elif isinstance(v, list):
                    is_valid = bool(v)
                elif v is not None:
                    is_valid = True

                if is_valid:
                    prefetch_satisfied_tools.add(k)
                    # Normalize to base tool name for inspection guards matching
                    if k.startswith("get_"):
                        base_k = re.sub(r"_(?:M15|M30|H1|H4|D1|W1|MN|recent)$", "", k)
                        prefetch_satisfied_tools.add(base_k)
                    elif k.startswith("price_history_"):
                        prefetch_satisfied_tools.add("get_price_history")
                    elif k.startswith("smc_zones_"):
                        prefetch_satisfied_tools.add("get_smc_zones")
                    elif k.startswith("structure_breaks_"):
                        prefetch_satisfied_tools.add("get_structure_breaks")
                    elif k.startswith("swing_points_"):
                        prefetch_satisfied_tools.add("get_swing_points")
                    elif k.startswith("technical_indicators_"):
                        prefetch_satisfied_tools.add("get_technical_indicators")

        # In agentic mode, only clear prefetch_satisfied_tools if data_bundle was NOT injected into prompt
        if is_agentic and not (bundle_success and data_bundle):
            prefetch_satisfied_tools = set()

        # Rate limiting
        try:
            rate_limiter_cls = get_claude_rate_limiter_cls()
            if rate_limiter_cls is not None:
                await rate_limiter_cls.acquire_session_slot(model_name=active_client.model)
        except Exception as e:
            logger.debug(f"Rate limiter error (non-fatal): {e}")

        # Wire in Per-Symbol Adaptive Thinking Budget
        try:
            alloc_cls = get_adaptive_thinking_allocator_cls()

            vix_val = None
            regime_val = None
            if isinstance(raw_bundle_data, dict):
                v_data = raw_bundle_data.get("get_vix")
                if isinstance(v_data, dict):
                    vix_val = v_data.get("vix") or v_data.get("close")
                f_data = raw_bundle_data.get("get_fundamental_brief")
                if isinstance(f_data, dict):
                    regime_val = f_data.get("macro_narrative") or f_data.get("risk_sentiment")

            adaptive_budget = (
                alloc_cls.compute_symbol_budget(
                    symbol=symbol,
                    context={
                        "vix": vix_val,
                        "confluence_score": (
                            (stage1_confidence * float(DEFAULT_MAX_CONFLUENCE_SCORE)) if stage1_confidence else None
                        ),
                        "regime": regime_val,
                    },
                )
                if alloc_cls is not None
                else None
            )
            # Smart Confluence Gate: low confidence (<0.45) caps budget
            if stage1_confidence is not None and stage1_confidence < 0.45 and adaptive_budget is not None:
                adaptive_budget = min(adaptive_budget, 4096)
                logger.info(
                    f"[{symbol}] Adaptive thinking budget capped to 4096 due to low Stage 1 confidence ({stage1_confidence:.2f})"
                )

            if hasattr(active_client, "set_thinking_budget"):
                active_client.set_thinking_budget(adaptive_budget)
            elif hasattr(active_client, "thinking_budget"):
                active_client.thinking_budget = adaptive_budget
            logger.info(f"[{symbol}] Adaptive reasoning budget dynamically set to {adaptive_budget} tokens")
        except Exception as e:
            logger.debug(f"[{symbol}] Adaptive thinking budget allocation error (non-fatal): {e}")

        # Multimodal Vision Chart Snapshot (Wave 2 + Multi-TF D1+H4+H1+M15 Cockpit)
        vision_image = raw_bundle_data.get("user_chart_vision_image") if isinstance(raw_bundle_data, dict) else None
        multi_tf_image = raw_bundle_data.get("multi_tf_vision_image") if isinstance(raw_bundle_data, dict) else None
        imgs = [img for img in (multi_tf_image, vision_image) if isinstance(img, dict) and img.get("data")]
        multimodal_images = imgs or None

        # Pre-inject deterministic Volatility Regime Gate status
        edge_cfg = (self.settings.get("trading") or {}).get("edge_strategy") or {}
        vol_cfg = edge_cfg.get("volatility_regime") or {}
        if vol_cfg.get("enabled", True):
            try:
                from monika.application.analysis.calculators.technical_regime_calculator import (
                    compute_bollinger_donchian_chop,
                )

                chop = await compute_bollinger_donchian_chop(session, symbol, "H4", self.settings)
                if chop and chop.get("chop_block"):
                    chop_reason = chop.get("reason") or "range squeeze"
                    user_message += (
                        f"\n\n[VOLATILITY REGIME GATE — ACTIVE (deterministic)]\n"
                        f"Reason: {chop_reason}. "
                        "Market-order BUY/SELL will be rejected. "
                        "The only acceptable submissions are a structural limit/pullback/breakout entry "
                        "at a confirmed level (OB/FVG/sweep) with explicit entry price and confluence_score >= 5, "
                        "or decision='wait'."
                    )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"[{symbol}] Volatility regime gate pre-check failed (non-fatal): {e}")

        # Inject Temporal Anchor and Active Session metadata
        current_utc_str = _get_clock().now().strftime("%Y-%m-%d %H:%M UTC (%A)")
        active_sess_str = "Standard Trading"
        try:
            from monika.domain.market.session_info import get_current_market_session

            s_info = get_current_market_session(_get_clock().now())
            if isinstance(s_info, dict) and s_info.get("active_sessions"):
                active_sess_str = "+".join(s_info["active_sessions"])
        except Exception as exc:
            logger.debug("SingleAsset market session tag lookup skipped: %s", exc)

        ref_px_str = f"{float(curr_px):.5f}" if curr_px is not None else "N/A"
        user_message += f"\n\n[EXECUTION_METADATA]: Current date/time is {current_utc_str}. Active Trading Session: {active_sess_str}. Reference Spot Price: {ref_px_str}. Ground all price reasoning in these live coordinates."

        stage2_max_turns = (
            self.settings.get("analysis", {}).get("agentic", {}).get("max_turns", 30)
            if is_agentic
            else getattr(active_client, "max_tool_turns", getattr(self, "stage2_max_tool_turns", 15))
        )

        result = await active_client.run_agent(
            session=session,
            system_prompt=system_prompt,
            user_message=user_message,
            tools=dynamic_tools,
            stage_name=f"per_asset_{symbol}",
            extra_context=extra_context_str if extra_context_str else None,
            prefetch_satisfied_tools=prefetch_satisfied_tools,
            multimodal_images=multimodal_images,
            max_tool_turns=stage2_max_turns,
            task_role=stage2_role,
            domain_profile="trading",
        )
        elapsed = (_get_clock().now() - start_time).total_seconds()

        if not result["success"]:
            result = await handle_billing_fallback(
                runner=self,
                session=session,
                symbol=symbol,
                result=result,
                active_client=active_client,
                system_prompt=system_prompt,
                user_message=user_message,
                dynamic_tools=dynamic_tools,
            )

            if not result["success"]:
                msg = f"Per-asset analysis FAILED for {symbol}: {result.get('error')}"
                logger.error(msg)
                await self._log(session, msg, category="error")
                reset_active_evaluation_context(eval_ctx_token)
                return {**result, "symbol": symbol, "elapsed_seconds": elapsed}

        # Pastikan analisis benar-benar tersimpan pada siklus/sesi saat ini
        data_port = get_analysis_data_port(session)
        analysis = (
            await data_port.get_latest_asset_analysis_entity(symbol=symbol, since=start_time - timedelta(seconds=15))
            if data_port is not None
            else None
        )

        if analysis:
            m = re.search(r"Market Regime:\s*([^\n]+)", extra_context or "")
            if m:
                analysis.market_regime_at_analysis = m.group(1).strip()
                await commit_session(session)

        analysis_id = analysis.id if analysis else None

        if analysis_id is None:
            logger.warning(
                f"Analysis for {symbol} completed but no AssetAnalysis found in DB. "
                "LLM may not have called submit_asset_analysis. Initiating multi-tier recovery..."
            )
            analysis = await self._recover_missing_analysis(
                session=session,
                symbol=symbol,
                user_message=user_message,
                result=result,
                active_client=active_client,
                system_prompt=system_prompt,
                dynamic_tools=dynamic_tools,
                start_time=start_time,
                prefetch_satisfied_tools=prefetch_satisfied_tools,
            )
            if analysis:
                analysis_id = analysis.id

        decision = analysis.decision if analysis else "UNKNOWN"
        confidence = analysis.confidence if analysis else 0.0

        decision, confidence = await self._post_process_analysis_verifications(
            session=session,
            symbol=symbol,
            analysis=analysis,
            decision=decision,
            confidence=confidence,
            raw_bundle_data=raw_bundle_data,
            active_client=active_client,
            effective_threshold=effective_threshold,
            specialist_biases=specialist_biases,
            specialist_confidence=specialist_confidence,
            specialist_trust=specialist_trust,
        )

        msg = f"Per-asset analysis complete: {symbol} → {decision} (conf={confidence:.2f}, {result['tool_calls_made']} tools, {result['turns']} turns, {elapsed:.1f}s)"
        logger.info(msg)
        await self._log(session, msg)

        try:
            return await finalize_single_asset_result(
                session=session,
                symbol=symbol,
                analysis=analysis,
                analysis_id=analysis_id,
                decision=decision,
                confidence=confidence,
                elapsed=elapsed,
                result=result,
                active_client=active_client,
                specialist_biases=specialist_biases,
                precomputed_bracket_options=precomputed_bracket_options,
            )
        finally:
            reset_active_evaluation_context(eval_ctx_token)


SingleAssetAnalysisMixin = SingleAssetAnalysisComponent
