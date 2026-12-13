"""
Smart Money Concepts (SMC) tool handlers and self-registration.
Handles Order Blocks (OB), Fair Value Gaps (FVG), Liquidity pools, Volume Profiles, and Liquidity Sweeps.
Direct execution without circular trampolines.
"""

import logging
from typing import Any, Optional

from monika.application.analysis.tools.handlers._smc_structural_tools import (
    handle_get_breaker_blocks,
    handle_get_equal_highs_lows,
    handle_get_inducements,
    handle_get_inverted_fvg,
    handle_get_judas_swing,
    handle_get_smt_divergence,
    handle_get_wick_to_wick_fvg,
)
from monika.application.analysis.tools.registry import ToolDefinition, ToolRegistry
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

logger = logging.getLogger("TradingAgent.Tools.SMC")


def _market_store() -> ToolMarketStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_market_store", ToolMarketStorePort)


def _get_session_and_symbol(args: dict, ctx: dict) -> tuple[Optional[Any], Optional[str], dict]:
    executor = ctx.get("executor")
    session = ctx.get("session") or getattr(executor, "session", None)
    settings = ctx.get("settings") or getattr(executor, "settings", {}) or {}
    sym = None
    if executor and hasattr(executor, "_resolve_symbol"):
        sym = executor._resolve_symbol(args)
    if not sym:
        sym = args.get("symbol") or getattr(executor, "symbol", None)
    if sym and isinstance(sym, str):
        sym = sym.strip().upper().replace("/", "")
    return session, sym, settings


async def handle_get_order_blocks(args: dict, **ctx) -> dict:
    session, symbol, _ = _get_session_and_symbol(args, ctx)
    if not symbol:
        return {"error": "Missing required parameter 'symbol'"}
    if not session:
        return {"status": "unavailable", "message": "Database session required for get_order_blocks"}

    timeframe = args.get("timeframe", "H4")
    days = int(args.get("days", args.get("lookback_days", 14)))
    limit = min(200, max(1, int(args.get("limit") or 10)))

    cutoff = None
    if days > 0:
        from datetime import timedelta

        import monika.core.primitives.clock as clock

        cutoff = clock.now() - timedelta(days=days)

    raw_rows: list[Any] = list(
        await _market_store().list_order_blocks(
            symbol=symbol,
            timeframe=timeframe,
            since=cutoff,
            unmitigated_only=True,
            limit=limit + 1,
            tx=session,
        )
    )
    truncated = len(raw_rows) > limit
    rows = raw_rows[:limit]
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "lookback_days": days,
        "count": len(rows),
        "limit": limit,
        "truncated": truncated,
        "order_blocks": [
            {
                "price_high": r.price_high,
                "price_low": r.price_low,
                "direction": r.direction,
                "formed_at": r.formed_at.isoformat() if hasattr(r.formed_at, "isoformat") else str(r.formed_at),
            }
            for r in rows
        ],
    }


async def handle_get_fvg_zones(args: dict, **ctx) -> dict:
    session, symbol, _ = _get_session_and_symbol(args, ctx)
    if not symbol:
        return {"error": "Missing required parameter 'symbol'"}
    if not session:
        return {"status": "unavailable", "message": "Database session required for get_fvg_zones"}

    timeframe = args.get("timeframe", "H4")
    include_filled = args.get("filled", False)
    limit = min(200, max(1, int(args.get("limit") or 30)))

    raw_rows: list[Any] = list(
        await _market_store().list_fvg_zones(
            symbol=symbol,
            timeframe=timeframe,
            unfilled_only=not include_filled,
            order_desc=True,
            limit=limit + 1,
            tx=session,
        )
    )
    truncated = len(raw_rows) > limit
    rows = raw_rows[:limit]
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "count": len(rows),
        "limit": limit,
        "truncated": truncated,
        "fvg_zones": [
            {
                "gap_high": r.gap_high,
                "gap_low": r.gap_low,
                "direction": r.direction,
                "formed_at": r.formed_at.isoformat() if hasattr(r.formed_at, "isoformat") else str(r.formed_at),
                "filled_at": r.filled_at.isoformat()
                if r.filled_at and hasattr(r.filled_at, "isoformat")
                else (str(r.filled_at) if r.filled_at else None),
                "status": "unfilled" if r.filled_at is None else "filled",
            }
            for r in rows
        ],
    }


async def handle_get_liquidity_zones(args: dict, **ctx) -> dict:
    session, symbol, _ = _get_session_and_symbol(args, ctx)
    if not symbol:
        return {"error": "Missing required parameter 'symbol'"}
    if not session:
        return {"status": "unavailable", "message": "Database session required for get_liquidity_zones"}

    timeframe = args.get("timeframe", "H4")
    limit = min(200, max(1, int(args.get("limit") or 20)))
    raw_rows: list[Any] = list(
        await _market_store().list_liquidity_zones(
            symbol=symbol,
            timeframe=timeframe,
            limit=limit + 1,
            tx=session,
        )
    )
    truncated = len(raw_rows) > limit
    rows = raw_rows[:limit]

    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "count": len(rows),
        "limit": limit,
        "truncated": truncated,
        "zones": [
            {
                "zone_high": r.zone_high,
                "zone_low": r.zone_low,
                "type": r.type,
                "label": "BSL" if "above" in str(r.type).lower() or "high" in str(r.type).lower() else "SSL",
                "side": "BSL" if "above" in str(r.type).lower() or "high" in str(r.type).lower() else "SSL",
                "tag": "BSL (Buy-side Liquidity)"
                if "above" in str(r.type).lower() or "high" in str(r.type).lower()
                else "SSL (Sell-side Liquidity)",
                "identified_at": r.identified_at.isoformat()
                if hasattr(r.identified_at, "isoformat")
                else str(r.identified_at),
            }
            for r in rows
        ],
    }


