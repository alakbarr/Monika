# ==============================================================================
# File: analysis/tools/handlers/position_mgmt.py
# ==============================================================================

"""
Position management and execution proposal handlers.
Direct execution without circular trampolines.
"""

import logging
import math
from typing import Any, Dict, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.domain.position_handlers import PositionToolHandlers
from monika.application.analysis.tools.domain.pretrade_math_handlers import ExecutionToolHandlers
from monika.application.analysis.tools.registry import register_tool
from monika.domain.ports.tool_trade_intel_runtime_port import ToolTradeIntelRuntimePort
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort

logger = logging.getLogger("TradingAgent.Tools.PositionMgmt")


def _store() -> ToolTradeIntelStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_trade_intel_store", ToolTradeIntelStorePort)


def _runtime() -> ToolTradeIntelRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_trade_intel_runtime_port", ToolTradeIntelRuntimePort)


async def handle_get_open_positions(session: Optional[Any] = None, settings: Optional[dict] = None, **kwargs) -> Any:
    handlers = PositionToolHandlers(settings)
    return await handlers.get_open_positions(session=session)


async def handle_get_pending_orders(
    args: Optional[dict] = None, session: Optional[Any] = None, settings: Optional[dict] = None, **kwargs
) -> Any:
    handlers = PositionToolHandlers(settings)
    sym = args.get("symbol") if args else None
    return await handlers.get_pending_orders(symbol=sym, session=session)


async def handle_get_account_info(
    session: Optional[Any] = None, settings: Optional[dict] = None, **kwargs
) -> Optional[Dict[str, Any]]:
    handlers = PositionToolHandlers(settings)
    return await handlers.get_account_info(session=session)


async def handle_get_risk_state(
    session: Optional[Any] = None, settings: Optional[dict] = None, **kwargs
) -> Dict[str, Any]:
    handlers = PositionToolHandlers(settings)
    return await handlers.get_risk_state(session=session)


async def handle_propose_action(inp: dict, session: Optional[Any] = None, **kwargs) -> dict:
    raw_params = inp.get("params")
    params: dict[str, Any] = dict(raw_params) if isinstance(raw_params, dict) else {}
    action_type = str(inp.get("action_type") or "")
    if action_type == "place_order":
        order_type = str(params.get("order_type") or "market").lower()
        symbol = str(params.get("symbol") or "").strip().upper().replace("/", "")
        if order_type == "market" and symbol and params.get("entry_price") is None:
            snap_px: Optional[float] = None
            settings = kwargs.get("settings") or getattr(kwargs.get("executor"), "settings", None) or {}
            try:
                client: Any = _runtime().get_broker_client(settings)
                if client is not None and callable(getattr(client, "get_current_price", None)):
                    tick = await client.get_current_price(symbol)
                    if isinstance(tick, dict):
                        direction = str(params.get("direction") or "buy").lower()
                        raw_px = (
                            tick.get("ask") or tick.get("bid")
                            if direction == "buy"
                            else tick.get("bid") or tick.get("ask")
                        )
                        if raw_px is not None and float(raw_px) > 0:
                            snap_px = float(raw_px)
            except Exception:
                snap_px = None
            if snap_px is not None:
                params["entry_price"] = snap_px
                params["_proposed_price_snapshot"] = snap_px
                params["proposed_at"] = clock.now().isoformat()
            else:
                params["_entry_snapshot_missing"] = True
        params.pop("account_equity", None)

    if session:
        await _store().log_activity(
            tx=session,
            category="telegram",
            description=f"Action proposed: {inp.get('action_type')} — {inp.get('reason', '')}",
            actor="ai_agent",
            timestamp=clock.now(),
            commit=True,
        )
    return {
        "status": "proposed",
        "message": "Action logged. Telegram confirmation will be sent by the bot layer.",
        "action_type": inp.get("action_type"),
        "params": params if isinstance(raw_params, dict) else raw_params,
    }


async def handle_calculate_position_size(
    args: dict,
    session: Optional[Any] = None,
    settings: Optional[dict] = None,
    executor: Optional[Any] = None,
    **kwargs,
) -> dict:
    handlers = ExecutionToolHandlers(settings or getattr(executor, "settings", {}))
    sym = None
    if executor and hasattr(executor, "_resolve_symbol"):
        sym = executor._resolve_symbol(args)
    symbol = sym or args.get("symbol") or getattr(executor, "symbol", "EURUSD")
    clean_sym = symbol.strip().upper().replace("/", "")

    entry_price = float(args.get("entry_price") or 0.0)
    stop_loss = float(args.get("stop_loss") or 0.0)
    risk_pct = float(args.get("risk_percent") or args.get("risk_pct") or 1.0)
    effective_session = session or getattr(executor, "session", None)

    # Fallback to current market price if entry price is not provided
    if entry_price <= 0:
        try:
            client: Any = _runtime().get_broker_client(settings or getattr(executor, "settings", {}))
            if client:
                tick = await client.get_current_price(clean_sym)
                if tick and tick.get("bid"):
                    entry_price = float(tick["bid"])
        except Exception as exc:
            logger.debug("Pre-sizing current price lookup skipped for %s: %s", clean_sym, exc)

    # Fail-Closed invariant: stop loss is strictly required for risk-bounded position sizing
    if stop_loss <= 0:
        return {
            "status": "error",
            "error": "CALCULATION_REJECTED: Valid positive stop_loss price is strictly required for position sizing (Fail-Closed).",
            "lots": 0.0,
            "risk_amount": 0.0,
            "units": 0,
        }

    account_equity_val = float(args.get("account_equity") or args.get("equity") or args.get("capital") or 0.0)
    extra_kwargs = {
        k: v for k, v in args.items() if k not in ("symbol", "entry_price", "stop_loss", "risk_pct", "risk_percent")
    }
    if account_equity_val > 0:
        extra_kwargs["account_equity"] = account_equity_val

    return await handlers.calculate_position_size(
        symbol=clean_sym,
        entry_price=entry_price,
        stop_loss=stop_loss,
        risk_pct=risk_pct,
        session=effective_session,
        **extra_kwargs,
    )


