"""Position, portfolio, and risk inspection tool handlers."""

import logging
from typing import Any, Dict, Optional

from monika.core.config.settings import (
    get_paper_trading_config,
    is_explicit_paper_mode,
    is_live_broker_account_payload,
)
from monika.domain.ports.tool_trade_intel_runtime_port import ToolTradeIntelRuntimePort
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort

logger = logging.getLogger("TradingAgent.PositionHandlers")


def _is_paper_client(client: Any) -> bool:
    return bool(getattr(client, "is_paper", False) or getattr(client, "is_simulated", False))


def _store() -> ToolTradeIntelStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_trade_intel_store", ToolTradeIntelStorePort)


def _runtime() -> ToolTradeIntelRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_trade_intel_runtime_port", ToolTradeIntelRuntimePort)


class PositionToolHandlers:
    """Handlers for account, position, and risk state inspection."""

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}

    async def get_open_positions(self, session: Optional[Any] = None, **kwargs) -> Any:
        explicit_paper = is_explicit_paper_mode(self.settings)
        positions: list[Any] = []
        try:
            client: Any = _runtime().get_broker_client(self.settings)
            if client and (not explicit_paper or _is_paper_client(client)):
                positions = await client.get_open_positions()
        except Exception as e:
            logger.debug(f"[PositionToolHandlers] MT5 get_open_positions error: {e}")
            positions = []

        if not positions and session:
            try:
                db_pos: list[Any] = []
                if not explicit_paper:
                    db_pos = await _store().list_open_positions(tx=session, is_paper=False)
                if db_pos:
                    positions = [
                        getattr(p, "to_dict")()
                        if hasattr(p, "to_dict")
                        else {
                            "ticket": getattr(p, "mt5_ticket", getattr(p, "id", None)),
                            "symbol": p.symbol,
                            "direction": p.direction,
                            "lots": getattr(p, "volume", getattr(p, "lots", 0.01)),
                            "entry_price": p.entry_price,
                            "stop_loss": getattr(p, "sl", getattr(p, "stop_loss", None)),
                            "take_profit": getattr(p, "tp", getattr(p, "take_profit", None)),
                            "status": p.status,
                            "pnl": getattr(p, "pnl", getattr(p, "unrealized_pnl", None)),
                        }
                        for p in db_pos
                    ]
                else:
                    paper_pos: list[Any] = await _store().list_open_paper_trades(tx=session)
                    if paper_pos:
                        positions = [
                            {
                                "ticket": f"PAPER-{p.id}",
                                "symbol": p.symbol,
                                "direction": p.direction,
                                "lots": getattr(p, "requested_lot", getattr(p, "volume", getattr(p, "lots", 0.01))),
                                "entry_price": p.entry_price,
                                "stop_loss": getattr(p, "stop_loss", getattr(p, "sl", None)),
                                "take_profit": getattr(p, "take_profit", getattr(p, "tp", None)),
                                "status": "paper_open",
                                "pnl": getattr(p, "pnl_pct", None),
                            }
                            for p in paper_pos
                        ]
            except Exception as dbe:
                logger.debug(f"[PositionToolHandlers] DB fallback error: {dbe}")

        # Enrich positions with live price, pips to SL, and pips to TP
        if positions:
            for p in positions:
                sym = p.get("symbol")
                if not sym:
                    continue
                cur_p = p.get("price_current")
                if not cur_p:
                    try:
                        client = _runtime().get_broker_client(self.settings)
                        if client:
                            price_info = await client.get_current_price(sym)
                            if price_info:
                                cur_p = (
                                    price_info.get("bid")
                                    if str(p.get("direction", "")).lower() == "buy"
                                    else price_info.get("ask")
                                )
                    except Exception as exc:
                        logger.debug("Live quote lookup failed for open position %s: %s", sym, exc)

                if not cur_p and session:
                    try:
                        cur_p = await _store().get_latest_price_close(tx=session, symbol=sym)
                    except Exception as exc:
                        logger.debug("DB latest price close lookup failed for %s: %s", sym, exc)

                if cur_p:
                    cur_p = float(cur_p)
                    p["price_current"] = round(cur_p, 5)
                    from monika.domain.risk.position_sizing import DEFAULT_INSTRUMENTS

                    spec = DEFAULT_INSTRUMENTS.get(sym.upper())
                    pip_size = (
                        spec.pip_size if spec else (0.01 if ("JPY" in sym or "XAU" in sym or "BTC" in sym) else 0.0001)
                    )
                    sl = p.get("stop_loss")
                    tp = p.get("take_profit")
                    entry = p.get("entry_price")
                    if sl is not None:
                        p["pips_to_sl"] = round(abs(cur_p - float(sl)) / pip_size, 1)
                    if tp is not None:
                        p["pips_to_tp"] = round(abs(float(tp) - cur_p) / pip_size, 1)
                    if entry is not None and (p.get("pnl") is None or p.get("pnl_usd") is None):
                        direction = (p.get("direction") or "buy").lower()
                        price_diff = (cur_p - float(entry)) if direction == "buy" else (float(entry) - cur_p)
                        lots = float(p.get("lots") or 0.01)
                        contract_size = (
                            spec.contract_size
                            if spec
                            else (100 if "XAU" in sym else (1.0 if "BTC" in sym or "ETH" in sym else 100000))
                        )
                        floating_usd = round(price_diff * lots * contract_size, 2)
                        p["unrealized_pnl_usd"] = floating_usd
                        if p.get("pnl") is None:
                            p["pnl"] = floating_usd

        return positions

    async def get_pending_orders(self, symbol: Optional[str] = None, session: Optional[Any] = None, **kwargs) -> Any:
        explicit_paper = is_explicit_paper_mode(self.settings)
        orders: list[Any] = []
        try:
            client: Any = _runtime().get_broker_client(self.settings)
            if client and (not explicit_paper or _is_paper_client(client)):
                orders = await client.get_orders(symbol=symbol)
        except Exception as e:
            logger.debug(f"[PositionToolHandlers] MT5 get_pending_orders error: {e}")
            orders = []
        if not orders and explicit_paper and session:
            try:
                orders = list(await _store().list_pending_paper_orders(tx=session, symbol=symbol))
            except Exception as dbe:
                logger.debug(f"[PositionToolHandlers] DB pending paper orders error: {dbe}")
        return orders

    async def get_account_info(self, session: Optional[Any] = None, **kwargs) -> Optional[Dict[str, Any]]:
        pt_cfg = get_paper_trading_config(self.settings)
        is_paper = bool(pt_cfg.get("enabled", True))
        explicit_paper = is_explicit_paper_mode(self.settings)
        info = None
        try:
            client: Any = _runtime().get_broker_client(self.settings)
            if client and (not explicit_paper or _is_paper_client(client)):
                info = await client.get_account_info()
        except Exception as e:
            logger.debug(f"[PositionToolHandlers] MT5 get_account_info notice: {e}")

        if info and is_paper and is_live_broker_account_payload(info):
            info = None

        if info and isinstance(info, dict) and (info.get("balance", 0) > 0 or info.get("equity", 0) > 0):
            return info

        # Fallback to paper trading account simulation if MT5 is offline/paper mode
        init_balance = float(pt_cfg.get("initial_balance", 10000.0))
        cur_balance = init_balance
        cur_equity = init_balance

        if session:
            try:
                closed_pct = await _store().get_closed_paper_pnl_pct_sum(tx=session)
                if closed_pct is not None:
                    cur_balance = round(init_balance * (1.0 + float(closed_pct) / 100.0), 2)

                open_trades: list[Any] = await _store().list_open_paper_trades(tx=session)
                floating_pnl = 0.0
                for ot in open_trades:
                    val_usd = getattr(ot, "pnl_usd", None)
                    if val_usd is not None and not isinstance(val_usd, property):
                        floating_pnl += float(val_usd)
                    elif ot.pnl_pct is not None:
                        floating_pnl += (float(ot.pnl_pct) / 100.0) * init_balance
                cur_equity = round(cur_balance + floating_pnl, 2)

            except Exception as pe:
                logger.debug(f"[PositionToolHandlers] Paper balance calculation: {pe}")

        return {
            "mode": "paper_trading",
            "balance": cur_balance,
            "equity": cur_equity,
            "margin": 0.0,
            "free_margin": cur_equity,
            "margin_level": 100.0,
            "margin_mode": "hedging",
            "allow_hedging": True,
            "currency": pt_cfg.get("currency", "USD"),
            "status": "active_simulation",
        }

    async def get_risk_state(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.domain.risk.risk_gate import get_current_risk_state

        return await get_current_risk_state(session=session)
