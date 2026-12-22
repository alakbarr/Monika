"""
MT5 Live Broker Adapter wrapping MT5Client for live and dry-run trading.
"""

import hashlib
import logging
import math
import time
from typing import Any, List, Optional

import monika.core.primitives.clock as clock
from monika.domain.execution.broker_plugin import normalize_order_request
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter, _get_pip_size

logger = logging.getLogger("TradingAgent.BrokerAdapter")


class MT5LiveAdapter(BrokerAdapter):
    """
    Adapter wrapping the live MT5Client instance.
    Directs orders to actual MetaTrader 5 terminal or simulated mock ticket if dry_run.
    """

    def __init__(
        self,
        mt5_client: Optional[Any] = None,
        settings: Optional[dict] = None,
        dry_run: bool = False,
        service: Optional[Any] = None,
    ):
        self._mt5 = mt5_client
        self.settings = settings or {}
        self._dry_run = dry_run
        self._service = service

    @property
    def dry_run(self) -> bool:
        if self._service is not None and hasattr(self._service, "dry_run"):
            return getattr(self._service, "dry_run")
        return self._dry_run

    @dry_run.setter
    def dry_run(self, val: bool):
        self._dry_run = val

    @property
    def mt5(self) -> Any:
        if self._service is not None and hasattr(self._service, "mt5") and self._service.mt5 is not None:
            return self._service.mt5
        if self._mt5 is None:
            from monika.infrastructure.brokers.mt5.client import MT5Client

            self._mt5 = (
                MT5Client._instance
                if MT5Client._instance is not None
                else MT5Client.get_instance(settings=self.settings)
            )
        return self._mt5

    @mt5.setter
    def mt5(self, val: Any):
        self._mt5 = val

    async def is_connected(self) -> bool:
        try:
            return await self.mt5.is_connected()
        except Exception:
            return False

    async def get_tick(self, symbol: str) -> dict:
        try:
            cur_price = await self.mt5.get_current_price(symbol)
            if cur_price:
                bid = float(cur_price.get("bid", 0.0))
                ask = float(cur_price.get("ask", 0.0))
                spread = round(ask - bid, 5)
                return {
                    "symbol": symbol,
                    "bid": bid,
                    "ask": ask,
                    "last": float(cur_price.get("last", ask)),
                    "spread": spread,
                    "time": cur_price.get("time", clock.now()),
                    "fetched_at": cur_price.get("fetched_at", time.time()),
                }
        except Exception as e:
            logger.debug(f"[MT5LiveAdapter] get_current_price failed for {symbol}: {e}")

        try:
            sp = await self.mt5.get_spread(symbol)
            bid = float(sp.get("bid", 0.0))
            ask = float(sp.get("ask", 0.0))
            spread = (
                round(ask - bid, 5) if (math.isfinite(ask) and math.isfinite(bid) and bid > 0.0 and ask >= bid) else 0.0
            )
            return {
                "symbol": symbol,
                "bid": bid,
                "ask": ask,
                "last": ask,
                "spread": spread,
                "time": clock.now(),
                "fetched_at": time.time(),
            }
        except Exception as e:
            logger.error(f"[MT5LiveAdapter] get_tick failed completely for {symbol}: {e}")
            return {
                "symbol": symbol,
                "bid": 0.0,
                "ask": 0.0,
                "last": 0.0,
                "spread": 0.0,
                "time": clock.now(),
                "error": str(e),
            }

    async def get_spread(self, symbol: str) -> dict:
        try:
            if hasattr(self.mt5, "get_spread"):
                sp = await self.mt5.get_spread(symbol)
                if sp and isinstance(sp, dict) and not sp.get("error"):
                    bid = float(sp.get("bid", 0.0))
                    ask = float(sp.get("ask", 0.0))
                    diff = max(0.0, ask - bid)
                    pip_size = _get_pip_size(symbol)
                    spread_pts = float(sp.get("spread_points") or sp.get("spread") or 0.0)
                    if spread_pts <= 0.0 and pip_size > 0:
                        spread_pts = round(diff / pip_size, 1)
                    return {
                        "symbol": symbol,
                        "spread_points": spread_pts,
                        "spread": spread_pts,
                        "bid": bid,
                        "ask": ask,
                        "spread_cost": diff,
                    }
        except Exception as e:
            logger.debug(f"[MT5LiveAdapter] mt5.get_spread failed for {symbol}: {e}")
        return await super().get_spread(symbol)

    async def get_bars(
        self,
        symbol: str,
        timeframe: str = "H1",
        count: int = 100,
    ) -> Any:
        """Retrieve historical OHLCV price bars from MT5 client."""
        try:
            return await self.mt5.get_rates(symbol=symbol, timeframe=timeframe, count=count)
        except Exception as e:
            logger.debug(f"[MT5LiveAdapter] get_bars failed for {symbol}: {e}")
            return []

    async def submit_order(self, order: Any, **kwargs) -> dict:
        raw_order = order
        order = normalize_order_request(order)
        pip_size = _get_pip_size(order.symbol)
        is_pending_type = (order.order_type or "market").upper() in (
            "LIMIT",
            "STOP",
            "BUY_LIMIT",
            "SELL_LIMIT",
            "BUY_STOP",
            "SELL_STOP",
        )

        if self.dry_run:
            seed = f"{order.symbol}_{clock.now().isoformat()}_{order.client_order_id}"
            mock_ticket = int(hashlib.md5(seed.encode()).hexdigest(), 16) % 9000000 + 1000000
            if is_pending_type:
                logger.info(
                    f"[MT5LiveAdapter] DRY RUN: Placed pending {order.order_type} {order.client_order_id} {order.direction} "
                    f"{order.requested_volume} lots for {order.symbol} (mock ticket: {mock_ticket})"
                )
                return {
                    "success": True,
                    "ticket": mock_ticket,
                    "price": order.requested_price,
                    "executed_volume": 0.0,
                    "slippage_pips": 0.0,
                    "status": "accepted",
                    "error": None,
                }
            logger.info(
                f"[MT5LiveAdapter] DRY RUN: Order {order.client_order_id} {order.direction} "
                f"{order.requested_volume} lots for {order.symbol} (mock ticket: {mock_ticket})"
            )
            return {
                "success": True,
                "ticket": mock_ticket,
                "price": order.requested_price,
                "executed_volume": order.requested_volume,
                "slippage_pips": 0.0,
                "status": "filled",
                "error": None,
            }

        max_spread_mult = kwargs.get("max_spread_multiplier")
        if max_spread_mult is None:
            max_spread_mult = (
                self.settings.get("execution", {}).get("max_spread_multiplier", {}).get(order.symbol, 10.0)
            )

        cid = (order.client_order_id or getattr(order, "id", None) or "UNKNOWN")[:8]
        comment = kwargs.get("comment", f"ORD#{cid}")
        place_kwargs: dict[str, Any] = {
            "symbol": order.symbol,
            "direction": order.direction.lower(),
            "volume": order.requested_volume,
            "price": order.requested_price,
            "sl": kwargs.get("sl") if kwargs.get("sl") is not None else getattr(order, "stop_loss", None),
            "tp": kwargs.get("tp") if kwargs.get("tp") is not None else getattr(order, "take_profit", None),
            "comment": comment,
            "order_type": order.order_type.lower(),
            "max_spread_multiplier": max_spread_mult,
        }
        exp_utc = kwargs.get("expiration_utc") or getattr(raw_order, "expiration_utc", None)
        if exp_utc is not None:
            place_kwargs["expiration_utc"] = exp_utc
        res = await self.mt5.place_order(**place_kwargs)

        success = bool(res.get("success", False))
        ticket = res.get("ticket")
        executed_price = res.get("price") or order.requested_price
        slippage_pips = 0.0
        if success and executed_price and order.requested_price:
            slippage_pips = round(abs(executed_price - order.requested_price) / pip_size, 2)

        if success and is_pending_type:
            status = "accepted"
            exec_vol = 0.0
        elif success:
            raw_vol = res.get("volume")
            exec_vol = float(raw_vol) if raw_vol is not None and float(raw_vol) > 0 else float(order.requested_volume)
            status = (
                "partially_filled"
                if (res.get("retcode") == 10010 and exec_vol < float(order.requested_volume))
                else "filled"
            )
        else:
            status = "rejected"
            exec_vol = 0.0

        return {
            "success": success,
            "ticket": ticket,
            "price": executed_price if success else None,
            "executed_volume": exec_vol,
            "slippage_pips": slippage_pips,
            "status": status,
            "error": res.get("error"),
        }

    async def modify_pending_order(
        self,
        ticket_or_id: Any,
        *,
        price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        expiration_utc: Optional[Any] = None,
    ) -> dict[str, Any]:
        if self.dry_run:
            return {"success": True, "ticket": ticket_or_id, "price": price, "sl": sl, "tp": tp}
        if hasattr(self.mt5, "modify_pending_order"):
            return await self.mt5.modify_pending_order(
                ticket_or_id,
                price=price,
                sl=sl,
                tp=tp,
                expiration_utc=expiration_utc,
            )
        return {"success": False, "error": "modify_pending_order unsupported by active mt5 client"}

    async def cancel_order(self, client_order_id: Any) -> bool:
        logger.info(f"[MT5LiveAdapter] Cancel order requested for {client_order_id}")
        if self.dry_run:
            return True
        if hasattr(self.mt5, "cancel_order"):
            try:
                ticket = None
                target_str = str(client_order_id).strip()
                active_orders = await self.get_orders()
                for o in active_orders:
                    c_str = str(o.get("comment", "")).strip()
                    cid_str = str(o.get("client_order_id", "")).strip()
                    t_str = str(o.get("ticket", "")).strip()
                    if target_str == cid_str or target_str == t_str or target_str == c_str:
                        ticket = o.get("ticket")
                        break

                if ticket is None:
                    try:
                        ticket = int(target_str)
                    except ValueError, TypeError:
                        ticket = None

                if ticket is None:
                    logger.warning(f"[MT5LiveAdapter] Cannot resolve ticket for client_order_id {client_order_id}")
                    return False

                res = await self.mt5.cancel_order(ticket)
                if isinstance(res, dict):
                    return bool(res.get("success", False))
                return bool(res)
            except Exception as e:
                logger.error(f"[MT5LiveAdapter] cancel_order failed for {client_order_id}: {e}")
                return False
        logger.error(f"[MT5LiveAdapter] cancel_order unsupported by active mt5 client for {client_order_id}")
        return False

    async def get_orders(self, symbol: Optional[str] = None) -> List[dict]:
        if self.dry_run:
            return []
        try:
            if hasattr(self.mt5, "get_orders"):
                return await self.mt5.get_orders(symbol=symbol)
            return []
        except Exception as e:
            from monika.core.exceptions import BrokerQueryError

            logger.error(f"[MT5LiveAdapter] get_orders failed: {e}")
            raise BrokerQueryError(f"[MT5LiveAdapter] get_orders failed: {e}") from e

    async def get_deal_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> List[dict]:
        if self.dry_run:
            return []
        try:
            if hasattr(self.mt5, "get_deal_history"):
                return await self.mt5.get_deal_history(
                    ticket=ticket,
                    symbol=symbol,
                    date_from=date_from,
                    date_to=date_to,
                    as_dicts=as_dicts,
                )
            return []
        except Exception as e:
            from monika.core.exceptions import BrokerQueryError

            logger.error(f"[MT5LiveAdapter] get_deal_history failed: {e}")
            raise BrokerQueryError(f"[MT5LiveAdapter] get_deal_history failed: {e}") from e

    async def get_order_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> List[dict]:
        if self.dry_run:
            return []
        try:
            if hasattr(self.mt5, "get_order_history"):
                return await self.mt5.get_order_history(
                    ticket=ticket,
                    symbol=symbol,
                    date_from=date_from,
                    date_to=date_to,
                    as_dicts=as_dicts,
                )
            return []
        except Exception as e:
            from monika.core.exceptions import BrokerQueryError

            logger.error(f"[MT5LiveAdapter] get_order_history failed: {e}")
            raise BrokerQueryError(f"[MT5LiveAdapter] get_order_history failed: {e}") from e

    async def get_open_positions(self, symbol: Optional[str] = None) -> List[dict]:
        from monika.core.exceptions import BrokerQueryError

        try:
            positions = await self.mt5.get_open_positions(symbol)
            if positions is None:
                raise BrokerQueryError("[MT5LiveAdapter] get_open_positions returned None")
            return positions
        except BrokerQueryError:
            raise
        except Exception as e:
            logger.error(f"[MT5LiveAdapter] get_open_positions failed: {e}")
            raise BrokerQueryError(f"[MT5LiveAdapter] get_open_positions failed: {e}") from e

    async def get_positions(self) -> List[dict]:
        from monika.core.exceptions import BrokerQueryError

        try:
            positions = await self.mt5.get_open_positions()
            if positions is None:
                raise BrokerQueryError("[MT5LiveAdapter] get_positions returned None")
            return positions
        except BrokerQueryError:
            raise
        except Exception as e:
            logger.error(f"[MT5LiveAdapter] get_positions failed: {e}")
            raise BrokerQueryError(f"[MT5LiveAdapter] get_positions failed: {e}") from e

    async def ensure_connected(self) -> bool:
        if self.dry_run:
            return True
        try:
            if hasattr(self.mt5, "ensure_connected"):
                return await self.mt5.ensure_connected()
            return True
        except Exception as e:
            logger.error(f"[MT5LiveAdapter] ensure_connected failed: {e}")
            return False

    async def get_account_info(self) -> dict:
        from monika.core.exceptions import BrokerQueryError

        try:
            acc = await self.mt5.get_account_info()
            if not isinstance(acc, dict) or not acc:
                raise BrokerQueryError("[MT5LiveAdapter] get_account_info returned empty payload")
            return acc
        except BrokerQueryError:
            raise
        except Exception as e:
            logger.error(f"[MT5LiveAdapter] get_account_info failed: {e}")
            raise BrokerQueryError(f"[MT5LiveAdapter] get_account_info failed: {e}") from e

    async def close_position(self, ticket: int, lots: Optional[float] = None) -> dict:
        if self.dry_run:
            logger.info(f"[MT5LiveAdapter] DRY RUN: close position #{ticket}")
            return {"success": True, "ticket": ticket, "price": 0.0, "pnl": 0.0, "error": None}
        try:
            res = await self.mt5.close_position(ticket=ticket, volume=lots, lots=lots)
            pnl = res.get("pnl") if "pnl" in res else res.get("profit", 0.0)
            return {
                "success": res.get("success", False),
                "ticket": ticket,
                "price": res.get("price", 0.0),
                "pnl": pnl,
                "error": res.get("error"),
                "retcode": res.get("retcode"),
            }
        except Exception as e:
            logger.error(f"[MT5LiveAdapter] close_position failed for #{ticket}: {e}")
            return {"success": False, "ticket": ticket, "price": 0.0, "pnl": 0.0, "error": str(e)}

    async def close_all_positions(self, comment: str = "KillSwitch") -> dict:
        if self.dry_run:
            logger.info(f"[MT5LiveAdapter] DRY RUN: close all positions with comment={comment}")
            return {"closed": 0, "failed": 0, "total": 0, "errors": []}
        if hasattr(self.mt5, "close_all_positions"):
            return await self.mt5.close_all_positions(comment=comment)
        return await super().close_all_positions(comment=comment)
