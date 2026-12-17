# ==============================================================================
# File: plugins/brokers/mt5_local/mt5_plugin.py
# ==============================================================================

"""
MetaTrader 5 Windows Local Broker Plugin.
Standardized BrokerPlugin wrapper for local MT5 terminal IPC connection.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from monika.application.plugins.engine.contract import PluginCategory, PluginMetadata, PluginOrigin
from monika.domain.execution.broker_plugin import (
    AccountInfo,
    BrokerInstrumentSpec,
    BrokerPlugin,
    DealData,
    ExitReason,
    PositionData,
    TickData,
)
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort

logger = logging.getLogger("TradingAgent.Plugins.MT5Local")


class MT5LocalBrokerPlugin(BrokerPlugin):
    metadata = PluginMetadata(
        id="mt5_local",
        name="MetaTrader 5 Windows Local Broker",
        version="1.0.0",
        category=PluginCategory.BROKER,
        description="Live execution broker connecting to local MT5 Windows terminal via IPC",
        author="Monika Core Team",
        origin=PluginOrigin.BUILTIN,
        is_core=True,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.mt5_client: Any = None
        self._dry_run: bool = False

    async def on_register(self, container, event_bus) -> None:
        try:
            root_settings = container.get("settings") or self.config
        except Exception:
            root_settings = self.config
        from monika.core.container import resolve_port

        self.mt5_client = resolve_port("broker_gateway_port", BrokerGatewayPort).create_terminal_client(
            root_settings if isinstance(root_settings, dict) else {}
        )
        container.register("broker", self)
        container.register("mt5_client", self.mt5_client)
        logger.info("[MT5LocalBrokerPlugin] Registered in DI container")

    async def connect(self) -> bool:
        if self.mt5_client:
            return await self.mt5_client.connect()
        return False

    async def disconnect(self) -> None:
        if self.mt5_client:
            await self.mt5_client.disconnect()

    async def is_connected(self) -> bool:
        if self.mt5_client:
            return await self.mt5_client.is_connected()
        return False

    async def ensure_connected(self) -> bool:
        if self.mt5_client and hasattr(self.mt5_client, "ensure_connected"):
            return await self.mt5_client.ensure_connected()
        return await self.is_connected()

    async def get_tick(self, symbol: str) -> Optional[TickData]:
        if not self.mt5_client:
            return None
        try:
            cur = await self.mt5_client.get_current_price(symbol)
            if cur:
                bid = float(cur.get("bid", 0.0))
                ask = float(cur.get("ask", 0.0))
                return TickData(
                    symbol=symbol.upper(),
                    bid=bid,
                    ask=ask,
                    last=float(cur.get("last", ask)),
                    spread=round(ask - bid, 5),
                    time=cur.get("time", datetime.now(timezone.utc)),
                )
        except Exception as e:
            logger.debug(f"[MT5LocalBrokerPlugin] get_tick error: {e}")
        return None

    async def get_symbol_spec(self, symbol: str) -> BrokerInstrumentSpec:
        sym = symbol.upper()
        if self.mt5_client:
            try:
                info = await self.mt5_client.get_symbol_info(sym)
                if info:
                    cs = float(info.get("trade_contract_size") or info.get("contract_size") or 100000.0)
                    pt = float(info.get("point") or 0.0001)
                    digits = int(info.get("digits", 5) or 5)
                    pip_sz = pt * (10 if digits in (5, 3) else 1)
                    return BrokerInstrumentSpec(
                        symbol=sym,
                        contract_size=cs,
                        pip_size=pip_sz,
                        min_lot=float(info.get("volume_min") or 0.01),
                        max_lot=float(info.get("volume_max") or 500.0),
                        lot_step=float(info.get("volume_step") or 0.01),
                        stops_level_pips=float(info.get("trade_stops_level") or info.get("stops_level") or 0.0),
                    )
            except Exception as e:
                logger.debug(f"[MT5LocalBrokerPlugin] get_symbol_spec error: {e}")
        from monika.domain.risk.position_sizing import get_instrument_spec

        ds = get_instrument_spec(sym)
        if ds is None:
            raise ValueError(f"Unknown instrument specification: {sym}")
        return BrokerInstrumentSpec(
            symbol=sym,
            contract_size=ds.contract_size,
            pip_size=ds.pip_size,
            min_lot=ds.min_lot,
            max_lot=ds.max_lot,
            lot_step=ds.lot_step,
            stops_level_pips=ds.stops_level_pips,
        )

    async def get_open_positions(self, symbol: Optional[str] = None) -> List[PositionData]:
        from monika.core.exceptions import BrokerQueryError

        if not self.mt5_client:
            raise BrokerQueryError("[MT5LocalBrokerPlugin] get_open_positions failed: MT5 client not initialized")
        try:
            raw_pos = await self.mt5_client.get_open_positions(symbol)
            if raw_pos is None:
                raise BrokerQueryError("[MT5LocalBrokerPlugin] get_open_positions returned None")
            result = []
            for p in raw_pos:
                result.append(
                    PositionData(
                        ticket=int(p.get("ticket", 0)),
                        symbol=str(p.get("symbol", "")).upper(),
                        direction="buy" if p.get("type", 0) == 0 else "sell",
                        volume=float(p.get("volume", 0.0)),
                        open_price=float(p.get("open_price", p.get("price_open", 0.0))),
                        sl=float(p["sl"]) if p.get("sl") else None,
                        tp=float(p["tp"]) if p.get("tp") else None,
                        pnl=float(p.get("profit", 0.0)),
                        magic=int(p.get("magic", 0)),
                        comment=str(p.get("comment", "")),
                        is_paper=False,
                    )
                )
            return result
        except BrokerQueryError:
            raise
        except Exception as e:
            logger.error(f"[MT5LocalBrokerPlugin] get_open_positions error: {e}")
            raise BrokerQueryError(f"[MT5LocalBrokerPlugin] get_open_positions failed: {e}") from e

    async def get_account_info(self) -> AccountInfo:
        from monika.core.exceptions import BrokerQueryError

        if not self.mt5_client:
            raise BrokerQueryError("[MT5LocalBrokerPlugin] get_account_info failed: MT5 client not initialized")
        try:
            acc = await self.mt5_client.get_account_info()
            if not acc or not isinstance(acc, dict):
                raise BrokerQueryError("[MT5LocalBrokerPlugin] get_account_info returned empty payload")
            return AccountInfo(
                balance=float(acc.get("balance", 0.0)),
                equity=float(acc.get("equity", 0.0)),
                margin=float(acc.get("margin", 0.0)),
                free_margin=float(acc.get("margin_free", acc.get("free_margin", 0.0))),
                leverage=float(acc.get("leverage", 100.0)),
                currency=str(acc.get("currency", "USD")),
            )
        except BrokerQueryError:
            raise
        except Exception as e:
            logger.error(f"[MT5LocalBrokerPlugin] get_account_info error: {e}")
            raise BrokerQueryError(f"[MT5LocalBrokerPlugin] get_account_info failed: {e}") from e

    async def submit_order(self, order: Any, **kwargs) -> Dict[str, Any]:
        import math

        if not self.mt5_client:
            return {"success": False, "error": "MT5 client not initialized"}
        raw_vol: Any = None
        if isinstance(order, dict):
            sym = order.get("symbol", "")
            direction = str(order.get("direction", "buy")).lower()
            raw_vol = order.get("volume", order.get("requested_volume"))
            price = order.get("price", order.get("requested_price", None))
            sl = kwargs.pop("sl", order.get("sl", None))
            tp = kwargs.pop("tp", order.get("tp", None))
        elif isinstance(order, str):
            sym = order
            direction = str(kwargs.pop("direction", "buy")).lower()
            raw_vol = kwargs.pop("volume", None)
            price = kwargs.pop("price", None)
            sl = kwargs.pop("sl", None)
            tp = kwargs.pop("tp", None)
        else:
            sym = getattr(order, "symbol", "")
            direction = str(getattr(order, "direction", "buy")).lower()
            raw_vol = getattr(order, "requested_volume", getattr(order, "volume", None))
            price = getattr(order, "requested_price", getattr(order, "price", None))
            sl = kwargs.pop("sl", getattr(order, "sl", None))
            tp = kwargs.pop("tp", getattr(order, "tp", None))

        if isinstance(raw_vol, bool) or raw_vol is None:
            return {"success": False, "error": "Invalid or missing order volume (fail-closed)"}
        try:
            volume = float(raw_vol)
        except TypeError, ValueError:
            return {"success": False, "error": f"Unparseable order volume: {raw_vol!r} (fail-closed)"}
        if not math.isfinite(volume) or volume <= 0.0:
            return {"success": False, "error": f"Order volume must be finite and > 0, got {volume} (fail-closed)"}
        if not str(sym or "").strip():
            return {"success": False, "error": "Missing order symbol (fail-closed)"}

        return await self.mt5_client.place_order(
            symbol=sym,
            direction=direction,
            volume=volume,
            price=price,
            sl=sl,
            tp=tp,
            **kwargs,
        )

    async def cancel_order(self, client_order_id: str, ticket: Optional[int] = None) -> bool:
        if not self.mt5_client:
            return False
        if ticket is not None:
            res = await self.mt5_client.cancel_order(ticket)
            return bool(res.get("success", False)) if isinstance(res, dict) else bool(res)
        return False

    async def modify_position(self, ticket: int, sl: Optional[float] = None, tp: Optional[float] = None) -> bool:
        if not self.mt5_client:
            return False
        res = await self.mt5_client.modify_position(ticket=ticket, sl=sl, tp=tp)
        return bool(res.get("success", False)) if isinstance(res, dict) else bool(res)

    async def close_position(self, ticket: int, lots: Optional[float] = None) -> Dict[str, Any]:
        if not self.mt5_client:
            return {"success": False, "error": "MT5 client not initialized"}
        return await self.mt5_client.close_position(ticket=ticket, volume=lots)

    async def close_all_positions(self, comment: str = "KillSwitch") -> Dict[str, Any]:
        if not self.mt5_client:
            return {"success": False, "error": "MT5 client not initialized"}
        return await self.mt5_client.close_all_positions(comment=comment)
