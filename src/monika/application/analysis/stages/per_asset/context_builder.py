# ==============================================================================
# File: analysis/stages/per_asset/context_builder.py
# ==============================================================================

import asyncio
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Union

import monika.core.primitives.clock as clock
from monika.core.config.risk_defaults import DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE, DEFAULT_MAX_CONFLUENCE_SCORE
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.notifier import get_notifier
from monika.domain.ports.runtime_ports import (
    build_tiered_prompt,
    get_cache_breakpoint_manager_cls,
    get_read_session_scope,
    get_universal_execution_discipline,
)


def _get_clock():
    return clock


_STAGE2_SYNERGY_AND_EXECUTION_RULES = (
    "\nINSTITUTIONAL SYNERGY, SPATIAL BOUNDS & ZERO-ARITHMETIC BRACKET PROTOCOL:\n"
    '- ZERO-ARITHMETIC BRACKET ADOPTION (`adopted_bracket`): When proposing `BUY` or `SELL`, pass `adopted_bracket="LONG_OPTION_A"` (for `BUY`) or `adopted_bracket="SHORT_OPTION_B"` (for `SELL`) from the pre-computed `DETERMINISTIC INVARIANT ENGINE` block so verified `entry_condition`, `stop_loss`, and `take_profit` are populated automatically without mental floating-point arithmetic errors (or call `calculate_position_size` with exact entry, stop_loss, and take_profit FIRST).\n'
    "- DETERMINISTIC REGIME & SYNERGY EXECUTION RULES:\n"
    "  * `EQUILIBRIUM_DEAD_ZONE_CHOP` (`0.40 <= pos <= 0.60` with 3-bar H4 displacement `< 0.25x ATR`) -> `WAIT`.\n"
    "  * `PREMIUM_DISTRIBUTION_ZONE` (`pos >= 0.62` without `>= 1.25x ATR` runaway impulse) -> institutional Premium value zone favoring `SELL` (`[SHORT_OPTION_B]`); DO NOT market-chase BUY at the range ceiling.\n"
    "  * `BULLISH_IMPULSE_BREAKOUT` / `BEARISH_IMPULSE_BREAKOUT` (`|3-bar H4 impulse| >= 1.25x ATR` at range extreme) -> Engine 1 Trend Continuation (never fade an active `>= 1.25x ATR` H4 breakout).\n"
    "  * `CROWDED_TECH_SENT_TRAP_VS_MACRO` (`technical == sentiment != macro`) -> 71.4% empirical reversal trap; favor the `macro` specialist direction.\n"
    "  * `DISCOUNT_ACCUMULATION_ZONE` (`pos <= 0.38`) -> institutional Discount value zone favoring `BUY` (`[LONG_OPTION_A]`).\n"
    "- SPECIALIST SYNERGY & CROWDING STATE:\n"
    "  1. Uncrowded Institutional Synergy (`Tech == Macro` and `Sentiment != Tech`): Prioritize execution when `Technical` and `Macro` specialists agree while `Sentiment` is uncrowded (neutral or contrarian) within valid spatial bounds (`pos <= 0.85` for `BUY`, `pos >= 0.15` for `SELL`).\n"
    "  2. Equilibrium Continuation (`0.35 < pos < 0.65`): Allow `BUY` or `SELL` when `Technical == Macro` (or strong structural confluence `>= 10`) and H4/H1 momentum aligns; output `WAIT` if `Technical != Macro` or if structure is directionless chop (`ADX < 20`).\n"
    "  3. Crowded 3-of-3 Exhaustion (`CROWDED_UNANIMOUS_EXHAUSTION`) & Spatial Anti-Chasing: Empirical data proves 3/3 unanimous bearish (`all 3 == bearish`) at `pos <= 0.45` reverses upward `72.7%` of the time, and 3/3 unanimous bullish (`all 3 == bullish`) at `pos >= 0.55` reverses downward `80.0%` of the time. When `CROWDED_UNANIMOUS_EXHAUSTION` is active (`pos <= 0.45` for unanimous bearish or `pos >= 0.55` for unanimous bullish), PROHIBIT trend-chasing market entries in the unanimous direction (output `WAIT` in mid-range `0.30 < pos < 0.70`, or contrarian fade ONLY at deep extremes `pos <= 0.30` for `BUY` / `pos >= 0.70` for `SELL`). NEVER chase `BUY` at `pos > 0.85` or `SELL` at `pos < 0.15` unless price broke out of the 20-day range.\n"
    "\nCRITICAL MANDATORY REQUIREMENT:\n"
    '- If proposing BUY or SELL: adopt `adopted_bracket="LONG_OPTION_A"` or `"SHORT_OPTION_B"` (or call `calculate_position_size` FIRST before submitting). Direct unverified BUY/SELL is blocked by TradeStopGate.\n'
    "- For BUY or SELL decisions, you MUST supply ALL 9 execution fields in `submit_asset_analysis` (or let `adopted_bracket` populate the price levels):\n"
    "  1. `stop_loss` (float)\n"
    "  2. `take_profit` (float)\n"
    "  3. `invalidation` (detailed string >= 40 chars with specific price level)\n"
    "  4. `invalidation_price` (float level)\n"
    "  5. `invalidation_direction` ('above' or 'below')\n"
    "  6. `entry_condition` (dict e.g. {'type': 'market', 'detail': '...'})\n"
    "  7. `reevaluation_trigger` (dict e.g. {'type': 'price_level', 'symbol': '{SYMBOL}', 'price': ..., 'detail': '...'})\n"
    f"  8. `confluence_score` (integer 0-{DEFAULT_MAX_CONFLUENCE_SCORE})\n"
    "  9. `priced_in_score` (integer 1-10)\n"
    "- If concluding WAIT on Turn 1: cite the pre-loaded SMC zones, Dealing Range position, and H4 displacement impulse directly from the bundle (only call `get_smc_zones` or `get_structure_breaks` if the pre-fetched bundle is absent).\n"
    "- You MUST conclude your analysis by invoking the `submit_asset_analysis` tool with your decision (buy/sell/wait/avoid) "
    'and full structured parameters for {SYMBOL} (ensure argument "symbol": "{SYMBOL}" is included).\n'
    "DO NOT output conversational text or a markdown-only response before calling the tool. Call 'submit_asset_analysis' directly as your final action."
)

