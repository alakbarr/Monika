"""V7 Comprehensive Institutional Asset Brief tool definition."""

from __future__ import annotations

from monika.application.analysis.tools.definitions.base import _tool

GET_COMPREHENSIVE_ASSET_BRIEF = _tool(
    name="get_comprehensive_asset_brief",
    description=(
        "Single-call comprehensive institutional asset brief aggregating live bid/ask, D1/H4/H1/M15 SSR "
        "exhaustion (Z20, RSI2, IBS, ATR14), DXY polarity & decoupling correlation, Stage-1 macro brief, "
        "upcoming high-impact calendar/news catalysts, SMC/SR runway, Anti-Falling-Knife guard, and V7 SL/TP1/TP2 brackets."
    ),
    properties={
        "symbol": {
            "type": "string",
            "description": "Trading instrument symbol (e.g. 'XAUUSD', 'EURUSD', 'BTCUSD').",
        },
        "timeframe": {
            "type": "string",
            "description": "Primary structure anchor timeframe for SR/SMC lookup (default 'H4').",
        },
        "include_news": {
            "type": "boolean",
            "description": "Whether to include recent breaking/high-impact news headlines (default true).",
        },
    },
    required=["symbol"],
)

__all__ = ["GET_COMPREHENSIVE_ASSET_BRIEF"]
