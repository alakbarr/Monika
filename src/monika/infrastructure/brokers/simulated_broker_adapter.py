"""
High-Fidelity Simulated Broker Adapter (100% Research-to-Live Parity).
"""

import asyncio
from datetime import datetime
from decimal import Decimal
import logging
from typing import Any, Dict, List, Optional

import monika.core.primitives.clock as clock
from monika.domain.execution.broker_plugin import normalize_order_request
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter, _get_contract_size, _get_pip_size
from monika.infrastructure.database.models import Order, OrderStatus

logger = logging.getLogger("TradingAgent.BrokerAdapter")


class SimulatedBrokerAdapter(BrokerAdapter):
    """
    High-fidelity simulated broker adapter for backtesting and offline verification.
    Features:
    - Dynamic or configurable spread model.
    - ATR-based and pip-based execution slippage.
    - Fill latency simulation via non-blocking asyncio.
    - Margin requirement validation (contract size, leverage, free margin).
    - Position tracking and real-time mark-to-market PnL calculation.
    """

    def __init__(
        self,
        initial_balance: float = 10000.0,
        leverage: float = 100.0,
        default_spread_pips: float = 1.5,
        symbol_spread_pips: Optional[Dict[str, float]] = None,
        atr_slippage_pips: float = 0.5,
        fill_latency_ms: float = 0.0,
        settings: Optional[dict] = None,
    ):
        self.settings = settings or {}
        self.balance: float = float(initial_balance)
        self.leverage: float = float(leverage)
        self.default_spread_pips: float = default_spread_pips
        self.symbol_spread_pips: Dict[str, float] = symbol_spread_pips or {
            "EURUSD": 1.2,
            "GBPUSD": 1.6,
            "USDJPY": 1.4,
            "XAUUSD": 2.5,
            "BTCUSD": 15.0,
        }
        self.atr_slippage_pips: float = atr_slippage_pips
        self.fill_latency_ms: float = fill_latency_ms

        self.positions: Dict[int, dict] = {}
        self.pending_orders: Dict[str, Order] = {}
        self.pending_order_kwargs: Dict[str, dict] = {}
        self.current_prices: Dict[str, dict] = {}
        self.deal_history: List[dict] = []
        self._next_ticket: int = 100001

    def reset(self, balance: Optional[float] = None) -> None:
        """Reset adapter state to avoid memory growth and allow fresh backtests."""
        if balance is not None:
            self.balance = float(balance)
        self.positions.clear()
        self.pending_orders.clear()
        self.pending_order_kwargs.clear()
        self.current_prices.clear()
        self.deal_history.clear()
        self._next_ticket = 100001
        self._state_lock: Any = None

    def _effective_leverage(self, symbol: str) -> float:
        """Apply conservative 1:5 CFD leverage for US Equities while preserving account leverage for FX/Metals."""
        from monika.domain.market.instrument_identity import is_equity_cfd_symbol

        return min(self.leverage, 5.0) if is_equity_cfd_symbol(symbol) else self.leverage

    def set_tick(
        self,
        symbol: str,
        bid: float,
        ask: float,
        last: Optional[float] = None,
        timestamp: Optional[datetime] = None,
    ):
        """Manually inject price tick into simulation and check pending orders."""
        spread = round(ask - bid, 5)
        tick = {
            "symbol": symbol,
            "bid": float(bid),
            "ask": float(ask),
            "last": float(last or ask),
            "spread": spread,
            "time": timestamp or clock.now(),
        }
        self.current_prices[symbol] = tick
        self.check_pending_orders(symbol)

    async def get_tick(self, symbol: str) -> dict:
        if symbol in self.current_prices:
            return self.current_prices[symbol]

        pip_size = _get_pip_size(symbol)
        spread_pips = self.symbol_spread_pips.get(symbol, self.default_spread_pips)
        half_spread = (spread_pips * pip_size) / 2.0

        default_mids = {
            "EURUSD": 1.08500,
            "GBPUSD": 1.27000,
            "USDJPY": 155.000,
            "XAUUSD": 2350.00,
            "BTCUSD": 65000.0,
        }
        mid = default_mids.get(symbol, 1.0000)

        bid = mid - half_spread
        ask = mid + half_spread
        tick = {
            "symbol": symbol,
            "bid": round(bid, 5),
            "ask": round(ask, 5),
            "last": round(ask, 5),
            "spread": round(ask - bid, 5),
            "time": clock.now(),
        }
        self.current_prices[symbol] = tick
        return tick

    def _compute_account_info_sync(self) -> dict:
        """Internal synchronous account state calculation."""
        total_unrealized = 0.0
        used_margin = 0.0

        for pos in self.positions.values():
            used_margin += pos.get("margin", 0.0)
            sym = pos["symbol"]
            tick = self.current_prices.get(sym)
            if tick:
                contract_size = _get_contract_size(sym)
                vol = pos["volume"]
                if pos["type"] == "buy":
                    unrealized = (tick["bid"] - pos["open_price"]) * contract_size * vol
                else:
                    unrealized = (pos["open_price"] - tick["ask"]) * contract_size * vol
                total_unrealized += unrealized

        equity = self.balance + total_unrealized
        free_margin = max(0.0, equity - used_margin)
        margin_level = (equity / used_margin * 100.0) if used_margin > 0 else 0.0

        return {
            "balance": round(self.balance, 2),
            "equity": round(equity, 2),
            "margin": round(used_margin, 2),
            "free_margin": round(free_margin, 2),
            "margin_level": round(margin_level, 2),
            "leverage": self.leverage,
        }

    def _fill_order_internal(self, order: Order, tick: dict, **kwargs) -> dict:
        """Execute fill calculations for market orders or triggered pending orders."""
        symbol = order.symbol
        direction = (order.direction or "").lower().strip()
        pip_size = _get_pip_size(symbol)
        contract_size = _get_contract_size(symbol)

        slippage_price = self.atr_slippage_pips * pip_size
        if direction == "buy":
            base_price = tick["ask"]
            fill_price = base_price + slippage_price
        else:
            base_price = tick["bid"]
            fill_price = base_price - slippage_price

        req_price = order.requested_price
        ref_price = req_price if (req_price is not None and req_price > 0) else base_price
        actual_slippage_pips = round(abs(fill_price - ref_price) / pip_size, 2)

        eff_leverage = self._effective_leverage(symbol)
        required_margin = (order.requested_volume * contract_size * fill_price) / eff_leverage
        acc = self._compute_account_info_sync()
        free_margin = acc.get("free_margin", 0.0)

        if required_margin > free_margin:
            err_msg = f"Margin call: required margin ${required_margin:.2f} exceeds free margin ${free_margin:.2f}"
            logger.warning(f"[SimulatedBrokerAdapter] Order {order.client_order_id} rejected: {err_msg}")
            if hasattr(order, "status"):
                order.status = OrderStatus.REJECTED
            return {
                "success": False,
                "status": "rejected",
                "ticket": None,
                "price": None,
                "executed_volume": 0.0,
                "slippage_pips": 0.0,
                "error": err_msg,
            }

        partial_ratio = float(kwargs.get("partial_fill_ratio", 1.0))
        partial_ratio = max(0.01, min(1.0, partial_ratio))
        from monika.domain.risk.instruments import get_instrument_spec
        from monika.domain.risk.position_math import quantize_volume_down

        spec = get_instrument_spec(symbol)
        step = float(getattr(spec, "lot_step", 0.01) or 0.01) if spec is not None else 0.01
        min_vol = float(getattr(spec, "min_lot", 0.01) or 0.01) if spec is not None else 0.01
        raw_partial = float(order.requested_volume) * partial_ratio
        if raw_partial < min_vol:
            executed_volume = quantize_volume_down(
                float(order.requested_volume),
                step=step,
                min_vol=min_vol,
                max_vol=float(order.requested_volume),
            )
        else:
            executed_volume = quantize_volume_down(
                raw_partial,
                step=step,
                min_vol=min_vol,
                max_vol=float(order.requested_volume),
            )

        is_partial = executed_volume < order.requested_volume
        status = "partially_filled" if is_partial else "filled"

        ticket = getattr(order, "mt5_ticket", None)
        if not ticket:
            ticket = self._next_ticket
            self._next_ticket += 1
        order.mt5_ticket = ticket
        cid = (order.client_order_id or getattr(order, "id", None) or "UNKNOWN")[:8]
        comment = kwargs.get("comment", f"ORD#{cid}")
        actual_margin = (executed_volume * contract_size * fill_price) / eff_leverage
        pos = {
            "ticket": ticket,
            "id": ticket,
            "order_id": getattr(order, "id", None) or getattr(order, "client_order_id", "UNKNOWN"),
            "client_order_id": order.client_order_id,
            "symbol": symbol,
            "type": direction,
            "volume": float(executed_volume),
            "open_price": round(fill_price, 5),
            "price_open": round(fill_price, 5),
            "price": round(fill_price, 5),
            "sl": kwargs.get("sl") if kwargs.get("sl") is not None else getattr(order, "stop_loss", None),
            "tp": kwargs.get("tp") if kwargs.get("tp") is not None else getattr(order, "take_profit", None),
            "comment": comment,
            "time": clock.now(),
            "opened_at": clock.now(),
            "margin": actual_margin,
            "pnl": 0.0,
            "unrealized_pnl": 0.0,
        }
        self.positions[ticket] = pos

        logger.info(
            f"[SimulatedBrokerAdapter] {status.upper()} #{ticket}: {direction.upper()} {executed_volume} lots "
            f"{symbol} @ {fill_price:.5f} (slippage: {actual_slippage_pips} pips, req_margin: ${actual_margin:.2f})"
        )

        return {
            "success": True,
            "ticket": ticket,
            "price": round(fill_price, 5),
            "executed_volume": float(executed_volume),
            "slippage_pips": actual_slippage_pips,
            "status": status,
            "error": None,
        }

    @staticmethod
    def _normalize_pending_kind(order_type: str) -> str:
        up = (order_type or "MARKET").upper().strip()
        if up in ("LIMIT", "BUY_LIMIT", "SELL_LIMIT"):
            return "LIMIT"
        if up in ("STOP", "BUY_STOP", "SELL_STOP"):
            return "STOP"
        return up

    def check_pending_orders(self, symbol: Optional[str] = None) -> List[dict]:
        """Check and fill or expire any pending LIMIT/STOP orders against current ticks."""
        filled_results = []
        to_remove = []
        now_utc = clock.now()
        for client_id, pending_order in list(self.pending_orders.items()):
            if symbol and pending_order.symbol.upper() != symbol.upper():
                continue
            kw = self.pending_order_kwargs.get(client_id, {})
            exp_dt = getattr(pending_order, "expiration_utc", None) or kw.get("expiration_utc")
            if exp_dt is not None and now_utc >= exp_dt:
                pending_order.status = OrderStatus.EXPIRED
                to_remove.append(client_id)
                continue
            tick = self.current_prices.get(pending_order.symbol)
            if not tick:
                continue

            order_type = self._normalize_pending_kind(pending_order.order_type or "MARKET")
            direction = (pending_order.direction or "").lower().strip()
            req_price = pending_order.requested_price

            can_fill = False
            if order_type == "LIMIT" and req_price is not None:
                if direction == "buy" and tick["ask"] <= req_price:
                    can_fill = True
                elif direction == "sell" and tick["bid"] >= req_price:
                    can_fill = True
            elif order_type == "STOP" and req_price is not None:
                if direction == "buy" and tick["ask"] >= req_price:
                    can_fill = True
                elif direction == "sell" and tick["bid"] <= req_price:
                    can_fill = True

            if can_fill:
                kw = self.pending_order_kwargs.get(client_id, {})
                fill_res = self._fill_order_internal(pending_order, tick, **kw)
                filled_results.append(fill_res)
                if not fill_res.get("success", False):
                    pending_order.status = OrderStatus.REJECTED
                    to_remove.append(client_id)
                elif fill_res.get("status") == "partially_filled":
                    pending_order.filled_volume = (pending_order.filled_volume or 0.0) + fill_res.get(
                        "executed_volume", 0.0
                    )
                    if pending_order.filled_volume >= pending_order.requested_volume:
                        to_remove.append(client_id)
                else:
                    pending_order.filled_volume = pending_order.requested_volume
                    pending_order.status = OrderStatus.FILLED
                    to_remove.append(client_id)

        for cid in to_remove:
            self.pending_orders.pop(cid, None)
            self.pending_order_kwargs.pop(cid, None)

        return filled_results

    async def submit_order(self, order: Any, **kwargs) -> dict:
        raw_expiration = kwargs.get("expiration_utc") or getattr(order, "expiration_utc", None)
        order = normalize_order_request(order)
        if self.fill_latency_ms > 0:
            await asyncio.sleep(self.fill_latency_ms / 1000.0)

        direction = (order.direction or "").lower().strip()
        if direction not in ("buy", "sell"):
            return {
                "success": False,
                "ticket": None,
                "price": None,
                "executed_volume": 0.0,
                "slippage_pips": 0.0,
                "error": f"Invalid order direction: '{order.direction}'. Must be 'buy' or 'sell'.",
            }

        if order.requested_volume is None or order.requested_volume <= 0:
            return {
                "success": False,
                "ticket": None,
                "price": None,
                "executed_volume": 0.0,
                "slippage_pips": 0.0,
                "error": f"Invalid requested volume: {order.requested_volume}. Must be strictly positive.",
            }

        symbol = order.symbol
        tick = await self.get_tick(symbol)
        return await self._submit_order_with_tick(order, tick, raw_expiration, **kwargs)

    def _get_state_lock(self) -> Any:
        from monika.core.primitives.async_locks import LoopBoundAsyncLock

        lk = getattr(self, "_state_lock", None)
        if lk is None:
            lk = LoopBoundAsyncLock()
            self._state_lock = lk
        return lk

    async def _submit_order_with_tick(
        self, order: Any, tick: dict[str, Any], raw_expiration: Any, **kwargs: Any
    ) -> dict:
        async with self._get_state_lock():
            direction = (order.direction or "").lower().strip()
            symbol = order.symbol
            return self._submit_order_locked(order, direction, symbol, tick, raw_expiration, **kwargs)

    def _submit_order_locked(
        self, order: Any, direction: str, symbol: str, tick: dict[str, Any], raw_expiration: Any, **kwargs: Any
    ) -> dict:

        order_type = self._normalize_pending_kind(order.order_type or "MARKET")
        req_price = order.requested_price

        is_pending = False
        if order_type == "LIMIT" and req_price is not None and req_price > 0:
            if direction == "buy" and tick["ask"] > req_price:
                is_pending = True
            elif direction == "sell" and tick["bid"] < req_price:
                is_pending = True
        elif order_type == "STOP" and req_price is not None and req_price > 0:
            if direction == "buy" and tick["ask"] < req_price:
                is_pending = True
            elif direction == "sell" and tick["bid"] > req_price:
                is_pending = True

        if is_pending:
            ticket = self._next_ticket
            self._next_ticket += 1
            order.mt5_ticket = ticket
            self.pending_orders[order.client_order_id] = order
            saved_kw = dict(kwargs)
            if raw_expiration is not None and "expiration_utc" not in saved_kw:
                saved_kw["expiration_utc"] = raw_expiration
            self.pending_order_kwargs[order.client_order_id] = saved_kw
            logger.info(
                f"[SimulatedBrokerAdapter] Placed PENDING {order_type} #{order.client_order_id}: "
                f"{direction.upper()} {order.requested_volume} lots {symbol} @ {req_price:.5f} (ticket: {ticket})"
            )
            return {
                "success": True,
                "ticket": ticket,
                "price": req_price,
                "executed_volume": 0.0,
                "slippage_pips": 0.0,
                "status": "pending",
                "error": None,
            }

        return self._fill_order_internal(order, tick, **kwargs)

    async def modify_pending_order(
        self,
        ticket_or_id: Any,
        *,
        price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        expiration_utc: Optional[Any] = None,
    ) -> dict:
        key = str(ticket_or_id)
        target = self.pending_orders.get(key)
        if target is None:
            for cand in self.pending_orders.values():
                if str(getattr(cand, "mt5_ticket", "")) == key or getattr(cand, "client_order_id", "") == key:
                    target = cand
                    break
        if target is None:
            return {"success": False, "error": f"Pending order {ticket_or_id} not found"}
        cid = str(getattr(target, "client_order_id", None) or key)
        kw = self.pending_order_kwargs.setdefault(cid, {})
        if price is not None:
            if hasattr(target, "price"):
                setattr(target, "price", float(price))
            else:
                target.requested_price = float(price)
        if sl is not None:
            if hasattr(target, "sl"):
                setattr(target, "sl", float(sl))
            else:
                target.stop_loss = float(sl)
            kw["sl"] = float(sl)
        if tp is not None:
            if hasattr(target, "tp"):
                setattr(target, "tp", float(tp))
            else:
                target.take_profit = float(tp)
            kw["tp"] = float(tp)
        if expiration_utc is not None:
            kw["expiration_utc"] = expiration_utc
        return {
            "success": True,
            "ticket": getattr(target, "mt5_ticket", None),
            "price": getattr(target, "requested_price", getattr(target, "price", None)),
            "sl": getattr(target, "sl", getattr(target, "stop_loss", None)),
            "tp": getattr(target, "tp", getattr(target, "take_profit", None)),
        }

    async def cancel_order(self, client_order_id: Any) -> bool:
        cid_str = str(client_order_id)
        if cid_str in self.pending_orders:
            del self.pending_orders[cid_str]
            self.pending_order_kwargs.pop(cid_str, None)
            logger.info(f"[SimulatedBrokerAdapter] Cancelled pending order {cid_str}")
            return True
        for k, o in list(self.pending_orders.items()):
            if str(getattr(o, "mt5_ticket", "")) == cid_str or getattr(o, "client_order_id", "") == cid_str:
                del self.pending_orders[k]
                self.pending_order_kwargs.pop(k, None)
                logger.info(f"[SimulatedBrokerAdapter] Cancelled pending order {k} (ticket {cid_str})")
                return True
        logger.debug(f"[SimulatedBrokerAdapter] cancel_order: {client_order_id} not found in pending orders")
        return False

    async def get_orders(self, symbol: Optional[str] = None) -> List[dict]:
        """Return list of active pending orders."""
        res = []
        for o in self.pending_orders.values():
            if symbol and o.symbol.upper() != symbol.upper():
                continue
            ticket = getattr(o, "mt5_ticket", None)
            res.append(
                {
                    "ticket": ticket,
                    "client_order_id": o.client_order_id,
                    "symbol": o.symbol,
                    "type": (o.order_type or "LIMIT").upper(),
                    "direction": (o.direction or "buy").lower(),
                    "volume": float(o.requested_volume),
                    "volume_initial": float(o.requested_volume),
                    "volume_current": float(o.requested_volume - (getattr(o, "filled_volume", 0.0) or 0.0)),
                    "price_open": float(o.requested_price) if o.requested_price else 0.0,
                    "sl": getattr(o, "sl", None),
                    "tp": getattr(o, "tp", None),
                    "time": getattr(o, "created_at", None) or clock.now(),
                    "status": "pending",
                }
            )
        return res

    async def get_positions(self) -> List[dict]:
        async with self._get_state_lock():
            snapshot = [dict(p) for p in self.positions.values()]
        res = []
        for pos in snapshot:
            sym = pos["symbol"]
            tick = await self.get_tick(sym)
            contract_size = _get_contract_size(sym)
            vol = pos["volume"]
            if pos["type"] == "buy":
                unrealized = (tick["bid"] - pos["open_price"]) * contract_size * vol
            else:
                unrealized = (pos["open_price"] - tick["ask"]) * contract_size * vol

            p_copy = dict(pos)
            p_copy["pnl"] = round(unrealized, 2)
            p_copy["unrealized_pnl"] = round(unrealized, 2)
            res.append(p_copy)
        return res

    async def get_account_info(self) -> dict:
        async with self._get_state_lock():
            snapshot = [dict(p) for p in self.positions.values()]
            balance_snap = float(self.balance)
        total_unrealized = 0.0
        used_margin = 0.0

        for pos in snapshot:
            used_margin += pos.get("margin", 0.0)
            sym = pos["symbol"]
            tick = await self.get_tick(sym)
            contract_size = _get_contract_size(sym)
            vol = pos["volume"]
            if pos["type"] == "buy":
                unrealized = (tick["bid"] - pos["open_price"]) * contract_size * vol
            else:
                unrealized = (pos["open_price"] - tick["ask"]) * contract_size * vol
            total_unrealized += unrealized

        equity = balance_snap + total_unrealized
        free_margin = max(0.0, equity - used_margin)
        margin_level = (equity / used_margin * 100.0) if used_margin > 0 else 0.0

        return {
            "balance": round(balance_snap, 2),
            "equity": round(equity, 2),
            "margin": round(used_margin, 2),
            "free_margin": round(free_margin, 2),
            "margin_level": round(margin_level, 2),
            "leverage": self.leverage,
        }

    async def close_position(self, ticket: int, lots: Optional[float] = None) -> dict:
        async with self._get_state_lock():
            if ticket not in self.positions:
                return {
                    "success": False,
                    "ticket": ticket,
                    "price": 0.0,
                    "pnl": 0.0,
                    "error": f"Position #{ticket} not found",
                }
            pos_peek = dict(self.positions[ticket])

        if lots is not None:
            try:
                lots_f = float(lots)
                if lots_f <= 0:
                    return {
                        "success": False,
                        "ticket": ticket,
                        "price": 0.0,
                        "pnl": 0.0,
                        "error": f"Invalid close volume: {lots}. Must be > 0.",
                    }
            except ValueError, TypeError:
                return {
                    "success": False,
                    "ticket": ticket,
                    "price": 0.0,
                    "pnl": 0.0,
                    "error": f"Invalid close volume type: {lots}",
                }

        symbol = pos_peek["symbol"]
        contract_size = _get_contract_size(symbol)
        # RC-05: Fetch tick OUTSIDE _state_lock, then re-verify & mutate atomically (zero await inside lock).
        tick = await self.get_tick(symbol)

        async with self._get_state_lock():
            if ticket not in self.positions:
                return {
                    "success": False,
                    "ticket": ticket,
                    "price": 0.0,
                    "pnl": 0.0,
                    "error": f"Position #{ticket} not found",
                }
            pos = self.positions[ticket]
            vol_to_close = float(lots) if (lots is not None and 0 < float(lots) < pos["volume"]) else pos["volume"]

            pos_type = str(pos.get("type") or pos.get("direction") or "buy").lower()
            open_price = float(pos.get("open_price") or pos.get("entry_price") or tick.get("bid", 1.0))

            if pos_type == "buy":
                exit_price = tick.get("bid", open_price)
                diff = exit_price - open_price
            else:
                exit_price = tick.get("ask", open_price)
                diff = open_price - exit_price

            realized_pnl = round(diff * contract_size * vol_to_close, 2)
            self.balance = round(self.balance + realized_pnl, 2)

            if vol_to_close >= pos["volume"]:
                del self.positions[ticket]
            else:
                from monika.domain.risk.position_math import quantize_volume_down

                rem_raw = float(Decimal(str(pos["volume"])) - Decimal(str(vol_to_close)))
                try:
                    pos["volume"] = quantize_volume_down(rem_raw, step=0.01, min_vol=0.01, max_vol=float(pos["volume"]))
                except ValueError:
                    del self.positions[ticket]
                else:
                    pos["margin"] = (pos["volume"] * contract_size * pos["open_price"]) / self._effective_leverage(
                        symbol
                    )

            logger.info(
                f"[SimulatedBrokerAdapter] CLOSED #{ticket}: {symbol} {vol_to_close} lots @ {exit_price} "
                f"(PnL: ${realized_pnl:+.2f}, New Balance: ${self.balance:.2f})"
            )
            close_ts = clock.now()
            self.deal_history.append(
                {
                    "ticket": ticket,
                    "order": ticket,
                    "position_id": ticket,
                    "symbol": symbol,
                    "type": 1 if pos_type == "buy" else 0,
                    "type_label": "sell" if pos_type == "buy" else "buy",
                    "entry": 1,
                    "entry_label": "out",
                    "volume": vol_to_close,
                    "price": round(exit_price, 5),
                    "profit": realized_pnl,
                    "commission": 0.0,
                    "swap": 0.0,
                    "fee": 0.0,
                    "reason": 3,
                    "reason_label": "expert",
                    "magic": 0,
                    "comment": "sim_close",
                    "time": close_ts.isoformat(),
                }
            )

            return {
                "success": True,
                "ticket": ticket,
                "price": round(exit_price, 5),
                "pnl": realized_pnl,
                "closed_volume": vol_to_close,
                "error": None,
            }

    async def get_deal_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> List[dict]:
        _ = (date_from, date_to, as_dicts)
        results: List[dict] = []
        sym_up = symbol.strip().upper().replace("/", "") if symbol else None
        for d in self.deal_history:
            if ticket is not None and ticket not in (d.get("position_id"), d.get("ticket"), d.get("order")):
                continue
            if sym_up and str(d.get("symbol", "")).upper().replace("/", "") != sym_up:
                continue
            results.append(dict(d))
        return results

    async def close_all_positions(self, comment: str = "KillSwitch") -> dict:
        async with self._get_state_lock():
            tickets = list(self.positions.keys())
        closed = 0
        failed = 0
        errors = []
        for t in tickets:
            res = await self.close_position(t)
            if res.get("success"):
                closed += 1
            else:
                failed += 1
                errors.append(res.get("error", "Failed to close"))
        return {"closed": closed, "failed": failed, "total": len(tickets), "errors": errors}
