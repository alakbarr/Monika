# ==============================================================================
# File: analysis/tools/handlers/user_chart_review_tools.py
# ==============================================================================

"""
High-Resolution Co-Charting & Collaborative Drawing Tools.

Tools provided:
  - inspect_user_chart: Loads user's live workspace config, OHLCV candles, SMC overlays,
    and persisted drawings, renders a 1600px / <=1 MB PNG composite (or validates supplied
    screenshot), and returns multimodal vision blocks + exact coordinate metadata.
  - manage_chart_drawings: Lists, creates, updates, or deletes user chart drawings
    (horizontal, trendline, ray, rect, fib, text) via TerminalWorkspaceService and
    broadcasts live UI refresh via `ui_bridge`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.domain.multimodal_tools import VisionImageProcessor
from monika.application.analysis.tools.registry import register_tool
from monika.application.analysis.tools.unified_registry import ToolCapability, unified_tool_registry

logger = logging.getLogger("TradingAgent.Tools.UserChartReview")


class InspectUserChartInput(BaseModel):
    """Schema for inspecting user's active chart workspace, indicators, and drawings."""

    symbol: str = Field(..., description="Trading instrument symbol (e.g. 'EURUSD', 'XAUUSD', 'BTCUSD').")
    timeframe: Optional[str] = Field(
        None, description="Optional chart timeframe override (e.g. 'M15', 'H1', 'H4', 'D1')."
    )
    candles: int = Field(120, ge=20, le=500, description="Number of recent visible candles to inspect (default 120).")
    include_drawings: bool = Field(True, description="Composite persisted user chart drawings onto the HD chart PNG.")
    hd: bool = Field(True, description="Use HD 1600px / <=1MB PNG profile for crisp wicks, labels, and drawings.")
    screenshot_path_or_base64: Optional[str] = Field(
        None,
        description="Optional existing screenshot path or base64 data URI captured from UI canvas.",
    )


class ManageChartDrawingsInput(BaseModel):
    """Schema for collaborative co-charting (list/create/update/delete chart drawings)."""

    action: Literal["list", "create", "update", "delete"] = Field(
        ...,
        description="Operation: 'list', 'create', 'update', or 'delete'.",
    )
    symbol: str = Field(..., description="Trading symbol (e.g. 'XAUUSD', 'EURUSD').")
    timeframe: Optional[str] = Field(None, description="Chart timeframe (e.g. 'H1', 'H4'). Required for 'create'.")
    drawing_id: Optional[str] = Field(None, description="Target drawing ID for 'update' or 'delete'.")
    drawing_type: Optional[Literal["trendline", "horizontal", "ray", "rect", "fib", "text"]] = Field(
        None,
        description="Drawing primitive for 'create': 'trendline', 'horizontal', 'ray', 'rect', 'fib', or 'text'.",
    )
    points: Optional[List[Dict[str, Any]]] = Field(
        None,
        description="Anchor coordinates: list of {'time': epoch_or_iso, 'price': float}.",
    )
    style: Optional[Dict[str, Any]] = Field(
        None, description="Optional styling (e.g. {'color': '#38bdf8', 'lineWidth': 2})."
    )
    label: Optional[str] = Field(None, description="Optional chart label/annotation string.")


def _resolve_session_and_factory(ctx: dict[str, Any]) -> tuple[Any, Any]:
    session = ctx.get("session")
    session_factory = ctx.get("session_factory")
    return session, session_factory


async def _load_custom_screenshot_bytes(target: str) -> bytes:
    clean = target.strip()
    if await asyncio.to_thread(os.path.exists, clean):
        return await asyncio.to_thread(Path(clean).read_bytes)
    if "," in clean and clean.lower().startswith("data:image/"):
        clean = clean.split(",", 1)[1]
    return base64.b64decode(clean)


