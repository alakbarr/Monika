"""
Trading execution and submission tool handlers and self-registration.
Direct execution without circular trampolines.
"""

import json
import logging
from typing import Any, Dict, Optional

from monika.application.analysis.tools.registry import ToolDefinition, ToolRegistry

logger = logging.getLogger("TradingAgent.Tools.Trading")


async def handle_submit_asset_analysis(args: dict, **ctx) -> dict:
    from monika.application.analysis.tools.handlers.analysis_submit import handle_submit_asset_analysis as _submit_asset

    session = ctx.get("session") or getattr(ctx.get("executor"), "session", None)
    return await _submit_asset(args, session=session, executor=ctx.get("executor"))


async def handle_submit_fundamental_brief(args: dict, **ctx) -> dict:
    from monika.application.analysis.tools.handlers.analysis_submit import (
        handle_submit_fundamental_brief as _submit_brief,
    )

    session = ctx.get("session") or getattr(ctx.get("executor"), "session", None)
    return await _submit_brief(args, session=session, executor=ctx.get("executor"))


async def handle_get_open_positions(args: dict, **ctx) -> Any:
    from monika.application.analysis.tools.handlers.position_mgmt import handle_get_open_positions as _get_pos

    session = ctx.get("session") or getattr(ctx.get("executor"), "session", None)
    return await _get_pos(session=session, **args)


async def handle_get_trade_history(args: dict, **ctx) -> dict:
    from monika.application.analysis.tools.handlers.trade_intel import handle_get_trade_history as _get_history

    session = ctx.get("session") or getattr(ctx.get("executor"), "session", None)
    return await _get_history(args, session=session, executor=ctx.get("executor"))


async def handle_calculate_position_size(args: dict, **ctx) -> dict:
    from monika.application.analysis.tools.handlers.position_mgmt import handle_calculate_position_size as _calc_size

    session = ctx.get("session") or getattr(ctx.get("executor"), "session", None)
    return await _calc_size(args, session=session, executor=ctx.get("executor"))


async def handle_get_swap_rates(args: dict, **ctx) -> dict:
    from monika.domain.market.swap_estimator import FALLBACK_SWAP

    symbol = args.get("symbol")
    executor = ctx.get("executor")
    mt5_client = getattr(executor, "mt5_client", None) if executor else None

    if symbol:
        sym_clean = symbol.upper()
        res = {"symbol": sym_clean, "wednesday_multiplier": 3.0, "rollover_time_utc": "21:00"}
        info = None
        if mt5_client:
            try:
                info = await mt5_client.get_symbol_info(sym_clean)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
        if info:
            res["swap_long"] = info.get("swap_long")
            res["swap_short"] = info.get("swap_short")
            res["source"] = "mt5_live"
        else:
            fb = FALLBACK_SWAP.get(sym_clean, {"long": -3.0, "short": -3.0})
            res["swap_long"] = fb.get("long", -3.0)
            res["swap_short"] = fb.get("short", -3.0)
            res["source"] = "fallback_estimate"
        return res
    else:
        out = {}
        for sym, rates in FALLBACK_SWAP.items():
            out[sym] = {"swap_long": rates["long"], "swap_short": rates["short"]}
        return {
            "tracked_swaps": out,
            "wednesday_multiplier": 3.0,
            "rollover_time_utc": "21:00",
            "source": "fallback_rates",
        }


async def handle_calculate_confluence(args: dict, **ctx) -> dict:
    from monika.application.analysis.calculators.confluence_calculator import calculate_confluence

    symbol = str(args.get("symbol") or "EURUSD")
    direction = str(args.get("direction") or "buy")
    session = ctx.get("session") or getattr(ctx.get("executor"), "session", None)
    if not session:
        return {"error": "Database session required for calculate_confluence"}
    return await calculate_confluence(session=session, symbol=symbol, direction=direction)