async def handle_calculate_margin(
    args: dict,
    session: Optional[Any] = None,
    settings: Optional[dict] = None,
    executor: Optional[Any] = None,
    **kwargs,
) -> dict:
    handlers = ExecutionToolHandlers(settings or getattr(executor, "settings", {}))
    sym = None
    if executor and hasattr(executor, "_resolve_symbol"):
        sym = executor._resolve_symbol(args)
    symbol = sym or args.get("symbol") or getattr(executor, "symbol", "EURUSD")
    lot_size = float(args.get("lot_size") or args.get("lots") or args.get("volume") or 1.0)
    action = args.get("action", "buy")
    raw_price = args.get("price")
    price = float(raw_price) if raw_price is not None else None
    return await handlers.calculate_margin(symbol=symbol, lot_size=lot_size, action=action, price=price)


@register_tool(
    "get_open_positions", aliases=["get_open_position", "get_positions"], category="POSITION", parallel_safe=True
)
class GetOpenPositionsHandler(ToolHandler):
    name = "get_open_positions"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        settings = getattr(executor, "settings", {}) or {}
        return await handle_get_open_positions(session=session, settings=settings, **kwargs)


@register_tool(
    "get_pending_orders",
    aliases=["get_pending_order", "get_orders", "pending_orders"],
    category="POSITION",
    parallel_safe=True,
)
class GetPendingOrdersHandler(ToolHandler):
    name = "get_pending_orders"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        settings = getattr(executor, "settings", {}) or {}
        return await handle_get_pending_orders(args=args, session=session, settings=settings, **kwargs)


@register_tool("get_account_info", aliases=["account_info", "account_balance"], category="POSITION", parallel_safe=True)
class GetAccountInfoHandler(ToolHandler):
    name = "get_account_info"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        settings = getattr(executor, "settings", {}) or {}
        return await handle_get_account_info(session=session, settings=settings, **kwargs)


@register_tool(
    "propose_action",
    aliases=["submit_action_proposal"],
    category="EXECUTION",
    parallel_safe=False,
    input_examples=[
        {
            "action_type": "modify_sl_tp",
            "params": {"ticket": 123456, "sl": 1.082, "tp": 1.092},
            "reason": "Move stop loss to breakeven after +1.0R impulse",
        },
        {
            "action_type": "partial_close_and_breakeven",
            "params": {"ticket": 123456, "volume": 0.05, "reason": "Lock 50% at H4 liquidity"},
            "reason": "Reduce risk ahead of CPI release",
        },
    ],
)
class ProposeActionHandler(ToolHandler):
    name = "propose_action"
    category = "EXECUTION"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_propose_action(args, session=session, **kwargs)


@register_tool(
    "calculate_position_size",
    aliases=["calculate_size", "position_size"],
    category="EXECUTION",
    parallel_safe=True,
    input_examples=[
        {
            "symbol": "EURUSD",
            "entry_price": 1.085,
            "stop_loss": 1.081,
            "take_profit": 1.093,
            "direction": "buy",
            "risk_pct": 1.0,
        },
        {
            "symbol": "XAUUSD",
            "entry_price": 2650.0,
            "stop_loss": 2670.0,
            "take_profit": 2610.0,
            "direction": "sell",
            "risk_pct": 0.5,
        },
    ],
)
class CalculatePositionSizeHandler(ToolHandler):
    name = "calculate_position_size"
    category = "EXECUTION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_calculate_position_size(args, session=session, executor=executor, **kwargs)


@register_tool(
    "calculate_margin", aliases=["calc_margin", "margin_calculator"], category="EXECUTION", parallel_safe=True
)
class CalculateMarginHandler(ToolHandler):
    name = "calculate_margin"
    category = "EXECUTION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_calculate_margin(args, session=session, executor=executor, **kwargs)


