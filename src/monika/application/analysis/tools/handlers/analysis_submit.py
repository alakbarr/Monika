# ==============================================================================
# File: analysis/tools/handlers/analysis_submit.py
# ==============================================================================

from typing import Any, Dict, Optional

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool

FACTOR_POINT_MAP = {
    "fundamental_bias": 2,
    "dxy_confirms": 1,
    "d1_trend": 2,
    "rsi_neutral": 1,
    "near_fvg": 2,
    "near_order_block": 2,
    "in_ote_zone": 1,
    "near_sr_zone": 1,
    "breakout_expansion": 2,
    "volume_expansion": 2,
    "trend_continuation": 2,
    "momentum_expansion": 1,
    "cot_aligned": 1,
    "vix_ok": 1,
    "liquidity_sweep_confirmed": 2,
    "microstructure_ok": 1,
    "microstructure_confirmed": 1,
    "historical_pattern_consensus": 1,
    "pattern_consensus": 1,
    "session_prime": 1,  # modifier tambahan, bukan bagian base-14
    "post_event_entry": 0,  # informational tag, tidak menambah skor
    "quant_strategy_edge": 1,
    "rr_ratio_bonus": 1,
    "adr_target_bonus": 1,
}
FACTOR_CONSISTENCY_TOLERANCE = 1
FACTORS_WITH_VARIABLE_WEIGHT = {"cot_aligned"}


async def handle_submit_asset_analysis(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Any:
    if executor and hasattr(executor, "_tool_submit_asset_analysis"):
        return await executor._tool_submit_asset_analysis(args)
    from monika.application.analysis.tools.tool_executor import ToolExecutor

    if session:
        ex = ToolExecutor(session=session)
        return await ex._tool_submit_asset_analysis(args)
    return {"error": "Submit asset analysis requires active executor or session context"}


async def handle_submit_fundamental_brief(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Any:
    if executor and hasattr(executor, "_tool_submit_fundamental_brief"):
        return await executor._tool_submit_fundamental_brief(args)
    from monika.application.analysis.tools.tool_executor import ToolExecutor

    if session:
        ex = ToolExecutor(session=session)
        return await ex._tool_submit_fundamental_brief(args)
    return {"error": "Submit fundamental brief requires active executor or session context"}


async def handle_get_fundamental_brief(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Any:
    if executor and hasattr(executor, "_tool_get_fundamental_brief"):
        return await executor._tool_get_fundamental_brief(args)
    from monika.application.analysis.tools.tool_executor import ToolExecutor

    if session:
        ex = ToolExecutor(session=session)
        return await ex._tool_get_fundamental_brief(args)
    return {"error": "Get fundamental brief requires active executor or session context"}


@register_tool(
    "submit_asset_analysis",
    aliases=["submit_asset", "submit_trade_analysis", "submit_asset_analysis_schema"],
    category="EXECUTION",
    parallel_safe=False,
    input_examples=[
        {
            "symbol": "EURUSD",
            "decision": "buy",
            "adopted_bracket": "LONG_OPTION_A",
            "entry_condition": {"type": "market", "price": 1.085, "detail": "H4 discount OB"},
            "stop_loss": 1.081,
            "take_profit": 1.092,
            "confluence_score": 14,
            "priced_in_score": 4,
            "invalidation_price": 1.0805,
            "invalidation_direction": "below",
            "confluence_factors": ["fundamental_bias", "d1_trend", "near_order_block"],
            "rationale": "Macro USD softness aligns with D1/H4 discount OB at 1.0850.",
        },
        {
            "symbol": "GBPUSD",
            "decision": "avoid",
            "rationale": "Spread expansion ahead of BOE decision degrades R:R below 1.50.",
        },
    ],
)
class SubmitAssetAnalysisHandler(ToolHandler):
    name = "submit_asset_analysis"
    category = "EXECUTION"
    parallel_safe = False  # Sequential barrier

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_submit_asset_analysis(args, session=session, executor=executor, **kwargs)


@register_tool(
    "submit_fundamental_brief",
    aliases=["submit_fundamental", "submit_fundamental_analysis", "submit_fundamental_brief_schema"],
    category="MACRO",
    parallel_safe=False,
)
class SubmitFundamentalBriefHandler(ToolHandler):
    name = "submit_fundamental_brief"
    category = "MACRO"
    parallel_safe = False  # Sequential barrier

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_submit_fundamental_brief(args, session=session, executor=executor, **kwargs)


@register_tool("get_fundamental_brief", aliases=["fetch_fundamental_brief"], category="MACRO", parallel_safe=True)
class GetFundamentalBriefHandler(ToolHandler):
    name = "get_fundamental_brief"
    category = "MACRO"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_fundamental_brief(args, session=session, executor=executor, **kwargs)
