# ==============================================================================
# File: application/analysis/tools/domain/custom_indicator_manager_tool.py
# ==============================================================================

"""
Custom Indicator Quantitative Fortress Lifecycle Tool (`manage_custom_indicator`).

Lets agents list, inspect, AST+Dual-Invariance validate, create, update, delete,
and export MQL5 (.mq5) scaffolds for custom technical indicators.
Mutating actions (`create`, `update`, `delete`) require Admin + HITL confirmation.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.application.services.custom_indicator_service import (
    CustomIndicatorService,
    generate_mql5_indicator_source,
    normalize_indicator_slug,
)
from monika.core.security.tool_classification import ToolCapability

logger = logging.getLogger("TradingAgent.Tools.CustomIndicatorManager")


class ManageCustomIndicatorInput(BaseModel):
    """Input schema for Custom Indicator Fortress CRUD, validation & MQL5 export."""

    action: Literal["list", "get", "validate", "create", "update", "delete", "export_mql5"] = Field(
        "list",
        description="Operation: list, get, validate, create, update, delete, or export_mql5.",
    )
    indicator_id: Optional[str] = Field(
        None,
        description="Custom indicator ID or slug (required for get, update, delete, export_mql5).",
    )
    name: Optional[str] = Field(None, description="Display name (required for create).")
    slug: Optional[str] = Field(None, description="Unique lowercase snake_case slug.")
    description: Optional[str] = Field(None, description="Optional indicator summary.")
    render_mode: Literal["overlay", "oscillator", "probability_band"] = Field(
        "oscillator",
        description="Chart render mode: 'overlay', 'oscillator', or 'probability_band' ([0, 1]).",
    )
    default_params: Dict[str, Any] = Field(default_factory=dict, description="Optional default parameters dict.")
    python_code: Optional[str] = Field(
        None,
        description="Python code defining synchronous `def compute(df):` returning array/Series/dict.",
    )
    symbol: str = Field("EURUSD", description="Validation symbol (e.g. XAUUSD, EURUSD).")
    timeframe: str = Field("H1", description="Validation timeframe (e.g. M15, H1, H4, D1).")
    horizon_bars: int = Field(5, ge=1, le=48, description="Forward horizon bars for Fortress validation.")
    target_accuracy: float = Field(0.80, gt=0.5, lt=1.0, description="Target OOS accuracy threshold.")
    min_signals: int = Field(20, ge=5, le=200, description="Minimum OOS/Holdout signal count.")
    active_only: bool = Field(False, description="Filter active indicators only for action='list'.")


async def execute_manage_custom_indicator(params: ManageCustomIndicatorInput) -> Dict[str, Any]:
    """Execute Custom Indicator Fortress lifecycle action."""
    if params.action == "list":
        items = await CustomIndicatorService.list_indicators(active_only=params.active_only)
        return {"status": "SUCCESS", "count": len(items), "indicators": items}

    if params.action == "validate":
        if not params.python_code:
            return {"status": "ERROR", "error": "Field 'python_code' wajib diisi untuk action='validate'."}
        report = await CustomIndicatorService.validate_indicator(
            python_code=params.python_code,
            render_mode=params.render_mode,
            symbol=params.symbol,
            timeframe=params.timeframe,
            horizon_bars=params.horizon_bars,
            target_accuracy=params.target_accuracy,
            min_signals=params.min_signals,
        )
        return {"status": "SUCCESS", "report": report.to_dict()}

    if params.action == "create":
        if not params.name or not params.python_code:
            return {"status": "ERROR", "error": "Field 'name' dan 'python_code' wajib diisi untuk action='create'."}
        payload: Dict[str, Any] = {
            "name": params.name,
            "slug": params.slug,
            "description": params.description,
            "render_mode": params.render_mode,
            "default_params": params.default_params,
            "python_code": params.python_code,
            "symbol": params.symbol,
            "timeframe": params.timeframe,
            "horizon_bars": params.horizon_bars,
            "target_accuracy": params.target_accuracy,
            "min_signals": params.min_signals,
            "created_by": "agent",
        }
        try:
            created = await CustomIndicatorService.create_indicator(payload)
        except ValueError as exc:
            return {"status": "REJECTED", "error": str(exc)}
        return {"status": "SUCCESS", "indicator": created}

    target_id = (params.indicator_id or "").strip()
    if not target_id:
        return {"status": "ERROR", "error": f"Field 'indicator_id' wajib diisi untuk action='{params.action}'."}

    if params.action == "get":
        item = await CustomIndicatorService.get_indicator(target_id)
        if item is None:
            return {"status": "ERROR", "error": f"Custom indicator '{target_id}' tidak ditemukan."}
        return {"status": "SUCCESS", "indicator": item}

    if params.action == "export_mql5":
        item = await CustomIndicatorService.get_indicator(target_id)
        if item is None:
            return {"status": "ERROR", "error": f"Custom indicator '{target_id}' tidak ditemukan."}
        slug = normalize_indicator_slug(str(item.get("slug") or item.get("name") or target_id))
        mql5_code = str(item.get("mql5_code") or generate_mql5_indicator_source(item))
        return {"status": "SUCCESS", "slug": slug, "filename": f"{slug}.mq5", "mql5_code": mql5_code}

    if params.action == "delete":
        deleted = await CustomIndicatorService.delete_indicator(target_id)
        if not deleted:
            return {"status": "ERROR", "error": f"Custom indicator '{target_id}' tidak ditemukan."}
        return {"status": "SUCCESS", "deleted": True, "indicator_id": target_id}

    # action == "update"
    update_payload: Dict[str, Any] = {
        "symbol": params.symbol,
        "timeframe": params.timeframe,
        "horizon_bars": params.horizon_bars,
        "target_accuracy": params.target_accuracy,
        "min_signals": params.min_signals,
    }
    if params.name is not None:
        update_payload["name"] = params.name
    if params.description is not None:
        update_payload["description"] = params.description
    if params.python_code is not None:
        update_payload["python_code"] = params.python_code
    if params.default_params:
        update_payload["default_params"] = params.default_params
    update_payload["render_mode"] = params.render_mode
    try:
        updated = await CustomIndicatorService.update_indicator(target_id, update_payload)
    except ValueError as exc:
        return {"status": "REJECTED", "error": str(exc)}
    if updated is None:
        return {"status": "ERROR", "error": f"Custom indicator '{target_id}' tidak ditemukan."}
    return {"status": "SUCCESS", "indicator": updated}


@unified_tool_registry.register(
    name="manage_custom_indicator",
    category="STRATEGY_LAB",
    input_model=ManageCustomIndicatorInput,
    capability=ToolCapability.WORKSPACE_WRITE,
    parallel_safe=False,
)
async def handle_manage_custom_indicator(
    params: ManageCustomIndicatorInput,
    context: Optional[Any] = None,
) -> str:
    """List, validate (Dual Invariance + Fortress), CRUD, or export MQL5 for custom indicators."""
    _ = context
    result = await execute_manage_custom_indicator(params)
    return json.dumps(result, ensure_ascii=False, default=str)


__all__ = [
    "ManageCustomIndicatorInput",
    "execute_manage_custom_indicator",
    "handle_manage_custom_indicator",
]
