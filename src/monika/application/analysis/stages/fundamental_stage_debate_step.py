import json
from typing import TYPE_CHECKING, Any, Dict

if TYPE_CHECKING:
    from monika.application.analysis.stages.fundamental_stage import FundamentalStage


from monika.domain.ports.runtime_ports import (
    commit_session,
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
