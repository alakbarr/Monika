# ==============================================================================
# File: application/analysis/tools/definitions/_triggers.py
# ==============================================================================

"""Tool schemas for indicator condition alerts and macro/event protection rules."""

from __future__ import annotations

from monika.application.analysis.tools.definitions.base import _tool

CREATE_INDICATOR_ALERT = _tool(
    name="create_indicator_alert",
    description=(
        "Creates an indicator-based condition trigger (built-in RSI/EMA/ATR/MACD or 'custom:<slug>' "
        "sandboxed indicator) that fires on cross_above, cross_below, above, or below a threshold. "
        "Supports notification, background re-analysis, or HITL-confirmed preplanned bracket order."
    ),
    properties={
        "symbol": {"type": "string", "description": "Trading instrument symbol (e.g. 'EURUSD', 'XAUUSD')."},
        "indicator": {
            "type": "string",
            "description": "Indicator identifier, e.g. 'RSI_14', 'EMA_20', 'ATR_14', 'MACD', or 'custom:<slug>'.",
        },
        "timeframe": {
            "type": "string",
            "enum": ["M5", "M15", "M30", "H1", "H4", "D1"],
            "description": "Chart timeframe for indicator evaluation (default 'H1').",
        },
        "condition": {
            "type": "string",
            "enum": ["above", "below", "cross_above", "cross_below"],
            "description": "Condition comparison semantics against threshold.",
        },
        "threshold": {"type": "number", "description": "Finite numeric threshold to evaluate against."},
        "action_on_trigger": {
            "type": "string",
            "enum": ["notify_only", "propose_reanalysis", "preplanned_order"],
            "description": "Action when trigger fires (default 'notify_only').",
        },
        "preplanned_order": {
            "type": "object",
            "description": "Optional order bracket {direction, entry_price, stop_loss, take_profit} validated fail-closed for R:R >= min_rr.",
            "properties": {
                "direction": {"type": "string", "enum": ["buy", "sell"]},
                "entry_price": {"type": "number"},
                "stop_loss": {"type": "number"},
                "take_profit": {"type": "number"},
            },
        },
        "ttl_hours": {"type": "integer", "description": "Time-to-live in hours before auto-expiry (default 168)."},
        "note": {"type": "string", "description": "Optional memo describing why this alert was placed."},
    },
    required=["symbol", "indicator", "condition", "threshold"],
)

SCHEDULE_EVENT_RULE = _tool(
    name="schedule_event_rule",
    description=(
        "Schedules a time-relative pre-event or post-event protection/re-analysis rule for a macro "
        "or economic release (e.g. FOMC, NFP, CPI). Supports notify_only, block_new_entries, "
        "tighten_sl_to_be, close_exposed, or propose_reanalysis under HITL confirmation."
    ),
    properties={
        "event_keyword": {"type": "string", "description": "Calendar event keyword (e.g. 'NFP', 'FOMC', 'CPI')."},
        "event_time": {
            "type": "string",
            "description": "Optional ISO-8601 UTC event release timestamp. If omitted, resolves from economic calendar.",
        },
        "offset_minutes": {
            "type": "integer",
            "description": "Trigger offset relative to event_time in minutes (negative = before release, e.g. -30).",
        },
        "action_on_trigger": {
            "type": "string",
            "enum": ["notify_only", "block_new_entries", "tighten_sl_to_be", "close_exposed", "propose_reanalysis"],
            "description": "Protective/analytical action on trigger (default 'block_new_entries').",
        },
        "symbols": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional list of watched/exposed symbols (e.g. ['XAUUSD', 'EURUSD']).",
        },
        "currency": {
            "type": "string",
            "description": "Optional currency filter when resolving upcoming calendar events.",
        },
        "blackout_duration_minutes": {
            "type": "integer",
            "description": "Duration in minutes post-event before blackout/rule expires (default 45).",
        },
        "only_profit": {
            "type": "boolean",
            "description": "When action_on_trigger='tighten_sl_to_be', restrict breakeven move to profitable positions (default true).",
        },
        "note": {"type": "string", "description": "Optional memo describing operator intent."},
    },
    required=[],
)

TRIGGER_EXTENSION_TOOLS: list[dict] = [CREATE_INDICATOR_ALERT, SCHEDULE_EVENT_RULE]

__all__ = [
    "CREATE_INDICATOR_ALERT",
    "SCHEDULE_EVENT_RULE",
    "TRIGGER_EXTENSION_TOOLS",
]
