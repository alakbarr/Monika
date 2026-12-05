# ==============================================================================
# File: analysis/tools/handlers/ui_control_tools.py
# ==============================================================================

"""
Structured AI-to-Dashboard UI Bridge Tool (`ui_bridge`).

Dispatches allowlisted UI actions (`set_theme`, `navigate_tab`, `set_chart_view`,
`toggle_indicator`, `capture_chart_canvas`, `refresh_drawings`, `get_ui_state`)
through the pure Domain `UiBridgePort` with live WebSocket ACK and atomic headless
persistence fallback (`ui_preferences`).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.container import get_container
from monika.core.security.tool_classification import ToolCapability
from monika.domain.ports.ui_bridge_port import UiBridgePort

logger = logging.getLogger("TradingAgent.Tools.UiBridge")


class UiBridgeInput(BaseModel):
    """Structured schema for safe Dashboard UI navigation, theme, and chart controls."""

    action: Literal[
        "set_theme",
        "navigate_tab",
        "set_chart_view",
        "toggle_indicator",
        "capture_chart_canvas",
        "refresh_drawings",
        "get_ui_state",
    ] = Field(
        ...,
        description=(
            "Allowlisted UI command: 'set_theme' (light/dark), 'navigate_tab' (open tab), "
            "'set_chart_view' (symbol + timeframe), 'toggle_indicator', 'capture_chart_canvas', "
            "'refresh_drawings', or 'get_ui_state'."
        ),
    )
    theme: Optional[Literal["light", "dark"]] = Field(
        None,
        description="Target UI theme when action='set_theme' ('light' or 'dark').",
    )
    tab: Optional[str] = Field(
        None,
        description="Target dashboard tab ID or alias when action='navigate_tab' (e.g. 'trading_terminal', 'sys_risk_monitor').",
    )
    symbol: Optional[str] = Field(
        None,
        description="Trading instrument symbol when action='set_chart_view' or 'refresh_drawings' (e.g. 'EURUSD', 'XAUUSD').",
    )
    timeframe: Optional[Literal["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"]] = Field(
        None,
        description="Chart timeframe when action='set_chart_view' or 'refresh_drawings'.",
    )
    indicator: Optional[str] = Field(
        None,
        description="Chart overlay/oscillator name when action='toggle_indicator' (e.g. 'ema', 'rsi', 'macd', 'bollinger', 'smc_bos').",
    )
    enabled: Optional[bool] = Field(
        None,
        description="Optional explicit on/off boolean when action='toggle_indicator' (toggles if omitted).",
    )


async def invoke_ui_bridge(
    params: UiBridgeInput,
    port_override: Optional[UiBridgePort] = None,
) -> Dict[str, Any]:
    """Dispatch a validated UI bridge command via the registered UiBridgePort."""
    raw_port = port_override if port_override is not None else get_container().get_port("ui_bridge_port")
    port: Optional[UiBridgePort] = raw_port if isinstance(raw_port, UiBridgePort) else None
    if port is None:
        return {
            "status": "ERROR",
            "action": params.action,
            "error": "UiBridgePort is not registered. Initialize interface runtime wiring first.",
        }

    payload: Dict[str, object] = {}
    if params.theme is not None:
        payload["theme"] = params.theme
    if params.tab is not None:
        payload["tab"] = params.tab
    if params.symbol is not None:
        payload["symbol"] = params.symbol
    if params.timeframe is not None:
        payload["timeframe"] = params.timeframe
    if params.indicator is not None:
        payload["indicator"] = params.indicator
    if params.enabled is not None:
        payload["enabled"] = params.enabled

    if params.action == "get_ui_state" and not payload:
        prefs = await port.get_current_preferences()
        res = await port.execute_command(action="get_ui_state", payload={})
        merged = dict(prefs)
        merged.update(res.ui_state)
        return {
            "status": "SUCCESS" if res.ok else "ERROR",
            "action": "get_ui_state",
            "mode": res.mode,
            "clients_notified": res.clients_notified,
            "persisted": res.persisted,
            "ui_state": merged,
            **({"error": res.error} if res.error else {}),
        }

    outcome = await port.execute_command(action=params.action, payload=payload)
    out: Dict[str, Any] = {
        "status": "SUCCESS" if outcome.ok else "ERROR",
        "action": outcome.command,
        "mode": outcome.mode,
        "clients_notified": outcome.clients_notified,
        "persisted": outcome.persisted,
        "ui_state": outcome.ui_state,
    }
    if outcome.error:
        out["error"] = outcome.error
    return out


@unified_tool_registry.register(
    name="ui_bridge",
    category="SYSTEM",
    input_model=UiBridgeInput,
    capability=ToolCapability.ADMIN_CONTROL,
    parallel_safe=False,
)
async def handle_ui_bridge(params: UiBridgeInput, context: Optional[Any] = None) -> str:
    """Control Dashboard UI theme, tab navigation, chart timeframe/indicators, or read UI state."""
    result = await invoke_ui_bridge(params)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)


__all__ = ["UiBridgeInput", "handle_ui_bridge", "invoke_ui_bridge"]