async def handle_get_volume_profile(args: dict, **ctx) -> dict:
    session, symbol, settings = _get_session_and_symbol(args, ctx)
    if not symbol:
        return {"error": "Missing required parameter 'symbol'"}
    if not session:
        return {"status": "unavailable", "message": "Database session required for volume profile"}

    try:
        from monika.application.analysis.calculators.volume_profile import compute_anchored_vwap, compute_volume_profile

        anchor_mode = args.get("anchor_mode", "daily")
        vp = await compute_volume_profile(session, symbol, settings)
        vwap = await compute_anchored_vwap(session, symbol, anchor_mode=anchor_mode)
        return {"symbol": symbol, "volume_profile": vp, "anchored_vwap": vwap}
    except Exception as e:
        logger.debug(f"[{symbol}] Volume profile computation fallback: {e}")
        return {"symbol": symbol, "volume_profile": {}, "anchored_vwap": None, "note": str(e)}


async def handle_get_volume_profile_context(args: dict, **ctx) -> dict:
    return await handle_get_volume_profile(args, **ctx)


async def handle_get_liquidity_sweep_context(args: dict, **ctx) -> dict:
    session, symbol, settings = _get_session_and_symbol(args, ctx)
    if not symbol:
        return {"error": "Missing required parameter 'symbol'"}
    if not session:
        return {"status": "unavailable", "message": "Database session required for liquidity sweep"}

    timeframe = args.get("timeframe", "H1")
    mode = args.get("mode", "auto")

    try:
        from monika.application.analysis.calculators.liquidity_sweep_detector import detect_liquidity_sweep

        return dict(await detect_liquidity_sweep(session, symbol, settings, timeframe=timeframe, mode=mode))
    except Exception as e:
        logger.debug(f"[{symbol}] Liquidity sweep detection error: {e}")
        return {"symbol": symbol, "timeframe": timeframe, "status": "unavailable", "error": str(e)}


def register_smc_tools():
    registry = ToolRegistry.get_instance()
    tools = [
        ToolDefinition(
            name="get_order_blocks",
            description="Fetch active institutional order blocks for a symbol.",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "timeframe": {"type": "string"}},
            },
            handler=handle_get_order_blocks,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_fvg_zones",
            description="Fetch unmitigated Fair Value Gaps (FVG) and imbalance zones.",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "timeframe": {"type": "string"}},
            },
            handler=handle_get_fvg_zones,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_liquidity_zones",
            description="Fetch liquidity pools (equal highs, equal lows, buy/sell stops).",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "timeframe": {"type": "string"}},
            },
            handler=handle_get_liquidity_zones,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_volume_profile",
            description="Fetch Point of Control (POC), Value Area High (VAH), and Value Area Low (VAL).",
            parameters={"type": "object", "properties": {"symbol": {"type": "string"}}},
            handler=handle_get_volume_profile,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_volume_profile_context",
            description="Fetch volume profile and anchored VWAP context.",
            parameters={"type": "object", "properties": {"symbol": {"type": "string"}}},
            handler=handle_get_volume_profile_context,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_liquidity_sweep_context",
            description="Detect recent liquidity sweeps for a symbol.",
            parameters={"type": "object", "properties": {"symbol": {"type": "string"}}},
            handler=handle_get_liquidity_sweep_context,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_inducements",
            description="Detect Inducement (IDM) price level and validation status.",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "timeframe": {"type": "string"}},
            },
            handler=handle_get_inducements,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_breaker_blocks",
            description="Detect Breaker Blocks formed by failed order blocks with polarity inversion.",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "timeframe": {"type": "string"}},
            },
            handler=handle_get_breaker_blocks,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_judas_swing",
            description="Detect London Open (08:00 UTC) Judas Swing false breakout trap.",
            parameters={"type": "object", "properties": {"symbol": {"type": "string"}}},
            handler=handle_get_judas_swing,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_equal_highs_lows",
            description="Detect Equal Highs (EQH) and Equal Lows (EQL) engineered liquidity pools.",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "timeframe": {"type": "string"}},
            },
            handler=handle_get_equal_highs_lows,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_wick_to_wick_fvg",
            description="Detect wick-to-wick shadow Fair Value Gaps on higher timeframes.",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "timeframe": {"type": "string"}},
            },
            handler=handle_get_wick_to_wick_fvg,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_smt_divergence",
            description="Detect Smart Money Technique (SMT) divergence between correlated or inversely correlated pairs.",
            parameters={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "compared_to": {"type": "string"},
                    "timeframe": {"type": "string"},
                },
            },
            handler=handle_get_smt_divergence,
            toolset="smc",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_inverted_fvg",
            description="Fetch Inverted Fair Value Gaps (IFVG) where broken gaps flipped into institutional support/resistance.",
            parameters={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "timeframe": {"type": "string"},
                    "lookback": {"type": "integer"},
                },
            },
            handler=handle_get_inverted_fvg,
            toolset="smc",
            requires_db=True,
        ),
    ]
    for t in tools:
        registry.register(t)


register_smc_tools()

__all__ = [
    "handle_get_breaker_blocks",
    "handle_get_equal_highs_lows",
    "handle_get_fvg_zones",
    "handle_get_inducements",
    "handle_get_inverted_fvg",
    "handle_get_judas_swing",
    "handle_get_liquidity_sweep_context",
    "handle_get_liquidity_zones",
    "handle_get_order_blocks",
    "handle_get_smt_divergence",
    "handle_get_volume_profile",
    "handle_get_volume_profile_context",
    "handle_get_wick_to_wick_fvg",
    "register_smc_tools",
]