from monika.application.analysis.stages.per_asset.context_blocks import _context_blocks__build_stage2_context_blocks
from monika.application.analysis.stages.per_asset.context_helpers import (
    SPECIALIST_PROMPTS,
    SYMBOL_TO_COT,
    SYSTEM_PROMPT_STATIC,
    SYSTEM_PROMPT_TEMPLATE,
    _compose_skill,
    _flatten_system_prompt,
    _format_stage2_synergy_and_execution_rules,
    _render_specialist_prompt,
    get_cot_code_for_symbol,
    get_dynamic_micro_skills,
    logger,
)


from monika.application.analysis.stages.per_asset.context_data_fetch import (
    _context_data_fetch__fetch_dynamic_micro_lessons,
    _context_data_fetch__fetch_previous_analysis,
    _context_data_fetch__compute_final_threshold_note,
    _context_data_fetch__fetch_precomputed_data,
    _context_data_fetch__get_performance_context,
    _context_data_fetch__build_user_message,
    _context_data_fetch__build_trimmed_user_message,
)


class ContextBuilderComponent:
    """Mixin untuk menyusun prompt, konteks, dan bundle data Tahap 2."""

    settings: Dict[str, Any]
    always_open_assets: set[str]
    _fetch_stage1_confidence: Any

    async def _fetch_stage2_bundle(
        self, session: Any, symbol: str, cot_code: str
    ) -> tuple[Optional[str], dict, bool, str]:
        """Mengambil data bundle prefetch untuk Stage 2 dan menyusun panduan urutan tool."""
        raw_bundle_data: dict = {}
        data_bundle = None
        bundle_success = False
        try:
            from monika.application.analysis.prefetch.stage2_prefetcher import Stage2DataBundler

            if not hasattr(self, "_shared_macro_cache") or self._shared_macro_cache is None:
                self._shared_macro_cache = {}
            bundler = Stage2DataBundler(session, self.settings, shared_global_cache=self._shared_macro_cache)
            data_bundle, raw_bundle_data = await bundler.fetch_bundle(symbol, cot_code=cot_code or None)
            bundle_success = bool(data_bundle) and len(data_bundle) > 500
        except Exception as e:
            logger.warning(f"[{symbol}] Pre-bundling failed: {e}")
            bundle_success = False

        tool_order_guidance = (
            "BASELINE DATA AVAILABLE in [PRE-FETCHED DATA] block above (OHLCV, Indicators, SMC, ATR, ADR, and News). "
            "Do NOT invoke duplicate read tools for data already provided in the context. "
            "EXECUTION PIPELINE: "
            "1. For BUY/SELL: Ensure R:R >= 1.5 and SL >= 1.0x ATR. You may call 'calculate_position_size' or supply entry_price, stop_loss, and take_profit directly in 'submit_asset_analysis' for automatic verified sizing. "
            "2. For WAIT: Call 'submit_asset_analysis' immediately with decision='wait' and clear rationale."
            if bundle_success
            else "PHASE 0-3: MANDATORY tool execution sequence prior to confluence scoring:\n"
            "0. get_open_positions() + get_risk_state()\n"
            "1. get_market_session\n"
            "2. get_fundamental_brief\n"
            '3. get_technical_indicators(timeframe="D1")\n'
            '4. get_structure_breaks(timeframe="D1")\n'
            '5. get_technical_indicators(timeframe="H4")\n'
            '6. get_price_history(timeframe="H4")\n'
            '7. get_atr(timeframe="H4")\n'
            '8. get_swing_points(timeframe="H4")\n'
            '9. get_structure_breaks(timeframe="H4")\n'
            '10. get_smc_zones(timeframe="H4")\n'
            '11. get_fibonacci_levels(timeframe="H4")\n'
            "12. get_dxy()\n"
            "13. get_vix()\n"
            "14. get_cot_report() (if applicable)"
        )
        return data_bundle, raw_bundle_data, bundle_success, tool_order_guidance

    def _compose_stage2_system_prompt(
        self,
        symbol: str,
        cot_code: Optional[str],
        effective_threshold: int,
        tool_order_guidance: str,
        detected_regime: Optional[str] = None,
        active_playbook: Optional[str] = None,
    ) -> tuple[tuple[str, str] | str, Optional[dict]]:
        """Compose system prompt: prioritize skill files, fallback to inline template."""
        _min_rr_val = self.settings.get("trading", {}).get("risk", {}).get("min_rr_ratio", 1.5)
        soul_prefix: str = ""
        if _compose_skill is not None and callable(_compose_skill):
            try:
                # Canonical universal skills for 100% byte-for-byte static KV-cache hit across all universe symbols
                skill_names = [
                    "adjudication_framework",
                    "smc_ict_playbook",
                    "market_dynamics_framework",
                    "commodity_analysis",
                    "crypto_analysis",
                    "liquidity_and_macro_edge",
                    "post_event_orderflow_absorption",
                    "risk_management_principles",
                    "session_timing_rules",
                ]

                if self.settings.get("trading", {}).get("caveman_mode", False):
                    skill_names.append("caveman_mode")

                skill_content = _compose_skill(
                    *skill_names,
                    symbol="the target asset",
                    SYMBOL="the target asset",
                    cot_code="the asset COT code",
                    effective_threshold="the required threshold",
                    min_rr_ratio=str(_min_rr_val),
                    tool_order_guidance="Refer to [AVAILABLE TOOLS] for targeted hypothesis verification.",
                )
                skill_content = skill_content.replace(
                    "{tool_order_guidance}", "Refer to [AVAILABLE TOOLS] for targeted hypothesis verification."
                )
                # Gunakan target generik pada static skill agar 100% cache-hit lintas seluruh simbol
                skill_content = (
                    skill_content.replace("{SYMBOL}", "the target asset")
                    .replace("{symbol}", "the target asset")
                    .replace("{cot_code}", "the asset COT code")
                    .replace("{effective_threshold}", "the required threshold")
                )

                role_header = (
                    "You are an elite quantitative and technical trading strategist specializing in Smart Money Concepts (SMC/ICT), "
                    "multi-timeframe structure, liquidity dynamics, and macro-confluence across Forex, Commodities (Gold, Crude Oil), and Crypto."
                )

                soul_prefix = ""
                try:
                    from monika.application.analysis.memory.layered_memory import LayeredMemoryManager

                    soul_id = LayeredMemoryManager(self.settings).get_identity()
                    if soul_id:
                        soul_prefix = f"{soul_id}\n\n---\n\n"
                except Exception as soul_err:
                    logger.debug(f"Stage 2 Layer 0 soul load failed: {soul_err}")

                cbm_cls = get_cache_breakpoint_manager_cls()
                anchor = cbm_cls.CANONICAL_TIER0_ANCHOR.strip() if cbm_cls is not None else ""
                discipline_block = get_universal_execution_discipline()
                static_system_prompt = (
                    f"{anchor}\n\n---\n\n{soul_prefix}{role_header}\n\n{discipline_block}\n\n" + skill_content
                )

                # Dynamic micro-playbook and symbol-specific context
                dynamic_micro_block = ""
                try:
                    gdms = get_dynamic_micro_skills
                    if gdms is None:
                        from monika.application.skills.loader import get_dynamic_micro_skills as gdms
                    active_micro_skills = gdms(
                        symbol,
                        {"regime": detected_regime or "", "active_playbook": active_playbook or ""},
                    )
                    extra_playbooks = [s for s in active_micro_skills if s not in skill_names]
                    if extra_playbooks:
                        extra_content = _compose_skill(*extra_playbooks, symbol=symbol, SYMBOL=symbol)
                        dynamic_micro_block = f"\n=== DYNAMIC MICRO-PLAYBOOK ({symbol}) ===\n{extra_content}\n=== END MICRO-PLAYBOOK ===\n"
                except Exception as d_err:
                    logger.debug(f"Dynamic micro-playbook assembly non-fatal for {symbol}: {d_err}")

                from monika.application.analysis.prompt.risk_contract import build_risk_contract

                risk_contract = build_risk_contract(symbol, self.settings)
                risk_contract_block = risk_contract.render_prompt_contract()

                from monika.application.analysis.prompt.prompt_compiler import (
                    render_ssot_parameter_block,
                    resolve_prompt_ssot_params,
                )

                ssot_param_block = render_ssot_parameter_block(
                    resolve_prompt_ssot_params(self.settings, symbol=symbol),
                    domain_profile="trading",
                )

                dynamic_system_prompt = (
                    f"\n\n=== CURRENT ANALYSIS TARGET (Updated per invocation — use these exact values, "
                    f"NOT template examples) ===\n"
                    f"Symbol: {symbol}\n"
                    f"COT Code: {cot_code or 'N/A'}\n"
                    f"Effective Confluence Threshold: {effective_threshold}/{DEFAULT_MAX_CONFLUENCE_SCORE}\n"
                    f"Tool Guidance: {tool_order_guidance}\n"
                    f"{risk_contract_block}"
                    f"{ssot_param_block}\n"
                    f"{dynamic_micro_block}"
                    f"=== END TARGET INFO ===\n"
                )
                tp = build_tiered_prompt(
                    tier1_identity=static_system_prompt, tier2_domain="", tier3_runtime=dynamic_system_prompt
                )
                return tp.compile_tuple(), None
            except (FileNotFoundError, Exception) as skill_err:
                logger.error(f"CRITICAL: Skill compose failed for {symbol}: {skill_err}")
                try:
                    notifier = get_notifier()
                    if notifier is not None:
                        if not hasattr(self, "_bg_tasks"):
                            self._bg_tasks: set[asyncio.Task[Any]] = set()
                        _t = asyncio.create_task(
                            notifier.send_critical(
                                f"[DARURAT] <b>Skill Load Failure (ABORT)</b>\nStage 2 skill composition failed for {symbol}: {skill_err}\nExecution aborted for safety."
                            )
                        )
                        self._bg_tasks.add(_t)
                        _t.add_done_callback(self._bg_tasks.discard)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
                failure_policy = self.settings.get("trading", {}).get("on_skill_load_failure", "abort")
                if failure_policy == "abort":
                    abort_res = {
                        "success": True,
                        "symbol": symbol,
                        "decision": "wait",
                        "confidence": 0.0,
                        "rationale": f"ABORT: Skill composition failed ({skill_err}). Safety policy prevented trade execution without complete playbook.",
                        "elapsed_seconds": 0,
                    }
                    return "", abort_res
                fallback_static = f"{soul_prefix}{SYSTEM_PROMPT_STATIC}"
                fallback_dynamic = (
                    f"\n\n=== CURRENT ANALYSIS TARGET ===\n"
                    f"Symbol: {symbol}\n"
                    f"COT Code: {cot_code or 'N/A'}\n"
                    f"Effective Confluence Threshold: {effective_threshold}/{DEFAULT_MAX_CONFLUENCE_SCORE}\n"
                    f"Minimum R:R Ratio (Intraday Range Strategy): {_min_rr_val}\n"
                    f"=== END TARGET INFO ===\n"
                )
                tp = build_tiered_prompt(
                    tier1_identity=fallback_static, tier2_domain="", tier3_runtime=fallback_dynamic
                )
                return tp.compile_tuple(), None
        else:
            fallback_static = SYSTEM_PROMPT_STATIC
            fallback_dynamic = (
                f"\n\n=== CURRENT ANALYSIS TARGET ===\n"
                f"Symbol: {symbol}\n"
                f"COT Code: {cot_code or 'N/A'}\n"
                f"Effective Confluence Threshold: {effective_threshold}/{DEFAULT_MAX_CONFLUENCE_SCORE}\n"
                f"Minimum R:R Ratio (Intraday Range Strategy): {_min_rr_val}\n"
                f"=== END TARGET INFO ===\n"
            )
            return (fallback_static, fallback_dynamic), None

    async def _build_stage2_context_blocks(self, *args: Any, **kwargs: Any) -> Any:
        return await _context_blocks__build_stage2_context_blocks(self, *args, **kwargs)

    async def _fetch_dynamic_micro_lessons(self, *args: Any, **kwargs: Any) -> Any:
        return await _context_data_fetch__fetch_dynamic_micro_lessons(self, *args, **kwargs)

    async def _fetch_previous_analysis(self, *args: Any, **kwargs: Any) -> Any:
        return await _context_data_fetch__fetch_previous_analysis(self, *args, **kwargs)

    async def _compute_final_threshold_note(self, *args: Any, **kwargs: Any) -> Any:
        return await _context_data_fetch__compute_final_threshold_note(self, *args, **kwargs)

    async def _fetch_precomputed_data(self, *args: Any, **kwargs: Any) -> Any:
        return await _context_data_fetch__fetch_precomputed_data(self, *args, **kwargs)

    async def _get_performance_context(self, *args: Any, **kwargs: Any) -> Any:
        return await _context_data_fetch__get_performance_context(self, *args, **kwargs)

    def _build_user_message(self, *args: Any, **kwargs: Any) -> Any:
        return _context_data_fetch__build_user_message(self, *args, **kwargs)

    def _build_trimmed_user_message(self, *args: Any, **kwargs: Any) -> Any:
        return _context_data_fetch__build_trimmed_user_message(self, *args, **kwargs)


class ContextBuilder(ContextBuilderComponent):
    """Component for building prompts and stage context via composition (H-1)."""

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}


ContextBuilderMixin = ContextBuilderComponent