async def handle_get_slippage_summary(args: dict, **ctx) -> dict:
    from datetime import timedelta

    from sqlalchemy import select

    import monika.core.primitives.clock as clock
    from monika.application.backtest.outcome_evaluator import ASSET_FRICTION_PROFILE
    from monika.infrastructure.database.models import Order

    symbol = str(args.get("symbol") or "EURUSD").upper()
    days_back = int(args.get("days_back", 30))
    profile = ASSET_FRICTION_PROFILE.get(symbol, {"spread_pips": 1.5, "slippage_pips": 0.5})

    session = ctx.get("session") or getattr(ctx.get("executor"), "session", None)
    samples: list[float] = []
    if session is not None and hasattr(session, "execute"):
        try:
            cutoff = clock.now() - timedelta(days=max(1, days_back))
            stmt = select(Order.slippage_pips).where(
                Order.symbol == symbol,
                Order.slippage_pips.is_not(None),
                Order.created_at >= cutoff,
            )
            res = await session.execute(stmt)
            if hasattr(res, "scalars"):
                for val in res.scalars().all():
                    if isinstance(val, (int, float)):
                        samples.append(float(val))
        except Exception as exc:
            logger.debug(f"[get_slippage_summary] DB query fallback for {symbol}: {exc}")

    if samples:
        avg_slip = round(sum(samples) / len(samples), 4)
        max_slip = round(max(samples), 4)
        return {
            "status": "success",
            "symbol": symbol,
            "days_back": days_back,
            "sample_count": len(samples),
            "data_source": "historical_execution_records",
            "average_slippage_pips": avg_slip,
            "max_slippage_pips": max_slip,
            "typical_spread_pips": profile.get("spread_pips", 1.2),
            "slippage_drag_status": "ELEVATED"
            if avg_slip > float(profile.get("slippage_pips", 0.5)) * 2.0
            else "NORMAL",
            "fill_quality": "EMPIRICAL",
        }

    return {
        "status": "success",
        "symbol": symbol,
        "days_back": days_back,
        "sample_count": 0,
        "data_source": "theoretical_friction_profile",
        "average_slippage_pips": profile.get("slippage_pips", 0.5),
        "typical_spread_pips": profile.get("spread_pips", 1.2),
        "slippage_drag_status": "NORMAL",
        "fill_quality": "ESTIMATED_THEORETICAL",
        "notice": "Zero closed trades observed in session/history for symbol; profile reflects conservative default friction parameters.",
    }


def register_trading_tools():
    registry = ToolRegistry.get_instance()
    try:
        from monika.application.analysis.tools.unified_registry import unified_tool_registry
    except Exception:
        unified_tool_registry = None
    tools = [
        ToolDefinition(
            name="submit_asset_analysis",
            description="Submit formal trading decision and setup parameters for an asset (Stage 2 output).",
            parameters={"type": "object", "properties": {"symbol": {"type": "string"}, "decision": {"type": "string"}}},
            handler=handle_submit_asset_analysis,
            toolset="trading",
            requires_db=True,
        ),
        ToolDefinition(
            name="submit_fundamental_brief",
            description="Submit macroeconomic analysis and currency biases (Stage 1 output).",
            parameters={"type": "object", "properties": {"macro_regime": {"type": "string"}}},
            handler=handle_submit_fundamental_brief,
            toolset="trading",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_open_positions",
            description="Fetch all active open trading positions from MT5.",
            parameters={"type": "object", "properties": {}},
            handler=handle_get_open_positions,
            toolset="trading",
            requires_db=False,
        ),
        ToolDefinition(
            name="get_trade_history",
            description="Fetch recent closed paper and live trading history.",
            parameters={"type": "object", "properties": {"limit": {"type": "integer"}}},
            handler=handle_get_trade_history,
            toolset="trading",
            requires_db=True,
        ),
        ToolDefinition(
            name="calculate_position_size",
            description="Calculate risk-adjusted position lot size for a setup.",
            parameters={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "entry_price": {"type": "number"},
                    "stop_loss": {"type": "number"},
                    "take_profit": {"type": "number"},
                },
            },
            handler=handle_calculate_position_size,
            toolset="trading",
            requires_db=True,
            is_concurrency_safe=True,
        ),
        ToolDefinition(
            name="get_swap_rates",
            description="Fetch overnight rollover swap rates (long and short) for trading symbols, including Wednesday 3x rollover info.",
            parameters={"type": "object", "properties": {"symbol": {"type": "string"}}},
            handler=handle_get_swap_rates,
            toolset="trading",
            requires_db=False,
        ),
        ToolDefinition(
            name="calculate_confluence",
            description="Calculates multi-layer analytical confluence score (0.0 to 1.0) and technical alignment.",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "direction": {"type": "string"}},
                "required": ["symbol", "direction"],
            },
            handler=handle_calculate_confluence,
            toolset="trading",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_slippage_summary",
            description="Retrieve execution slippage telemetry, average positive/negative slippage, and execution drift statistics.",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "days_back": {"type": "integer"}},
            },
            handler=handle_get_slippage_summary,
            toolset="trading",
            requires_db=False,
        ),
    ]
    for t in tools:
        registry.register(t)
        if unified_tool_registry is not None:
            unified_tool_registry.register_tool(
                name=t.name,
                category="TRADING",
                handler=t.handler,
                parameters_schema=t.parameters,
                description=t.description,
            )


register_trading_tools()