async def handle_inspect_user_chart(args: dict[str, Any], **ctx: Any) -> dict[str, Any]:
    """Render HD user workspace chart with drawings + indicator telemetry for visual review."""
    from monika.application.analytics._workspace_chart_renderer import generate_configured_workspace_chart_async
    from monika.application.services.market_workspace_service import MarketWorkspaceService
    from monika.application.services.terminal_workspace_service import TerminalWorkspaceService

    symbol = str(args.get("symbol") or "").strip().upper().replace("/", "")
    if not symbol:
        return {"status": "error", "error": "Missing required parameter 'symbol'."}

    timeframe = str(args["timeframe"]).strip().upper() if args.get("timeframe") else None
    try:
        candles_count = max(20, min(500, int(args.get("candles", 120))))
    except ValueError, TypeError:
        candles_count = 120
    include_drawings = bool(args.get("include_drawings", True))
    hd = bool(args.get("hd", True))
    screenshot_src = str(args.get("screenshot_path_or_base64") or "").strip()

    session, session_factory = _resolve_session_and_factory(ctx)
    ws_data: dict[str, Any] = {}
    drawings: list[dict[str, Any]] = []
    workspace_error: Optional[str] = None

    try:
        ws_data = await MarketWorkspaceService.get_chart_workspace(
            symbol=symbol,
            timeframe=timeframe,
            count=candles_count,
            mt5_client=ctx.get("mt5_client"),
            session=session,
            session_factory=session_factory,
        )
    except Exception as exc:
        workspace_error = str(exc)
        logger.debug(f"[InspectUserChart] Workspace lookup note for {symbol}: {exc}")

    eff_tf = str(ws_data.get("timeframe") or timeframe or "H4").upper()
    if include_drawings:
        try:
            draw_bundle = await TerminalWorkspaceService.list_drawings(
                symbol,
                timeframe=eff_tf,
                session=session,
                session_factory=session_factory,
            )
            raw_items = draw_bundle.get("items") or []
            drawings = [dict(d) for d in raw_items if isinstance(d, dict)]
        except Exception as exc:
            logger.debug(f"[InspectUserChart] Drawing lookup note for {symbol} {eff_tf}: {exc}")

    raw_bytes: Optional[bytes] = None
    saved_path: Optional[str] = None
    capture_source = "user_workspace_composite"

    if screenshot_src:
        try:
            raw_bytes = await _load_custom_screenshot_bytes(screenshot_src)
            capture_source = "uploaded_or_ui_screenshot"
        except Exception as exc:
            return {"status": "error", "symbol": symbol, "error": f"Failed reading chart screenshot: {exc}"}
    else:
        candles = ws_data.get("candles") or []
        if not isinstance(candles, list) or len(candles) < 5:
            return {
                "status": "error",
                "symbol": symbol,
                "timeframe": eff_tf,
                "error": workspace_error or f"Insufficient OHLCV candles to render {symbol} {eff_tf} chart.",
                "user_drawings": drawings,
            }
        structure = ws_data.get("structure") or {}
        buf, saved_path = await generate_configured_workspace_chart_async(
            candles,
            symbol=symbol,
            timeframe=eff_tf,
            workspace_config=ws_data.get("workspace_config"),
            fvg_zones=structure.get("fair_value_gaps"),
            order_blocks=structure.get("order_blocks"),
            structure_breaks=structure.get("structure_breaks"),
            volume_profile=structure.get("volume_profile"),
            timesfm_cone=structure.get("timesfm_cone"),
            drawings=drawings if include_drawings else None,
            hd_profile=hd,
            save_to_disk=True,
        )
        raw_bytes = buf.getvalue()

    if not raw_bytes:
        return {"status": "error", "symbol": symbol, "error": "Chart image payload is empty."}

    clamped_bytes, mime_type = (
        VisionImageProcessor.clamp_hd_chart_to_budget(raw_bytes)
        if hd
        else VisionImageProcessor.clamp_image_to_budget(raw_bytes)
    )
    b64_img = base64.b64encode(clamped_bytes).decode("ascii")

    return {
        "status": "success",
        "symbol": symbol,
        "timeframe": eff_tf,
        "capture_source": capture_source,
        "hd_profile": hd,
        "candles_rendered": len(ws_data.get("candles") or []),
        "workspace_config": ws_data.get("workspace_config") or {},
        "indicator_summary": ws_data.get("indicator_summary") or {},
        "user_drawings": drawings,
        "user_drawings_count": len(drawings),
        "active_positions": ws_data.get("active_positions") or [],
        "file_path": saved_path,
        "clamped_bytes": len(clamped_bytes),
        "mime_type": mime_type,
        "image_data_uri": f"data:{mime_type};base64,{b64_img}",
        "content_blocks": [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": mime_type, "data": b64_img},
            },
            {
                "type": "text",
                "text": (
                    f"HD workspace chart for {symbol} {eff_tf} "
                    f"({len(drawings)} user drawings overlaid, {len(clamped_bytes)} bytes {mime_type})."
                ),
            },
        ],
    }