@register_tool("get_risk_state", aliases=["risk_state", "current_risk_state"], category="POSITION", parallel_safe=True)
class GetRiskStateHandler(ToolHandler):
    name = "get_risk_state"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        settings = getattr(executor, "settings", {}) or {}
        return await handle_get_risk_state(session=session, settings=settings, **kwargs)


async def handle_set_trailing_stop(
    args: dict,
    session: Optional[Any] = None,
    settings: Optional[dict] = None,
    executor: Optional[Any] = None,
    **kwargs,
) -> dict:
    effective_session = session or getattr(executor, "session", None)
    if not effective_session:
        return {"success": False, "error": "No database session available"}

    ticket = args.get("ticket")
    symbol = args.get("symbol")
    if not ticket and not symbol:
        return {
            "success": False,
            "error": "Target 'ticket' or 'symbol' is required for set_trailing_stop (bulk account-wide modification forbidden).",
        }
    trailing_pips = args.get("trailing_pips") or args.get("pips")
    trailing_pct = args.get("trailing_pct") or args.get("pct")
    trail_atr_multiple = args.get("trail_atr_multiple")
    breakeven_pips = args.get("breakeven_pips")
    only_profit = args.get("only_profit", False)

    override_data = {}
    warning_msg = None
    for param_name, raw_val in (
        ("trailing_pips", trailing_pips),
        ("trailing_pct", trailing_pct),
        ("trail_atr_multiple", trail_atr_multiple),
        ("breakeven_pips", breakeven_pips),
    ):
        if raw_val is not None:
            try:
                f_val = float(raw_val)
            except TypeError, ValueError:
                return {"success": False, "error": f"Invalid non-numeric {param_name}: {raw_val!r}"}
            if not math.isfinite(f_val) or f_val <= 0.0:
                return {
                    "success": False,
                    "error": f"Parameter '{param_name}' must be finite and > 0 (got {raw_val!r}).",
                }

    try:
        import inspect

        from monika.application.bootstrap import resolve_shared_risk_gate

        rg = getattr(executor, "risk_gate", None) or resolve_shared_risk_gate(settings=settings or {})
        pause_fn = getattr(rg, "_check_system_paused", None)
        if callable(pause_fn):
            maybe_coro = pause_fn(effective_session)
            pause_res = await maybe_coro if inspect.isawaitable(maybe_coro) else maybe_coro
            if isinstance(pause_res, tuple) and len(pause_res) == 2:
                is_paused, pause_reason = pause_res
                if is_paused and args.get("disabled"):
                    return {
                        "success": False,
                        "error": f"RiskGate blocked disabling trailing stop while system is paused: {pause_reason}",
                    }
    except Exception as rg_err:
        logger.debug(f"[TrailingStop] RiskGate pause check note: {rg_err}")

    if trailing_pips is not None:
        pips_val = float(trailing_pips)
        override_data["trailing_pips"] = pips_val
        if symbol and "BTC" in symbol.upper() and pips_val < 100:
            warning_msg = (
                f"Trailing stop {pips_val} pips pada {symbol} bernilai ${pips_val:.2f} (sangat ketat untuk aset $60k+). "
                f"Disarankan menggunakan trail_atr_multiple atau trailing_pips >= 250."
            )
            logger.warning(f"[TrailingStop] {warning_msg}")
    if trailing_pct is not None:
        override_data["trailing_pct"] = float(trailing_pct)
    if breakeven_pips is not None:
        override_data["breakeven_pips"] = float(breakeven_pips)
    if trail_atr_multiple is not None:
        override_data["trail_atr_multiple"] = float(trail_atr_multiple)
    if args.get("disabled"):
        if not args.get("confirm_disable"):
            return {
                "success": False,
                "error": "Disabling trailing stop increases drawdown risk and requires explicit confirm_disable=True.",
            }
        override_data["disabled"] = True

    clean_sym = symbol.strip().upper().replace("/", "") if symbol else None
    positions: list[Any] = await _store().list_open_positions(
        tx=effective_session,
        broker_ticket=int(ticket) if ticket else None,
        symbol=clean_sym,
    )
    if not positions:
        return {"success": True, "updated_count": 0, "message": "No matching open positions found."}

    import json

    updated = []
    for pos in positions:
        if only_profit and pos.pnl is not None and pos.pnl <= 0:
            continue
        pos.trailing_override_json = json.dumps(override_data)
        updated.append(pos.mt5_ticket)

    await _store().commit_tx(tx=effective_session)
    res = {
        "success": True,
        "updated_count": len(updated),
        "updated_tickets": updated,
        "override_config": override_data,
        "message": f"Updated trailing stop configuration for {len(updated)} position(s).",
    }
    if warning_msg:
        res["warning"] = warning_msg
    return res


@register_tool(
    "set_trailing_stop",
    aliases=["configure_trailing_stop", "update_trailing_stop"],
    category="POSITION",
    parallel_safe=False,
)
class SetTrailingStopHandler(ToolHandler):
    name = "set_trailing_stop"
    category = "POSITION"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        settings = getattr(executor, "settings", {}) or {}
        return await handle_set_trailing_stop(args, session=session, settings=settings, executor=executor, **kwargs)
