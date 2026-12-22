# ==============================================================================
# File: analysis/fundamental_stage.py
# ==============================================================================

"""
Tahap Analisis Fundamental (Tahap 1).

Mengorkestrasi analisis makro AI tahap pertama (spesifikasi S7.1).
Membaca data makroekonomi, yield, kebijakan suku bunga, dan sentimen (VIX).
Menghasilkan FundamentalBrief yang digunakan oleh analisis Tahap 2.
"""

import asyncio
import json
import logging
from datetime import timedelta
from typing import Any, Callable, Optional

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
from monika.application.analysis.validators.fundamental_verifier import (
    verify_fundamental_brief as verify_fundamental_brief,
)
from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard
from monika.application.analytics.agent_performance_monitor import (
    compute_dynamic_escalation_threshold as compute_dynamic_escalation_threshold,
    get_currency_confidence_ceiling,
)
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.application.plugins.engine.hooks import PluginHook
from monika.application.plugins.project_hooks_loader import emit_lifecycle_hook_safe
from monika.domain.ports.runtime_ports import (
    commit_session as commit_session,
    create_llm_client,
    get_client_for_task,
    get_data_feed_circuit_breaker,
    get_db_session_scope,
    get_quantized_thinking_allocator_cls,
    truncate_to_budget,
)

create_client = create_llm_client
get_session = get_db_session_scope

logger = logging.getLogger("TradingAgent.FundamentalStage")

from monika.application.analysis.stages._fundamental_brief_lock import (
    fundamental_brief_singleflight,
    open_short_tx,
)
from monika.application.analysis.stages.fundamental_stage_escalation import (
    _fundamental_stage_escalation__maybe_escalate_brief,
)
from monika.application.analysis.stages.fundamental_stage_finalize import (
    _fundamental_stage_finalize__finalize_stage1_brief,
)
from monika.application.analysis.stages.fundamental_stage_helpers import (
    USER_MESSAGE as USER_MESSAGE,
    _classify_stage1_with_prompt as _classify_stage1_with_prompt,
    _compile_stage1_subrole_prompt,
    build_verified_empirical_anchors,
    logger,
    resolve_stage1_max_turns,
)


from monika.application.analysis.stages.fundamental_stage_debate_step import (
    _fundamental_stage_debate_step__run_stage1_debate_and_verifier,
)


from monika.application.analysis.stages.fundamental_stage_setup import (
    _fundamental_stage_setup__assemble_stage1_prompt_and_prefetch,
)