_VALID_UI_TIMEFRAMES: dict[str, Literal["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"]] = {
    "M1": "M1",
    "M5": "M5",
    "M15": "M15",
    "M30": "M30",
    "H1": "H1",
    "H4": "H4",
    "D1": "D1",
    "W1": "W1",
    "MN1": "MN1",
}


async def _sync_chart_drawings_ui(symbol: str, timeframe: Optional[str]) -> bool:
    try:
        from monika.application.analysis.tools.handlers.ui_control_tools import UiBridgeInput, invoke_ui_bridge

        valid_tf = _VALID_UI_TIMEFRAMES.get(timeframe) if timeframe else None
        res = await invoke_ui_bridge(
            UiBridgeInput(
                action="refresh_drawings",
                theme=None,
                tab=None,
                symbol=symbol,
                timeframe=valid_tf,
                indicator=None,
                enabled=None,
            )
        )
        return str(res.get("status", "")).upper() == "SUCCESS"
    except Exception as exc:
        logger.debug(f"[ManageChartDrawings] UI bridge sync skipped: {exc}")
        return False


async def handle_manage_chart_drawings(args: dict[str, Any], **ctx: Any) -> dict[str, Any]:
    """Create, update, list, or delete persisted user chart drawings and refresh Dashboard UI."""
    from monika.application.services.terminal_workspace_service import TerminalWorkspaceService

    action = str(args.get("action") or "").strip().lower()
    symbol = str(args.get("symbol") or "").strip().upper().replace("/", "")
    timeframe = str(args["timeframe"]).strip().upper() if args.get("timeframe") else None
    if action not in ("list", "create", "update", "delete"):
        return {"status": "error", "error": f"Unsupported action '{action}'. Expected list, create, update, or delete."}
    if not symbol:
        return {"status": "error", "error": "Missing required parameter 'symbol'."}

    session, session_factory = _resolve_session_and_factory(ctx)

    try:
        if action == "list":
            res = await TerminalWorkspaceService.list_drawings(
                symbol,
                timeframe=timeframe,
                session=session,
                session_factory=session_factory,
            )
            return {"status": "success", **res}

        if action == "create":
            if not timeframe:
                return {"status": "error", "error": "Parameter 'timeframe' is required for action='create'."}
            dtype = str(args.get("drawing_type") or "").strip().lower()
            points = args.get("points")
            if not dtype or not isinstance(points, list) or not points:
                return {"status": "error", "error": "Parameters 'drawing_type' and non-empty 'points' are required."}
            created = await TerminalWorkspaceService.create_drawing(
                symbol=symbol,
                timeframe=timeframe,
                drawing_type=dtype,
                points=points,
                style=args.get("style"),
                label=args.get("label"),
                session=session,
                session_factory=session_factory,
            )
            if session is not None and hasattr(session, "commit"):
                await session.commit()
            ui_synced = await _sync_chart_drawings_ui(symbol, timeframe)
            return {"status": "success", "drawing": created, "ui_synced": ui_synced}

        drawing_id = str(args.get("drawing_id") or "").strip()
        if not drawing_id:
            return {"status": "error", "error": f"Parameter 'drawing_id' is required for action='{action}'."}

        if action == "update":
            updated = await TerminalWorkspaceService.update_drawing(
                drawing_id,
                points=args.get("points"),
                style=args.get("style"),
                label=args.get("label"),
                timeframe=timeframe,
                session=session,
                session_factory=session_factory,
            )
            if updated is None:
                return {"status": "error", "error": f"Drawing '{drawing_id}' not found."}
            if session is not None and hasattr(session, "commit"):
                await session.commit()
            ui_synced = await _sync_chart_drawings_ui(symbol, timeframe or str(updated.get("timeframe") or ""))
            return {"status": "success", "drawing": updated, "ui_synced": ui_synced}

        deleted = await TerminalWorkspaceService.delete_drawing(
            drawing_id,
            session=session,
            session_factory=session_factory,
        )
        if not deleted:
            return {"status": "error", "error": f"Drawing '{drawing_id}' not found."}
        if session is not None and hasattr(session, "commit"):
            await session.commit()
        ui_synced = await _sync_chart_drawings_ui(symbol, timeframe)
        return {"status": "success", "deleted": True, "drawing_id": drawing_id, "ui_synced": ui_synced}
    except Exception as exc:
        logger.warning(f"[ManageChartDrawings] action={action} symbol={symbol} failed: {exc}")
        return {"status": "error", "symbol": symbol, "error": str(exc)}


