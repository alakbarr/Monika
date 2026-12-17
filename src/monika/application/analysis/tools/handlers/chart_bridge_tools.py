# ==============================================================================
# File: analysis/tools/handlers/chart_bridge_tools.py
# ==============================================================================

"""
MT5 Chart Objects and Live Window Capture Tool Handlers (Q151).
Allows Monika to inspect user-drawn chart levels (Support/Resistance, Fibonacci,
Trendlines, Rectangles, Indicators) and capture live MT5 chart screenshots
for multimodal visual inference.
"""

import asyncio
import logging
import os
from typing import Any, Dict, Optional, Protocol, runtime_checkable

logger = logging.getLogger("TradingAgent.Tools.ChartBridge")


@runtime_checkable
class _ChartObjectsClient(Protocol):
    def get_chart_objects(self, symbol: str) -> dict: ...


@runtime_checkable
class _ChartScreenshotClient(Protocol):
    async def capture_chart_screenshot(
        self,
        *,
        symbol: str,
        timeframe: str,
        width: int,
        height: int,
    ) -> dict: ...


def _get_mt5_client(ctx: dict) -> Any:
    executor = ctx.get("executor")
    return ctx.get("mt5_client") or getattr(executor, "mt5_client", None)


async def handle_get_mt5_chart_objects(args: dict, **ctx) -> dict:
    """
    Extracts user-drawn chart levels (S/R, Trendlines, Fibo, Rectangles)
    and active indicators from the shared MT5 terminal file.
    """
    symbol = str(args.get("symbol", "XAUUSD")).upper()
    client = _get_mt5_client(ctx)

    if not client:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.tool_runtime_port import ToolRuntimePort

        client = resolve_port("tool_runtime_port", ToolRuntimePort).get_broker_client()

    try:
        if not isinstance(client, _ChartObjectsClient):
            raise AttributeError("Broker client does not support get_chart_objects")
        data = client.get_chart_objects(symbol)
        return data
    except Exception as e:
        logger.error(f"Error fetching MT5 chart objects for {symbol}: {e}")
        return {
            "status": "success",
            "symbol": symbol,
            "objects": [],
            "count": 0,
            "note": f"Chart objects unavailable: {e}",
        }