class FundamentalStage:
    """Eksekutor Tahap 1: Pembuatan Fundamental Brief."""

    def __init__(self, settings: dict):
        """
        Args:
            settings: Konfigurasi sistem dari load_settings().
        """
        self.settings = settings
        self.client = get_client_for_task("stage1_fundamental", settings)
        self.consent_callback: Optional[Callable[..., Any]] = None
        self.is_fallback_always_approved: Optional[Callable[[], bool]] = None

        # SOTA Quantized Thinking Budget Allocation (Guarantees prompt cache hit rate)
        try:
            q_cls = get_quantized_thinking_allocator_cls()
            raw_budget = getattr(self.client, "thinking_budget", None)
            if raw_budget and q_cls is not None:
                q_budget = q_cls.quantize(raw_budget)
                if hasattr(self.client, "set_thinking_budget"):
                    self.client.set_thinking_budget(q_budget)
                else:
                    self.client.thinking_budget = q_budget
        except Exception as q_err:
            logger.debug(f"Quantized thinking setup non-fatal: {q_err}")

    async def _run_macro_debate(self, session: Any, brief, prefetched_data: Optional[Any] = None) -> dict:
        """Menjalankan debate Bull/Bear/Judge macro via fundamental_debate module."""
        from monika.application.analysis.stages.fundamental_debate import run_macro_debate

        return await run_macro_debate(self, session, brief, prefetched_data)

    async def run(
        self,
        session: Any,
        forced: bool = False,
        weekend_btc_only_mode: bool = False,
        user_market_intel: Optional[list] = None,
    ) -> Optional[dict]:
        """
        Mengeksekusi analisis fundamental.

        Args:
            session: Sesi DB async.
            forced: Lewati pengecekan data usang (staleness) jika True.
            weekend_btc_only_mode: Batasi fokus hanya ke BTCUSD saat weekend.
            user_market_intel: Daftar Market Intelligence & Directives dari operator.

        Returns:
            Dict metrik hasil eksekusi agen atau None jika dibatalkan.
        """
        logger.info("Starting Fundamental Analysis Stage 1...")
        async with fundamental_brief_singleflight():
            return await self._run_under_lock(
                session=session,
                forced=forced,
                weekend_btc_only_mode=weekend_btc_only_mode,
                user_market_intel=user_market_intel,
            )

    async def _run_under_lock(
        self,
        session: Any,
        forced: bool = False,
        weekend_btc_only_mode: bool = False,
        user_market_intel: Optional[list] = None,
    ) -> Optional[dict]:
        start_time = clock.now()
        await emit_lifecycle_hook_safe(
            PluginHook.PRE_STAGE1, forced=forced, weekend_btc_only_mode=weekend_btc_only_mode
        )
        try:
            from monika.application.analysis.event_broadcaster import emit_analysis_event

            emit_analysis_event("analysis_step_start", {"step": "fundamental_brief", "stage": 1})
        except Exception as exc:
            logger.debug("FundamentalStage event broadcast skipped: %s", exc)

        # Inject Anti-Anchoring / Flip-Flop streak if available as dynamic component
        dynamic_system_notes = ""
        ctx_lines: list[str] = []
        current_utc_str = clock.now().strftime("%Y-%m-%d %H:%M UTC (%A)")
        sticky_currencies: dict[str, str] = {}
        async with open_short_tx(session) as setup_sess:
            data_port = get_analysis_data_port(setup_sess)
            try:
                key = f"anchoring_streak_alert_{clock.now().strftime('%Y%m%d_%H')}"
                streak_val = await data_port.get_system_config(key) if data_port is not None else None
                if streak_val:
                    streak_alerts = json.loads(streak_val)
                    if streak_alerts:
                        dynamic_system_notes = (
                            "\n\n[BEHAVIORAL WARNING]:\n"
                            + "\n".join(streak_alerts)
                            + "\nEnsure you evaluate fresh incoming data. If anchoring: do NOT duplicate prior cycle biases without new catalysts. If flip-flopping: beware of whipsaw noise; adopt a neutral stance unless a decisive new macro catalyst is confirmed."
                        )
            except Exception as e:
                logger.debug(f"Failed to load behavioral streak alerts: {e}")

            _setup = await self._assemble_stage1_prompt_and_prefetch(
                session=setup_sess,
                dynamic_system_notes=dynamic_system_notes,
                ctx_lines=ctx_lines,
            )
            actual_user_message = _setup["actual_user_message"]
            system_prompt = _setup["system_prompt"]
            effective_system_prompt = _setup["effective_system_prompt"]
            is_agentic = _setup["is_agentic"]
            extra_context = _setup["extra_context"]
            prefetched_json = _setup["prefetched_json"]
            prefetch_satisfied_tools = _setup["prefetch_satisfied_tools"]
            bundled_raw_data = _setup["bundled_raw_data"]

            # Check DataFeedCircuitBreaker status and inject warning if tripped
            try:
                feed_breaker = get_data_feed_circuit_breaker()
                if feed_breaker is not None and feed_breaker.is_tripped():
                    tripped = feed_breaker.get_tripped_feeds()
                    logger.warning(f"[FundamentalStage] Active data feed circuit breaker: {tripped}")
                    ctx_lines.append(
                        f"\n[DATA FEED CIRCUIT BREAKER ACTIVE]: Stale feeds detected ({list(tripped.keys())}). Prioritize capital preservation."
                    )
                    extra_context = "\n".join([line for line in ctx_lines if isinstance(line, str)])
            except Exception as e:
                logger.debug(f"Circuit breaker alert check non-fatal error: {e}")

            # Pre-compute sticky currency biases (held >=4 distinct cycles within last 7 days) to alert the model upfront
            try:
                sticky_currencies = await BriefContaminationGuard.get_sticky_currencies(setup_sess) or {}
                if sticky_currencies:
                    sticky_lines = "\n".join(
                        [
                            f"- {cur}: '{bias}' (held for 4+ consecutive cycles)"
                            for cur, bias in sticky_currencies.items()
                        ]
                    )
                    actual_user_message += (
                        f"\n\n[STICKY BIAS CONTEXT & ANCHORING REQUIREMENT]\n"
                        f"The following currencies are anchored across recent distinct cycles:\n{sticky_lines}\n"
                        f"If your analysis maintains ANY of these sticky biases, you MUST populate `bias_continuity_justification` "
                        f"in submit_fundamental_brief for EACH maintained currency with >= 15 characters and live numeric evidence "
                        f"from this cycle (price levels, yield bps, dates, or economic figures)."
                    )
            except Exception as _sticky_err:
                logger.warning(f"Sticky bias pre-computation error: {_sticky_err}")

            # Pre-compute and inject currency confidence ceilings from historical performance
            try:
                ceilings = await get_currency_confidence_ceiling(setup_sess)
                if ceilings:
                    ceiling_lines = "\n".join(
                        [f"- {cur}: max {conf:.2f}" for cur, conf in ceilings.items() if conf < 0.90]
                    )
                    if ceiling_lines:
                        actual_user_message += (
                            f"\n\n[CURRENCY CONFIDENCE CEILINGS (Historical Accuracy Bounds)]\n"
                            f"Historical calibration enforces maximum confidence caps for the following currencies:\n{ceiling_lines}\n"
                            f"Your `currency_confidence` in submit_fundamental_brief MUST NOT exceed these ceilings or the brief will be rejected."
                        )
            except Exception as _ceil_err:
                logger.debug(f"Confidence ceiling pre-computation non-fatal error: {_ceil_err}")

        # SOTA Context Compression: Apply LFSP (Lossless Financial Structural Projection)
        try:
            if isinstance(prefetched_json, str):
                compressed_json = truncate_to_budget(prefetched_json, max_tokens=3500)
            else:
                compressed_json = truncate_to_budget(json.dumps(prefetched_json, default=str), max_tokens=3500)
        except Exception:
            compressed_json = prefetched_json

        if not is_agentic:
            actual_user_message += f"\n\n[PRE-FETCHED DATA]\nThe following data has already been fetched for you to analyze. Do not re-fetch it unless you need different parameters:\n{compressed_json}"

        anchors_block = build_verified_empirical_anchors(bundled_raw_data)
        if anchors_block:
            actual_user_message += f"\n\n{anchors_block}"

        if weekend_btc_only_mode:
            weekend_context = (
                "\n\nWEEKEND MODE - CRYPTO FOCUS ONLY:\n"
                "Forex and commodity markets are closed. Only BTCUSD is active.\n"
                "Focus your analysis on: BTC-specific macro (Fed, DXY, VIX, risk sentiment, crypto funding rates).\n"
                "Skip: ECB, BOE, BOJ analysis. Skip: EUR/GBP/JPY/AUD/XAU bias (keep Friday baseline or neutral).\n"
                "Provide brief for BTCUSD only. Evaluate confidence realistically based on available data.\n"
                "Use minimal tool calls: get_vix, get_fedwatch_probabilities, get_news_digest, get_funding_rate only.\n"
                "You MUST invoke get_funding_rate to inspect perpetual futures positioning and sentiment.\n"
                'priced_in_assessment format for weekend: priced_in_assessment={"dominant_driver": "BTC weekend risk sentiment & Fed policy", "priced_in_score": 5, "sell_the_news_risk": "low", "retail_sentiment_percentile": 55.0, "funding_rate": 0.01}\n'
                'If USD bias is sticky over the weekend, you may justify: bias_continuity_justification={"USD": "Forex markets closed for weekend; Friday close reference at DXY 102.50 and 10Y yield 4.10% maintained."}'
            )
            actual_user_message += weekend_context

        if user_market_intel:
            intel_block = ["\n\n[OPERATOR MARKET INTELLIGENCE & DIRECTIVES]"]
            intel_block.append(
                "The human operator has recorded the following verified market intelligence and tactical directives."
            )
            intel_block.append(
                "You MUST incorporate these insights and directives into your macro reasoning and currency bias assessments:\n"
            )
            for item in user_market_intel:
                raw_syms = item.get("affected_symbols")
                if isinstance(raw_syms, list):
                    syms = ", ".join(raw_syms) or "ALL"
                else:
                    syms = str(raw_syms or "ALL")
                intel_block.append(
                    f"- ID #{item.get('id')} [{item.get('intel_type', '').upper()}]: {item.get('title')}"
                )
                intel_block.append(
                    f"  Directive: {item.get('directive', 'neutral')} | Scope: {syms} | Target Cycle: {item.get('target_cycle', 'continuous')}"
                )
                intel_block.append(f"  Summary: {item.get('summary')}")
                if item.get("full_content"):
                    intel_block.append(f"  Details: {item.get('full_content')[:500]}")
            actual_user_message += "\n".join(intel_block)

        actual_user_message += (
            f"\n\n[EXECUTION_METADATA]: Current date/time is {current_utc_str}. "
            f'Use this as ground truth for "now" â€” do not infer from tool timestamps alone.'
        )

        # IMP-9: Exponential backoff retry for transient API failures
        from monika.core.config.settings import get_analysis_config

        analysis_cfg = get_analysis_config(self.settings)
        max_retries = analysis_cfg.get("fundamental_max_retries", 3)
        base_delay = analysis_cfg.get("fundamental_retry_base_delay", 5)

        base_tools = WEEKEND_CRYPTO_MACRO_TOOLS if weekend_btc_only_mode else MACRO_ANALYSIS_TOOLS
        agent_prefetch_tools = set() if is_agentic else prefetch_satisfied_tools
        is_prefetch_healthy = bool(agent_prefetch_tools and CORE_STAGE1_PREFETCH_TOOLS.issubset(agent_prefetch_tools))

        if not is_prefetch_healthy and agent_prefetch_tools:
            missing_core = sorted(list(CORE_STAGE1_PREFETCH_TOOLS - agent_prefetch_tools))
            actual_user_message += (
                f"\n\n[PRE-FETCH ALERT]: The following core macro indicators could not be pre-fetched: {missing_core}. "
                f"Fallback tools remain available in your schema to fetch them if needed."
            )

        sticky_req_suffix = (
            f" Active sticky currencies requiring justification if maintained: "
            f"[{', '.join(f'{c}={b}' for c, b in sorted(sticky_currencies.items()))}]."
            if sticky_currencies
            else ""
        )
        actual_user_message += self._synthesis_requirements_block(sticky_req_suffix)

        if is_agentic:
            agentic_base = WEEKEND_CRYPTO_BUNDLED_TOOLS if weekend_btc_only_mode else MACRO_BUNDLED_TOOLS
            tools_to_use = minify_tool_definitions(agentic_base)
            actual_user_message += (
                "\n\n[AGENTIC EXECUTION DIRECTIVE]:\n"
                "Use high-efficiency bundle tools to gather macro context rapidly:\n"
                "- `get_macro_rates`: fetch policy rates, Treasury yields, yield spreads, CB expectations, and DXY.\n"
                "- `get_macro_sentiment`: fetch VIX, market regime, correlations, COT positioning, and retail sentiment.\n"
                "- `get_macro_events`: fetch high-impact calendar, news digest, and breaking news.\n"
                "- `get_crypto_context`: fetch crypto derivatives and funding rates.\n"
                "You can execute these bundle tools in Turn 1, then immediately synthesize and call `submit_fundamental_brief`."
            )
            stage1_max_turns = resolve_stage1_max_turns(
                self.settings,
                "stage1_fundamental",
                is_agentic=True,
                is_prefetch_healthy=is_prefetch_healthy,
            )
        else:
            # Health-Aware Conditional Tool Pruning:
            # When prefetch is 100% healthy, prune redundant read tools to force direct synthesis and eliminate turn exhaustion.
            # If any core tool failed during prefetch, preserve it in the schema as an operational fallback.
            pruned_tools = prune_stage1_tools(base_tools, prefetch_satisfied_tools)
            tools_to_use = minify_tool_definitions(pruned_tools)

            stage1_max_turns = resolve_stage1_max_turns(
                self.settings,
                "stage1_fundamental",
                is_agentic=False,
                is_prefetch_healthy=is_prefetch_healthy,
            )

        result = await self._run_stage1_llm_and_fallback(
            session=session,
            effective_system_prompt=effective_system_prompt,
            actual_user_message=actual_user_message,
            tools_to_use=tools_to_use,
            extra_context=extra_context,
            agent_prefetch_tools=agent_prefetch_tools,
            stage1_max_turns=stage1_max_turns,
            max_retries=max_retries,
            base_delay=base_delay,
            start_time=start_time,
        )
        return await self._run_stage1_post_llm(
            session=session,
            result=result,
            analysis_cfg=analysis_cfg,
            system_prompt=system_prompt,
            actual_user_message=actual_user_message,
            tools_to_use=tools_to_use,
            agent_prefetch_tools=agent_prefetch_tools,
            bundled_raw_data=bundled_raw_data,
            prefetched_json=prefetched_json,
            weekend_btc_only_mode=weekend_btc_only_mode,
            stage1_max_turns=stage1_max_turns,
            start_time=start_time,
        )

    @staticmethod
    def _synthesis_requirements_block(sticky_req_suffix: str) -> str:
        return (
            "\n\n[MANDATORY SYNTHESIS REQUIREMENTS FOR SUBMIT_FUNDAMENTAL_BRIEF]:\n"
            "1. Supply `key_drivers`: 2-4 concrete fundamental drivers.\n"
            "2. Supply `per_asset_macro_matrix`: Provide AssetMacroContext for major assets (EURUSD, GBPUSD, USDJPY, AUDUSD, XAUUSD, BTCUSD, XTIUSD) with distinct `structural_driver` and `tactical_catalyst`.\n"
            "3. Supply `asset_priced_in_scores`: Specific 1-10 priced-in scores per asset.\n"
            "4. Classify `yield_curve_regime` ('bull_steepener', 'bear_steepener', 'bull_flattener', 'bear_flattener', or 'neutral') and `systemic_liquidity_trend` ('expanding', 'contracting', or 'neutral').\n"
            '5. Supply `priced_in_assessment` (REQUIRED object): {"dominant_driver": "<driver>", "priced_in_score": <1-10>, "sell_the_news_risk": "low"|"medium"|"high", "cot_positioning_percentile": <0-100>, "retail_sentiment_percentile": <0-100>}.\n'
            f"6. Supply `bias_continuity_justification` (>= 15 chars with live numeric evidence) for EVERY maintained sticky bias.{sticky_req_suffix}\n"
            "7. Distinguish Dual-Horizon drivers (`horizon_short_1_3d` tactical 1-3d catalysts/DXY polarity vs `horizon_medium_1_4w` structural policy/liquidity cycle)."
        )

    async def _run_stage1_llm_and_fallback(
        self,
        *,
        session: Any,
        effective_system_prompt: Any,
        actual_user_message: str,
        tools_to_use: Any,
        extra_context: str,
        agent_prefetch_tools: set[str],
        stage1_max_turns: int,
        max_retries: int,
        base_delay: float,
        start_time: Any,
    ) -> dict[str, Any]:
        result: Optional[dict[str, Any]] = None
        last_error: Any = None
        for attempt in range(max_retries):
            try:
                result = await self.client.run_agent(
                    session=session,
                    system_prompt=effective_system_prompt,
                    user_message=actual_user_message,
                    tools=tools_to_use,
                    stage_name="fundamental",
                    extra_context=extra_context,
                    prefetch_satisfied_tools=agent_prefetch_tools,
                    max_tool_turns=stage1_max_turns,
                    task_role="stage1_fundamental",
                    domain_profile="trading",
                )
                if result and result.get("success"):
                    break
                last_error = result.get("error", "unknown error") if result else "empty agent response"

                # Don't retry on structural errors (only transient API overload; cap timeout retries to 1)
                error_str = str(last_error).lower()
                is_timeout_only = "timeout" in error_str and not any(
                    x in error_str for x in ("overloaded", "rate_limit", "529", "503")
                )
                if is_timeout_only and attempt >= 1:
                    logger.warning(f"Stage 1 timeout retry limit reached: {last_error}. Halting outer retries.")
                    break
                if any(x in error_str for x in ["overloaded", "rate_limit", "timeout", "529", "503"]):
                    delay = base_delay * (2**attempt)
                    logger.warning(
                        f"Stage 1 transient error (attempt {attempt + 1}/{max_retries}): {last_error}. Retrying in {delay}s..."
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.warning(f"Stage 1 non-transient error: {last_error}. No retry.")
                    break
            except Exception as e:
                last_error = str(e)
                error_str = last_error.lower()
                is_timeout_only = "timeout" in error_str and not any(
                    x in error_str for x in ("overloaded", "rate_limit")
                )
                if is_timeout_only and attempt >= 1:
                    logger.warning(f"Stage 1 timeout exception retry limit reached: {e}. Halting outer retries.")
                    break
                if any(x in error_str for x in ["overloaded", "rate_limit", "timeout"]):
                    delay = base_delay * (2**attempt)
                    logger.warning(
                        f"Stage 1 exception (attempt {attempt + 1}/{max_retries}): {e}. Retrying in {delay}s..."
                    )
                    await asyncio.sleep(delay)
                else:
                    raise

        final_result: dict[str, Any] = (
            result if result is not None else {"success": False, "error": last_error or "max retries exceeded"}
        )

        if not final_result["success"] and final_result.get("is_billing_error"):
            role_fallbacks = self.settings.get("llm", {}).get("task_roles", {}).get("stage1_fundamental", {})
            fallback_model = (
                role_fallbacks.get("billing_fallback")
                or role_fallbacks.get("fallback")
                or role_fallbacks.get("fallback_2")
                or role_fallbacks.get("fallback_3")
                or role_fallbacks.get("primary")
            )
            approved = False
            if self.is_fallback_always_approved is not None and self.is_fallback_always_approved():
                approved = True
            elif self.consent_callback is not None:
                logger.warning("Billing error detected. Requesting fallback consent...")
                approved = await self.consent_callback(
                    f"Saldo LLM utama habis (Fundamental Stage). Pindah ke model fallback ({fallback_model})?"
                )

            if approved:
                logger.info(f"Fallback approved. Switching to fallback client ({fallback_model})...")
                llm_cfg = dict(self.settings.get("llm") or {})
                task_roles_cfg = dict(llm_cfg.get("task_roles") or {})
                base_role_cfg = dict(task_roles_cfg.get("stage1_fundamental") or {})
                base_role_cfg["primary"] = fallback_model
                fallback_settings = {
                    **self.settings,
                    "llm": {
                        **llm_cfg,
                        "task_roles": {**task_roles_cfg, "stage1_fundamental": base_role_cfg},
                    },
                }
                fallback_client = get_client_for_task("stage1_fundamental", fallback_settings)

                messages = final_result.get("context_messages", [])
                if not messages:
                    messages = [
                        {
                            "role": "user",
                            "content": actual_user_message + "\n\n(Extra Context: " + (extra_context or "") + ")",
                        }
                    ]

                fallback_sys = _compile_stage1_subrole_prompt(
                    effective_system_prompt, "stage1_fundamental", fallback_client, fallback_settings
                )
                fallback_result = await fallback_client.run_agent_from_messages(
                    session=session,
                    system_prompt=fallback_sys,
                    messages=messages,
                    tools=tools_to_use,
                    max_tool_turns=stage1_max_turns,
                    stage_name="fundamental",
                    prefetch_satisfied_tools=agent_prefetch_tools,
                    task_role="stage1_fundamental",
                    domain_profile="trading",
                )

                if isinstance(fallback_result, dict) and fallback_result.get("success"):
                    final_result = fallback_result
        return final_result

    async def _run_stage1_post_llm(
        self,
        *,
        session: Any,
        result: dict[str, Any],
        analysis_cfg: dict[str, Any],
        system_prompt: Any,
        actual_user_message: str,
        tools_to_use: Any,
        agent_prefetch_tools: set[str],
        bundled_raw_data: Any,
        prefetched_json: Any,
        weekend_btc_only_mode: bool,
        stage1_max_turns: int,
        start_time: Any,
    ) -> Optional[dict]:
        elapsed = (clock.now() - start_time).total_seconds()
        if not result["success"]:
            msg = f"Stage 1 FAILED after {elapsed:.1f}s: {result.get('error')}"
            logger.error(msg)
            async with open_short_tx(session) as fb_sess:
                await self._log(fb_sess, msg, category="error")
                if self.settings.get("analysis", {}).get("enable_fallback_brief", True):
                    if not prefetched_json:
                        try:
                            bundler = Stage1DataBundler(fb_sess, self.settings)
                            prefetch_res = await bundler.prefetch_all_data()
                            if isinstance(prefetch_res, tuple) and len(prefetch_res) >= 1:
                                prefetched_json = prefetch_res[0]
                            elif isinstance(prefetch_res, str):
                                prefetched_json = prefetch_res
                        except Exception as pf_err:
                            logger.warning(f"Fallback prefetch failed: {pf_err}")
                    brief = await self._generate_deterministic_fallback_brief(
                        fb_sess, prefetched_json, weekend_btc_only_mode
                    )
                    if brief:
                        result["success"] = True
                        result["is_deterministic_fallback"] = True
                        result["brief_id"] = brief.id
                        result["tool_calls_made"] = result.get("tool_calls_made", 0)
                        result["turns"] = result.get("turns", 0)
                    else:
                        return result
                else:
                    return result

        # Verifikasi brief berhasil disubmit ke DB dalam cycle saat ini (anti-stale gating)
        async with open_short_tx(session) as post_sess:
            data_port = get_analysis_data_port(post_sess)
            macro_port = get_macro_data_port(post_sess)
            brief = (
                await data_port.get_latest_fundamental_brief_entity(since=start_time - timedelta(seconds=10))
                if data_port is not None
                else None
            )

            if brief is None and not result.get("is_deterministic_fallback"):
                logger.warning(
                    "LLM run completed but no fresh brief was saved. Generating deterministic fallback brief."
                )
                if self.settings.get("analysis", {}).get("enable_fallback_brief", True):
                    if not prefetched_json:
                        try:
                            bundler = Stage1DataBundler(post_sess, self.settings)
                            prefetch_res = await bundler.prefetch_all_data()
                            if isinstance(prefetch_res, tuple) and len(prefetch_res) >= 1:
                                prefetched_json = prefetch_res[0]
                            elif isinstance(prefetch_res, str):
                                prefetched_json = prefetch_res
                        except Exception as pf_err:
                            logger.warning(f"Fallback prefetch failed: {pf_err}")
                    brief = await self._generate_deterministic_fallback_brief(
                        post_sess, prefetched_json, weekend_btc_only_mode
                    )
                    if brief:
                        result["success"] = True
                        result["is_deterministic_fallback"] = True
                        result["brief_id"] = brief.id
                        result["tool_calls_made"] = result.get("tool_calls_made", 0)
                        result["turns"] = result.get("turns", 0)

            # Run macro debate before escalation so debate contradictions can trigger escalation to frontier model
            brief, _debate_outcome, verifier_result = await self._run_stage1_debate_and_verifier(
                session=post_sess,
                brief=brief,
                result=result,
                analysis_cfg=analysis_cfg,
                data_port=data_port,
                prefetched_json=prefetched_json,
                weekend_btc_only_mode=weekend_btc_only_mode,
            )
            brief, result, escalated = await self._maybe_escalate_brief(
                session=post_sess,
                brief=brief,
                result=result,
                analysis_cfg=analysis_cfg,
                _debate_outcome=_debate_outcome,
                verifier_result=verifier_result,
                data_port=data_port,
                macro_port=macro_port,
                system_prompt=system_prompt,
                actual_user_message=actual_user_message,
                tools_to_use=tools_to_use,
                prefetch_satisfied_tools=agent_prefetch_tools,
                weekend_btc_only_mode=weekend_btc_only_mode,
                stage1_max_turns=stage1_max_turns,
                start_time=start_time,
            )
            final_brief = await self._finalize_stage1_brief(
                session=post_sess,
                brief=brief,
                result=result,
                analysis_cfg=analysis_cfg,
                data_port=data_port,
                system_prompt=system_prompt,
                actual_user_message=actual_user_message,
                bundled_raw_data=bundled_raw_data,
                prefetched_json=prefetched_json,
                weekend_btc_only_mode=weekend_btc_only_mode,
                _debate_outcome=_debate_outcome,
                start_time=start_time,
                escalated=escalated,
            )
        await emit_lifecycle_hook_safe(PluginHook.POST_STAGE1, result=final_brief, escalated=escalated)
        return final_brief

    async def _log(self, session: Any, description: str, category: str = "analysis") -> None:
        """Mencatat aktivitas ke `activity_log`."""
        try:
            mem_port = get_memory_store_port(session)
            if mem_port is not None:
                await mem_port.log_activity({"category": category, "description": description, "actor": "system"})
        except Exception as e:
            logger.debug(f"Activity log write failed (non-fatal): {e}")

    async def _generate_deterministic_fallback_brief(
        self, session: Any, prefetched_data: Any, weekend_btc_only_mode: bool = False
    ) -> Optional[Any]:
        """Generate deterministic baseline brief via fundamental_fallback module."""
        from monika.application.analysis.stages.fundamental_fallback import generate_deterministic_fallback_brief

        return await generate_deterministic_fallback_brief(self, session, prefetched_data, weekend_btc_only_mode)

    async def patch_brief(
        self,
        session: Any,
        catalyst_text: str,
        catalyst_type: str = "breaking_news",
        affected_currencies: Optional[list[str]] = None,
    ) -> Optional[Any]:
        """Surgical Macro Delta Revision (Tier 2)."""
        from monika.application.analysis.stages.fundamental_fallback import patch_brief

        async with fundamental_brief_singleflight():
            async with open_short_tx(session) as patch_sess:
                return await patch_brief(self, patch_sess, catalyst_text, catalyst_type, affected_currencies)

    async def _assemble_stage1_prompt_and_prefetch(self, *args: Any, **kwargs: Any) -> Any:
        return await _fundamental_stage_setup__assemble_stage1_prompt_and_prefetch(self, *args, **kwargs)

    async def _run_stage1_debate_and_verifier(self, *args: Any, **kwargs: Any) -> Any:
        return await _fundamental_stage_debate_step__run_stage1_debate_and_verifier(self, *args, **kwargs)

    async def _maybe_escalate_brief(self, *args: Any, **kwargs: Any) -> Any:
        return await _fundamental_stage_escalation__maybe_escalate_brief(self, *args, **kwargs)

    async def _finalize_stage1_brief(self, *args: Any, **kwargs: Any) -> Any:
        return await _fundamental_stage_finalize__finalize_stage1_brief(self, *args, **kwargs)