@register_tool(
    "inspect_user_chart",
    aliases=["review_user_chart", "inspect_chart_canvas", "read_chart_with_drawings"],
    category="TECHNICAL",
    parallel_safe=True,
)
class InspectUserChartHandler(ToolHandler):
    name = "inspect_user_chart"
    category = "TECHNICAL"
    parallel_safe = True

    async def execute(
        self, args: dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs: Any
    ) -> Any:
        return await handle_inspect_user_chart(args, session=session, executor=executor, **kwargs)


@register_tool(
    "manage_chart_drawings",
    aliases=["draw_on_chart", "chart_draw", "update_chart_drawing"],
    category="MARKET_ANALYSIS",
    parallel_safe=False,
)
class ManageChartDrawingsHandler(ToolHandler):
    name = "manage_chart_drawings"
    category = "MARKET_ANALYSIS"
    parallel_safe = False

    async def execute(
        self, args: dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs: Any
    ) -> Any:
        return await handle_manage_chart_drawings(args, session=session, executor=executor, **kwargs)


@unified_tool_registry.register(
    name="inspect_user_chart",
    category="MARKET_ANALYSIS",
    input_model=InspectUserChartInput,
    capability=ToolCapability.READ,
    parallel_safe=True,
)
async def unified_inspect_user_chart(params: InspectUserChartInput, context: Optional[Any] = None) -> str:
    """Inspect user's chart canvas with overlaid indicators and drawings in HD PNG."""
    ctx = context if isinstance(context, dict) else {}
    res = await handle_inspect_user_chart(params.model_dump(), **ctx)
    return json.dumps(res, ensure_ascii=False, default=str)


@unified_tool_registry.register(
    name="manage_chart_drawings",
    category="MARKET_ANALYSIS",
    input_model=ManageChartDrawingsInput,
    capability=ToolCapability.WORKSPACE_WRITE,
    parallel_safe=False,
)
async def unified_manage_chart_drawings(params: ManageChartDrawingsInput, context: Optional[Any] = None) -> str:
    """Manage user chart drawings collaboratively and refresh the Dashboard canvas."""
    ctx = context if isinstance(context, dict) else {}
    res = await handle_manage_chart_drawings(params.model_dump(), **ctx)
    return json.dumps(res, ensure_ascii=False, default=str)


__all__ = [
    "InspectUserChartHandler",
    "InspectUserChartInput",
    "ManageChartDrawingsHandler",
    "ManageChartDrawingsInput",
    "handle_inspect_user_chart",
    "handle_manage_chart_drawings",
    "unified_inspect_user_chart",
    "unified_manage_chart_drawings",
]
