import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional

logger = logging.getLogger("TradingAgent.FundamentalStage")

if TYPE_CHECKING:
    from monika.application.analysis.stages.fundamental_stage import FundamentalStage


import monika.core.primitives.clock as clock
from monika.application.analysis.prefetch.stage1_prefetcher import (
    CORE_STAGE1_PREFETCH_TOOLS,
    Stage1DataBundler,
    prune_stage1_tools,
)
from monika.application.analysis.prefetch.council_macro_context import (
    build_council_macro_and_timesfm_context,
    format_council_macro_context_text,
)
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

from monika.application.analysis.stages.fundamental_stage_helpers import (
    FALLBACK_SYSTEM_PROMPT,
    MANDATORY_RULES_PREFIX,
    USER_MESSAGE,
    _compose,
    logger,
)


async def _fundamental_stage_setup__assemble_stage1_prompt_and_prefetch(
    self: "FundamentalStage",
    *,
    session: Any,
    dynamic_system_notes: str,
    ctx_lines: list,
) -> dict:
    actual_user_message: str = USER_MESSAGE
    # SOTA Cache-Optimized 4-Tier Prompt Assembly with Canonical Tier-0 Anchor (>= 4,150 tokens)
    try:
        from monika.application.analysis.memory.layered_memory import LayeredMemoryManager
        from monika.application.analysis.prompt.prompt_assembler import PromptAssembler

        core_memory = await LayeredMemoryManager(self.settings).get_core_memory(session)
        assembler = PromptAssembler(self.settings)
        is_agentic = bool(self.settings.get("analysis", {}).get("agentic", {}).get("enabled", True))
        if is_agentic:
            s1_model = str(getattr(self.client, "model", None) or getattr(self.client, "model_name", None) or "")
            s1_prov = str(getattr(self.client, "provider_name", None) or getattr(self.client, "provider", None) or "")
            agentic_sys, agentic_user = assembler.assemble_stage1_agentic(
                core_memory=core_memory,
                behavioral_alert=dynamic_system_notes,
                model_name=s1_model,
                provider_name=s1_prov,
                task_role="stage1_fundamental",
            )
            system_prompt = agentic_sys
            effective_system_prompt = agentic_sys
            actual_user_message = agentic_user
        else:
            static_sys, dynamic_notes = assembler.assemble_stage1_system_tuple(
                core_memory=core_memory, behavioral_alert=dynamic_system_notes, pad_for_prefix_cache=True
            )
            system_prompt = static_sys
            effective_system_prompt = (static_sys, dynamic_notes) if dynamic_notes else static_sys
            actual_user_message = USER_MESSAGE
    except Exception as pa_err:
        is_agentic = False
        logger.warning(f"PromptAssembler fallback due to: {pa_err}")
        # Fallback jika skill loader atau PromptAssembler mengalami kendala
        if _compose is not None:
            try:
                skills_to_load = ["macro_analysis_framework", "market_dynamics_framework"]
                skills_content = _compose(*skills_to_load)
                system_prompt = MANDATORY_RULES_PREFIX + skills_content
            except Exception:
                system_prompt = MANDATORY_RULES_PREFIX + FALLBACK_SYSTEM_PROMPT
        else:
            system_prompt = MANDATORY_RULES_PREFIX + FALLBACK_SYSTEM_PROMPT

        try:
            from monika.application.analysis.memory.layered_memory import LayeredMemoryManager

            soul_identity = LayeredMemoryManager(self.settings).get_identity()
            if soul_identity:
                system_prompt = f"{soul_identity}\n\n---\n\n{system_prompt}"
        except Exception as exc:
            logger.debug("Failed to load LayeredMemoryManager identity: %s", exc)

        try:
            cbm_cls = get_cache_breakpoint_manager_cls()
            if cbm_cls is not None:
                model_name = getattr(self.client, "model", "")
                min_cache_chars = cbm_cls.get_min_cacheable_chars(model_name)
                if len(system_prompt) < min_cache_chars:
                    system_prompt = f"{system_prompt}\n\n{cbm_cls.CANONICAL_INVARIANT_RULES.strip()}"
        except Exception as exc:
            logger.debug("Failed to append cache breakpoint invariant rules: %s", exc)

        effective_system_prompt = (system_prompt, dynamic_system_notes) if dynamic_system_notes else system_prompt

    # Record start timestamp
    await self._log(session, "Starting Stage 1: Fundamental Brief generation")

    current_utc_str = clock.now().strftime("%Y-%m-%d %H:%M UTC (%A)")
    if not is_agentic or not actual_user_message:
        actual_user_message = USER_MESSAGE
    # Fetch factor effectiveness as extra context for Stage 1
    extra_context = None
    ctx_lines = []
    # Dynamic performance notes loaded into user message (preserves static system prompt KV-cache)
    try:
        from monika.application.skills.unified_runtime import get_skills_runtime

        skills_runtime = get_skills_runtime()
        p_notes = skills_runtime.load_skill_content("performance_notes")
        if p_notes and len(p_notes.strip()) > 20:
            ctx_lines.append(f"\n--- HISTORICAL PERFORMANCE DIRECTIVES ---\n{p_notes.strip()}")
        f_notes = skills_runtime.load_skill_content("fundamental_performance_notes")
        if f_notes and len(f_notes.strip()) > 20:
            ctx_lines.append(f"\n--- FUNDAMENTAL PERFORMANCE EVALUATION ---\n{f_notes.strip()}")
    except Exception as p_err:
        logger.debug(f"Dynamic performance notes load failed (non-fatal): {p_err}")
    try:
        from monika.application.analytics.analysis_tracker import compute_factor_effectiveness

        factor_data = await compute_factor_effectiveness(session, days_back=30)

        total_analyzed = factor_data.get("total_trades_analyzed")
        if not factor_data.get("insufficient_data") and isinstance(total_analyzed, int) and total_analyzed >= 15:
            factors = factor_data.get("factor_effectiveness", {})
            strong = [(k, v) for k, v in factors.items() if v.get("assessment") == "STRONG_PREDICTOR"]
            negative = [(k, v) for k, v in factors.items() if v.get("assessment") == "NEGATIVE_PREDICTOR"]

            if strong or negative:
                ctx_lines.append("\n--- LIVE TRADING PERFORMANCE CONTEXT (Last 30 Days) ---")
                ctx_lines.append(f"Analyzed {total_analyzed} closed trades.")

                if strong:
                    ctx_lines.append("Historically reliable confluence factors (weight these higher):")
                    for k, v in strong[:4]:
                        ctx_lines.append(f"  + {k.replace('_', ' ')}: {v['win_rate']:.0f}% WR ({v['total']} trades)")

                if negative:
                    ctx_lines.append("Historically weak/negative factors (be cautious when ONLY these apply):")
                    for k, v in negative[:3]:
                        ctx_lines.append(f"  - {k.replace('_', ' ')}: {v['win_rate']:.0f}% WR ({v['total']} trades)")
    except Exception as e:
        logger.debug(f"Factor effectiveness fetch for Stage 1 failed (non-fatal): {e}")

    # Fetch Market Chronicle (Persistent Long-term Memory)
    try:
        from monika.application.analysis.memory.chronicle_writer import ChronicleWriter

        chronicle_ctx = await ChronicleWriter(self.settings).get_chronicle_context(session, days_back=30)
        if chronicle_ctx and isinstance(chronicle_ctx, str):
            ctx_lines.append(f"\n{chronicle_ctx}")
    except Exception as e:
        logger.debug(f"Market chronicle fetch for Stage 1 failed (non-fatal): {e}")

    # Fetch compressed memory
    try:
        mem_port = get_memory_store_port(session)
        compressed_logs = (
            await mem_port.get_activity_logs_by_category("compressed_memory", limit=3) if mem_port is not None else []
        )
        if compressed_logs:
            ctx_lines.append("\n--- LONG-TERM AI COMPRESSED MEMORY ---")
            for clog in compressed_logs:
                desc = clog.get("description")
                if desc and isinstance(desc, str):
                    ctx_lines.append(desc)
    except Exception as e:
        logger.debug(f"Compressed memory fetch for Stage 1 failed (non-fatal): {e}")

    # Fetch Layered Core Memory (Curated, <=800 tok)
    try:
        from monika.application.analysis.memory.layered_memory import LayeredMemoryManager

        mem_mgr = LayeredMemoryManager(self.settings)
        core_mem = await mem_mgr.get_core_memory(session)
        if core_mem:
            ctx_lines.append(f"\n--- AGENT CORE MEMORY (Curated <=800 tok) ---\n{core_mem}")
    except Exception as e:
        logger.debug(f"Layered core memory fetch failed (non-fatal): {e}")

    council_macro_ctx: Optional[dict[str, Any]] = None
    if is_macro_regime_council_mode(self.settings):
        try:
            council_macro_ctx = await build_council_macro_and_timesfm_context(session, self.settings)
            ctx_lines.append(format_council_macro_context_text(council_macro_ctx))
        except Exception as cm_err:
            logger.debug(f"Council 5-pillar / TimesFM context assembly skipped (non-fatal): {cm_err}")

    str_lines = [line for line in ctx_lines if isinstance(line, str)]
    if str_lines:
        extra_context = "\n".join(str_lines)

    # PREFETCH STAGE 1 DATA WHEN NEEDED (BYPASS FOR PURE AGENTIC WITHOUT DEBATE)
    macro_debate_enabled = bool(self.settings.get("agent_architecture", {}).get("enable_debate", False))
    if is_agentic and not macro_debate_enabled:
        prefetched_json = ""
        prefetch_satisfied_tools = set()
        bundled_raw_data = None
    else:
        await self._log(session, "Prefetching Stage 1 context data...")
        bundler = Stage1DataBundler(session, self.settings)
        prefetch_res = await bundler.prefetch_all_data()
        bundled_raw_data = None
        if isinstance(prefetch_res, tuple) and len(prefetch_res) >= 2:
            prefetched_json, prefetch_satisfied_tools = prefetch_res[0], prefetch_res[1]
            if len(prefetch_res) >= 3:
                bundled_raw_data = prefetch_res[2]
        else:
            prefetched_json = prefetch_res
            prefetch_satisfied_tools = set()

    return {
        "actual_user_message": actual_user_message,
        "system_prompt": system_prompt,
        "effective_system_prompt": effective_system_prompt,
        "is_agentic": is_agentic,
        "extra_context": locals().get("extra_context", ""),
        "prefetched_json": prefetched_json,
        "prefetch_satisfied_tools": prefetch_satisfied_tools,
        "bundled_raw_data": bundled_raw_data,
        "council_macro_ctx": council_macro_ctx,
    }