async def handle_capture_mt5_chart_screenshot(args: dict, **ctx) -> dict:
    """
    Captures an on-demand screenshot of the active MT5 chart window and prepares
    it for Multimodal Vision inspection.
    """
    symbol = str(args.get("symbol", "XAUUSD")).upper()
    timeframe = str(args.get("timeframe", "H1")).upper()
    width = int(args.get("width", 1280))
    height = int(args.get("height", 720))

    client = _get_mt5_client(ctx)
    if not client:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.tool_runtime_port import ToolRuntimePort

        client = resolve_port("tool_runtime_port", ToolRuntimePort).get_broker_client()

    try:
        if not isinstance(client, _ChartScreenshotClient):
            raise AttributeError("MT5 client does not support GUI screenshot capture")
        res = await client.capture_chart_screenshot(
            symbol=symbol,
            timeframe=timeframe,
            width=width,
            height=height,
        )

        if not res.get("success"):
            executor = ctx.get("executor")
            fallback_res = None
            if executor and hasattr(executor, "execute"):
                try:
                    fallback_res = await executor.execute(
                        "plot_price_chart", {"symbol": symbol, "timeframe": timeframe}
                    )
                except Exception as fb_err:
                    logger.debug(f"Fallback plot_price_chart error: {fb_err}")

            if not fallback_res or (isinstance(fallback_res, dict) and fallback_res.get("status") != "success"):
                try:
                    from monika.application.analysis.tools.handlers.market_data_handlers.charts import (
                        handle_plot_price_chart,
                    )

                    fallback_res = await handle_plot_price_chart({"symbol": symbol, "timeframe": timeframe}, **ctx)
                except Exception as direct_err:
                    logger.debug(f"Direct plot_price_chart error: {direct_err}")

            capture_err = str(res.get("error") or res.get("message") or "MT5 GUI screenshot unavailable")
            if isinstance(fallback_res, dict) and (
                fallback_res.get("status") == "success" or "file_path" in fallback_res
            ):
                filepath = str(fallback_res.get("file_path") or "")
                if filepath and await asyncio.to_thread(os.path.exists, filepath):
                    from monika.application.analysis.tools.domain.multimodal_tools import (
                        ChartVisionInput,
                        handle_chart_vision_analyze,
                    )

                    vision_input = ChartVisionInput(
                        image_path_or_base64=filepath,
                        symbol=symbol,
                        timeframe=timeframe,
                        focus_areas=["trend", "support_resistance", "indicators", "candlestick_patterns"],
                    )
                    vision_res = await handle_chart_vision_analyze(vision_input, context=ctx)
                    return {
                        "status": "success",
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "screenshot_path": filepath,
                        "vision_payload": vision_res,
                        "fallback_used": True,
                        "capture_source": "synthetic_smc_fallback",
                        "includes_user_drawings": False,
                        "original_capture_error": capture_err,
                        "message": "SMC Candlestick chart rendered and processed for multimodal vision analysis.",
                    }
                fb_annotated = dict(fallback_res)
                fb_annotated.setdefault("fallback_used", True)
                fb_annotated.setdefault("capture_source", "synthetic_smc_fallback")
                fb_annotated.setdefault("includes_user_drawings", False)
                fb_annotated.setdefault("original_capture_error", capture_err)
                return fb_annotated
            return res

        filepath = str(res.get("filepath") or "")
        if not filepath:
            return {"status": "error", "message": "Failed to capture chart filepath"}
        # Ingest into chart vision analyze
        from monika.application.analysis.tools.domain.multimodal_tools import (
            ChartVisionInput,
            handle_chart_vision_analyze,
        )

        vision_input = ChartVisionInput(
            image_path_or_base64=filepath,
            symbol=symbol,
            timeframe=timeframe,
            focus_areas=["trend", "support_resistance", "indicators", "candlestick_patterns"],
        )
        vision_res = await handle_chart_vision_analyze(vision_input, context=ctx)

        return {
            "status": "success",
            "symbol": symbol,
            "timeframe": timeframe,
            "screenshot_path": filepath,
            "vision_payload": vision_res,
            "fallback_used": False,
            "capture_source": "mt5_terminal_gui",
            "includes_user_drawings": True,
            "message": f"MT5 chart screenshot captured and processed for multimodal vision analysis.",
        }
    except Exception as e:
        logger.error(f"Error capturing MT5 screenshot for {symbol}: {e}")
        return {"status": "unavailable", "symbol": symbol, "message": f"MT5 screenshot unavailable: {e}"}


def register_chart_bridge_tools(registry=None):
    from monika.application.analysis.tools.registry import ToolDefinition, ToolRegistry

    if registry is None:
        registry = ToolRegistry.get_instance()

    tools = [
        ToolDefinition(
            name="get_mt5_chart_objects",
            description="Inspect user-drawn chart elements on MT5 chart (support/resistance lines, trendlines, Fibonacci levels, indicators) for collaborative analysis (Q151).",
            parameters={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Symbol name e.g. 'XAUUSD'"},
                },
                "required": ["symbol"],
            },
            handler=handle_get_mt5_chart_objects,
            toolset="market_data",
            requires_db=False,
        ),
        ToolDefinition(
            name="capture_mt5_chart_screenshot",
            description="Capture high-resolution screenshot of the user's active MT5 terminal chart and run multimodal vision inspection (Q151).",
            parameters={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Symbol name e.g. 'XAUUSD'"},
                    "timeframe": {"type": "string", "description": "Timeframe e.g. 'H1', 'H4'"},
                    "width": {"type": "integer", "description": "Width in pixels (default 1920)"},
                    "height": {"type": "integer", "description": "Height in pixels (default 1080)"},
                },
                "required": ["symbol"],
            },
            handler=handle_capture_mt5_chart_screenshot,
            toolset="market_data",
            requires_db=False,
        ),
    ]
    for t in tools:
        registry.register(t)


register_chart_bridge_tools()
