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

from monika.application.analysis.stages.fundamental_stage_helpers import logger


async def _fundamental_stage_debate_step__run_stage1_debate_and_verifier(
    self: "FundamentalStage",
    *,
    session: Any,
    brief: Any,
    result: Dict[str, Any],
    analysis_cfg: Dict[str, Any],
    data_port: Any,
    prefetched_json: Any,
    weekend_btc_only_mode: bool,
) -> tuple[Any, Dict[str, Any], Dict[str, Any]]:
    _debate_outcome = {}
    if brief and not result.get("is_deterministic_fallback"):
        _debate_outcome = await self._run_macro_debate(session, brief, prefetched_data=prefetched_json)

    # Independent Verification ALWAYS runs on every non-fallback brief
    verifier_result: Dict[str, Any] = {}
    if brief and not result.get("is_deterministic_fallback"):
        try:
            import monika.application.analysis.stages.fundamental_stage as _fs_mod

            verifier_result = await _fs_mod.verify_fundamental_brief(session, brief, self.settings)
            if verifier_result.get("unjustified_confidence"):
                cap = verifier_result.get("recommended_confidence_cap", 0.75)
                brief.confidence = min(brief.confidence or 0.7, cap)
                b_data = json.loads(brief.structured_json) if brief.structured_json else {}
                b_data["confidence"] = brief.confidence
                brief.structured_json = json.dumps(b_data)
                await commit_session(session)
                logger.info(f"Fundamental Stage confidence adjusted to {brief.confidence} by verifier (cap={cap})")
        except Exception as e:
            logger.debug(f"Verifier step failed: {e}")

    return brief, _debate_outcome, verifier_result
