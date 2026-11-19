# ==============================================================================
# File: infrastructure/brokers/ibkr_adapter.py
# Interactive Brokers (IBKR) Execution Adapter (ib_async / ib_insync)
# ==============================================================================

"""Interactive Brokers Execution Adapter (Async, Fail-Closed).

Integrates Monika with Interactive Brokers TWS / IB Gateway using ``ib_async``
(with automatic fallback to ``ib_insync``) or any injected
``IBKRClientProtocol`` implementation.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import logging
import math
from collections import OrderedDict
from typing import Any, Callable, Optional, Protocol, runtime_checkable

import monika.core.primitives.clock as clock
from monika.domain.execution.broker_plugin import OrderRequest, normalize_order_request
from monika.domain.market.instrument_identity import strip_broker_affixes
from monika.domain.risk.position_math import (
    quantize_price,
    quantize_volume_down,
    validated_stop_distance,
)
from monika.infrastructure.brokers.broker_adapter import (
    BrokerAdapter,
    _get_contract_size,
    _get_pip_size,
)
from monika.core.primitives.bounded_lru_cache import BoundedLRUCache

logger = logging.getLogger("TradingAgent.IBKRAdapter")

IBKR_PAPER_PORTS: frozenset[int] = frozenset({7497, 4002})
IBKR_LIVE_PORTS: frozenset[int] = frozenset({7496, 4001})
_TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset({"Filled", "Cancelled", "ApiCancelled", "Inactive"})
_ACCEPTED_PENDING_STATUSES: frozenset[str] = frozenset({"Submitted", "PreSubmitted"})


@runtime_checkable
class IBKRClientProtocol(Protocol):
    """Minimal structural protocol satisfied by ``ib_async.IB``, ``ib_insync.IB``, and test doubles."""

    def isConnected(self) -> bool: ...

    async def connectAsync(
        self,
        host: str = ...,
        port: int = ...,
        clientId: int = ...,
        timeout: float = ...,
    ) -> Any: ...

    def disconnect(self) -> Any: ...

    def managedAccounts(self) -> list[str]: ...

    async def qualifyContractsAsync(self, *contracts: Any) -> list[Any]: ...

    def reqMktData(
        self,
        contract: Any,
        genericTickList: str = ...,
        snapshot: bool = ...,
        regulatorySnapshot: bool = ...,
    ) -> Any: ...

    def cancelMktData(self, contract: Any) -> Any: ...

    def placeOrder(self, contract: Any, order: Any) -> Any: ...

    def cancelOrder(self, order: Any) -> Any: ...

    def openTrades(self) -> list[Any]: ...

    def positions(self, account: str = ...) -> list[Any]: ...

    def accountSummary(self, account: str = ...) -> list[Any]: ...


def _load_ib_backend() -> Any | None:
    """Dynamically load ``ib_async`` first, falling back to ``ib_insync`` if installed."""
    for mod_name in ("ib_async", "ib_insync"):
        try:
            return importlib.import_module(mod_name)
        except ImportError:
            continue
    return None


def _to_positive_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) and val > 0.0 else None


def _deterministic_position_ticket(account: str, con_id: Any, symbol: str, sec_type: str) -> int:
    """Derive a cross-process deterministic positive integer ticket (never Python salted hash())."""
    if isinstance(con_id, int) and not isinstance(con_id, bool) and con_id > 0:
        return con_id
    raw = f"{account}:{symbol}:{sec_type}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(raw).digest()[:7], "big") or 1


class _FallbackOrderObj:
    """Lightweight order object used when neither ib_async nor ib_insync is installed with an injected mock."""

    def __init__(
        self,
        *,
        orderType: str,
        action: str,
        totalQuantity: float,
        lmtPrice: float = 0.0,
        auxPrice: float = 0.0,
        transmit: bool = True,
        parentId: int = 0,
        ocaGroup: str = "",
        orderRef: str = "",
        account: str = "",
    ) -> None:
        self.orderId: int = 0
        self.permId: int = 0
        self.orderType = orderType
        self.action = action
        self.totalQuantity = totalQuantity
        self.lmtPrice = lmtPrice
        self.auxPrice = auxPrice
        self.transmit = transmit
        self.parentId = parentId
        self.ocaGroup = ocaGroup
        self.orderRef = orderRef
        self.account = account


class _FallbackContractObj:
    """Lightweight contract object used when neither ib_async nor ib_insync is installed with an injected mock."""

    def __init__(self, *, symbol: str, secType: str, exchange: str, currency: str) -> None:
        self.symbol = symbol
        self.secType = secType
        self.exchange = exchange
        self.currency = currency
        self.conId: int = 0


class IBKRBrokerAdapter(BrokerAdapter):
    """Production Interactive Brokers execution adapter with fail-closed port & bracket guards."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 7497,
        client_id: int = 1,
        account: str = "",
        timeout_seconds: float = 15.0,
        fill_wait_timeout_seconds: float = 10.0,
        allow_live_ports: bool = False,
        require_bracket_sl: bool = True,
        max_active_tickers: int = 32,
        ib_client: Optional[IBKRClientProtocol] = None,
        client_factory: Optional[Callable[[], IBKRClientProtocol]] = None,
        backend_module: Optional[Any] = None,
        **kwargs: Any,
    ) -> None:
        self.host = (host or "127.0.0.1").strip()
        self.port = int(port)
        self.client_id = int(client_id)
        self.account = (account or "").strip()
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self.fill_wait_timeout_seconds = max(0.5, float(fill_wait_timeout_seconds))
        self.allow_live_ports = bool(allow_live_ports)
        self.require_bracket_sl = bool(require_bracket_sl)
        self.max_active_tickers = max(1, int(max_active_tickers))
        self._ib: Optional[IBKRClientProtocol] = ib_client
        self._client_factory = client_factory
        self._backend = backend_module if backend_module is not None else _load_ib_backend()
        self._connected = False
        self._contract_cache: BoundedLRUCache[str, Any] = BoundedLRUCache(maxsize=500, default_ttl_seconds=86400.0)
        self._active_tickers: OrderedDict[str, tuple[Any, Any]] = OrderedDict()

    def validate_port_safety(self) -> None:
        """Fail closed if configured with a live port unless ``allow_live_ports=True``."""
        if not (1 <= self.port <= 65535):
            raise ValueError(f"Invalid IBKR port {self.port}; must be in 1..65535")
        if self.port in IBKR_LIVE_PORTS and not self.allow_live_ports:
            raise PermissionError(
                f"Refusing IBKR live port {self.port} while allow_live_ports=False. "
                "Use paper ports (7497 TWS / 4002 Gateway) or set allow_live_ports=True explicitly."
            )

    def _ensure_ib(self) -> IBKRClientProtocol:
        if self._ib is not None:
            return self._ib
        if self._client_factory is not None:
            self._ib = self._client_factory()
            return self._ib
        if self._backend is None:
            self._backend = _load_ib_backend()
        if self._backend is None or not hasattr(self._backend, "IB"):
            raise RuntimeError("Neither 'ib_async' nor 'ib_insync' is installed and no ib_client was injected.")
        client: IBKRClientProtocol = self._backend.IB()
        self._ib = client
        return client

    async def is_connected(self) -> bool:
        """Return True iff connected state and underlying IB client report active connection."""
        return bool(self._connected and self._ib is not None and self._ib.isConnected())

    async def ensure_connected(self) -> bool:
        """Ensure an active TWS / IB Gateway session, connecting if necessary."""
        if await self.is_connected():
            return True
        return await self.connect()

    async def connect(self) -> bool:
        """Connect to TWS or IB Gateway with fail-closed live-port protection."""
        try:
            self.validate_port_safety()
        except Exception as guard_err:
            logger.critical("[IBKR] Connection blocked by safety guard: %s", guard_err)
            self._connected = False
            return False

        try:
            ib = self._ensure_ib()
            if ib.isConnected():
                self._connected = True
                return True

            logger.info("[IBKR] Connecting to %s:%s (clientId=%s)...", self.host, self.port, self.client_id)
            async with asyncio.timeout(self.timeout_seconds):
                await ib.connectAsync(
                    host=self.host,
                    port=self.port,
                    clientId=self.client_id,
                    timeout=self.timeout_seconds,
                )
            self._connected = bool(ib.isConnected())
            if self._connected:
                logger.info("[IBKR] Connected to accounts=%s", ib.managedAccounts())
            return self._connected
        except Exception as e:
            logger.error("[IBKR] Connection failed: %s", e)
            self._connected = False
            return False

    async def disconnect(self) -> None:
        """Cancel all active market data subscriptions and cleanly disconnect from TWS/IB Gateway."""
        if self._ib is not None:
            for sym, (contract, _ticker) in list(self._active_tickers.items()):
                try:
                    self._ib.cancelMktData(contract)
                except Exception as cancel_err:
                    logger.debug("[IBKR] cancelMktData cleanup note for %s: %s", sym, cancel_err)
            self._active_tickers.clear()
            if self._ib.isConnected():
                self._ib.disconnect()
        else:
            self._active_tickers.clear()
        self._connected = False
        logger.info("[IBKR] Disconnected and released all market data subscriptions.")

    def _build_unqualified_contract(self, symbol: str) -> tuple[str, Any]:
        clean = strip_broker_affixes(symbol).upper().replace("/", "").replace(".", "")
        cached = self._contract_cache.get(clean)
        if cached is not None:
            return clean, cached

        b = self._backend
        if clean in ("XAUUSD", "XAGUSD"):
            contract = (
                b.CFD(clean, "SMART", "USD")
                if b and hasattr(b, "CFD")
                else _FallbackContractObj(symbol=clean, secType="CFD", exchange="SMART", currency="USD")
            )
        elif clean in ("BTCUSD", "ETHUSD", "SOLUSD"):
            base = clean[:3]
            contract = (
                b.Crypto(base, "PAXOS", "USD")
                if b and hasattr(b, "Crypto")
                else _FallbackContractObj(symbol=base, secType="CRYPTO", exchange="PAXOS", currency="USD")
            )
        elif len(clean) == 6 and clean.isalpha():
            contract = (
                b.Forex(clean)
                if b and hasattr(b, "Forex")
                else _FallbackContractObj(symbol=clean[:3], secType="CASH", exchange="IDEALPRO", currency=clean[3:])
            )
        elif clean in ("US500", "SPX", "SPX500", "NAS100", "NDX", "US30", "DJI"):
            idx_sym = "SPX" if clean in ("US500", "SPX500", "SPX") else ("NDX" if clean == "NAS100" else clean)
            contract = (
                b.Index(idx_sym, "CBOE", "USD")
                if b and hasattr(b, "Index")
                else _FallbackContractObj(symbol=idx_sym, secType="IND", exchange="CBOE", currency="USD")
            )
        else:
            contract = (
                b.Stock(clean, "SMART", "USD")
                if b and hasattr(b, "Stock")
                else _FallbackContractObj(symbol=clean, secType="STK", exchange="SMART", currency="USD")
            )
        return clean, contract

    async def _qualify_contract(self, symbol: str) -> Any:
        ib = self._ensure_ib()
        clean, candidate = self._build_unqualified_contract(symbol)
        if getattr(candidate, "conId", 0) and self._contract_cache.get(clean) is not None:
            return candidate

        async with asyncio.timeout(self.timeout_seconds):
            qualified = await ib.qualifyContractsAsync(candidate)
        if not qualified:
            raise ValueError(f"IBKR contract qualification returned empty for symbol={symbol!r}")
        contract = qualified[0]
        if int(getattr(contract, "conId", 0) or 0) <= 0:
            raise ValueError(f"IBKR contract missing valid conId for symbol={symbol!r}")
        self._contract_cache.put(clean, contract)
        return contract

    def _register_active_ticker(self, symbol_key: str, contract: Any, ticker: Any) -> None:
        if symbol_key in self._active_tickers:
            self._active_tickers.move_to_end(symbol_key)
        self._active_tickers[symbol_key] = (contract, ticker)
        while len(self._active_tickers) > self.max_active_tickers:
            old_sym, (old_contract, _old_ticker) = self._active_tickers.popitem(last=False)
            if self._ib is not None:
                try:
                    self._ib.cancelMktData(old_contract)
                except Exception as cancel_err:
                    logger.debug("[IBKR] Evicted ticker cancel note for %s: %s", old_sym, cancel_err)

    async def get_tick(self, symbol: str) -> dict[str, Any]:
        """Fetch latest tick quote with bounded subscription lifecycle and strict quote validation."""
        now_iso = clock.now().isoformat()
        if not await self.is_connected() or self._ib is None:
            return {
                "symbol": symbol,
                "bid": 0.0,
                "ask": 0.0,
                "last": 0.0,
                "spread": 0.0,
                "time": now_iso,
                "status": "ibkr_disconnected",
                "error": "IBKR TWS/Gateway disconnected",
            }

        try:
            contract = await self._qualify_contract(symbol)
            clean_key = strip_broker_affixes(symbol).upper()
            cached_entry = self._active_tickers.get(clean_key)
            if cached_entry is not None:
                ticker = cached_entry[1]
                self._active_tickers.move_to_end(clean_key)
            else:
                ticker = self._ib.reqMktData(contract, "", False, False)
                self._register_active_ticker(clean_key, contract, ticker)

            deadline = min(2.0, self.timeout_seconds)
            elapsed = 0.0
            while elapsed < deadline:
                bid_raw = getattr(ticker, "bid", None)
                ask_raw = getattr(ticker, "ask", None)
                last_raw = getattr(ticker, "last", None)
                if (
                    _to_positive_float(bid_raw) is not None and _to_positive_float(ask_raw) is not None
                ) or _to_positive_float(last_raw) is not None:
                    break
                await asyncio.sleep(0.05)
                elapsed += 0.05

            bid_raw = getattr(ticker, "bid", None)
            ask_raw = getattr(ticker, "ask", None)
            last_raw = getattr(ticker, "last", None)

            bid_f = _to_positive_float(bid_raw)
            ask_f = _to_positive_float(ask_raw)
            last_f = _to_positive_float(last_raw)

            bid = bid_f if bid_f is not None else (last_f if last_f is not None else 0.0)
            ask = ask_f if ask_f is not None else (last_f if last_f is not None else 0.0)
            if bid <= 0.0 or ask <= 0.0 or ask < bid:
                return {
                    "symbol": symbol,
                    "bid": 0.0,
                    "ask": 0.0,
                    "last": 0.0,
                    "spread": 0.0,
                    "time": now_iso,
                    "status": "invalid_quote",
                    "error": f"Invalid/unavailable IBKR quote for {symbol}: bid={bid_raw!r}, ask={ask_raw!r}",
                }

            last = last_f if last_f is not None else round((bid + ask) / 2.0, 6)
            spread = max(0.0, round(ask - bid, 6))
            tick_time = getattr(ticker, "time", None)
            return {
                "symbol": symbol,
                "bid": bid,
                "ask": ask,
                "last": last,
                "spread": spread,
                "time": tick_time.isoformat() if tick_time else now_iso,
                "status": "success",
            }
        except Exception as e:
            logger.error("[IBKR] Error fetching tick for %s: %s", symbol, e)
            return {
                "symbol": symbol,
                "bid": 0.0,
                "ask": 0.0,
                "last": 0.0,
                "spread": 0.0,
                "time": now_iso,
                "error": str(e),
            }

    def _make_ib_order(
        self,
        *,
        order_type: str,
        action: str,
        quantity: float,
        limit_price: float = 0.0,
        stop_price: float = 0.0,
        transmit: bool = True,
        parent_id: int = 0,
        oca_group: str = "",
        order_ref: str = "",
    ) -> Any:
        b = self._backend
        if b is not None:
            if order_type == "MKT" and hasattr(b, "MarketOrder"):
                obj = b.MarketOrder(action, quantity)
            elif order_type == "LMT" and hasattr(b, "LimitOrder"):
                obj = b.LimitOrder(action, quantity, limit_price)
            elif order_type == "STP" and hasattr(b, "StopOrder"):
                obj = b.StopOrder(action, quantity, stop_price)
            else:
                obj = _FallbackOrderObj(
                    orderType=order_type,
                    action=action,
                    totalQuantity=quantity,
                    lmtPrice=limit_price,
                    auxPrice=stop_price,
                )
        else:
            obj = _FallbackOrderObj(
                orderType=order_type,
                action=action,
                totalQuantity=quantity,
                lmtPrice=limit_price,
                auxPrice=stop_price,
            )

        obj.transmit = transmit
        if parent_id > 0:
            obj.parentId = parent_id
        if oca_group:
            obj.ocaGroup = oca_group
        if order_ref:
            obj.orderRef = order_ref
        if self.account:
            obj.account = self.account
        return obj

    async def submit_order(self, order: Any, **kwargs: Any) -> dict[str, Any]:
        """Submit order with fail-closed bracket SL enforcement, lot quantization, and real fill wait."""
        req: OrderRequest = normalize_order_request(order)
        allow_unprotected_close = bool(kwargs.pop("_allow_unprotected_close", False))

        if not await self.is_connected() or self._ib is None:
            return {
                "success": False,
                "ticket": None,
                "price": None,
                "executed_volume": 0.0,
                "slippage_pips": 0.0,
                "error": "IBKR TWS/Gateway disconnected",
            }

        try:
            direction_norm = (req.direction or "").strip().lower()
            if direction_norm not in ("buy", "sell"):
                return {
                    "success": False,
                    "ticket": None,
                    "price": None,
                    "executed_volume": 0.0,
                    "slippage_pips": 0.0,
                    "error": f"Invalid order direction: {req.direction!r}",
                }

            q_volume = quantize_volume_down(req.volume, step=0.01, min_vol=0.01, max_vol=100.0)
            contract = await self._qualify_contract(req.symbol)
            contract_size = _get_contract_size(req.symbol)
            total_units = round(q_volume * contract_size, 4)
            if total_units <= 0:
                return {
                    "success": False,
                    "ticket": None,
                    "price": None,
                    "executed_volume": 0.0,
                    "slippage_pips": 0.0,
                    "error": f"Computed IBKR quantity <= 0 for {req.symbol} (lots={q_volume})",
                }

            pip_size = _get_pip_size(req.symbol)
            digits = 2 if pip_size >= 0.01 else 5

            raw_sl = kwargs.get("sl") if kwargs.get("sl") is not None else req.sl
            raw_tp = kwargs.get("tp") if kwargs.get("tp") is not None else req.tp

            sl_price: float | None = None
            if raw_sl is not None:
                sl_price = quantize_price(float(raw_sl), tick_size=0.0, digits=digits)
            if self.require_bracket_sl and not allow_unprotected_close and sl_price is None:
                return {
                    "success": False,
                    "ticket": None,
                    "price": None,
                    "executed_volume": 0.0,
                    "slippage_pips": 0.0,
                    "error": f"Fail-closed: stop_loss required on IBKR entry for {req.symbol} (require_bracket_sl=True)",
                }

            tp_price: float | None = (
                quantize_price(float(raw_tp), tick_size=0.0, digits=digits) if raw_tp is not None else None
            )

            entry_ref = _to_positive_float(req.price)
            order_type = (req.order_type or "MARKET").upper()
            if order_type in ("LIMIT", "BUY_LIMIT", "SELL_LIMIT"):
                if entry_ref is None:
                    return {
                        "success": False,
                        "ticket": None,
                        "price": None,
                        "executed_volume": 0.0,
                        "slippage_pips": 0.0,
                        "error": f"Limit order requires positive limit price for {req.symbol}",
                    }
                ib_order_type = "LMT"
                limit_price = quantize_price(entry_ref, tick_size=0.0, digits=digits)
                stop_price = 0.0
            elif order_type in ("STOP", "BUY_STOP", "SELL_STOP"):
                if entry_ref is None:
                    return {
                        "success": False,
                        "ticket": None,
                        "price": None,
                        "executed_volume": 0.0,
                        "slippage_pips": 0.0,
                        "error": f"Stop order requires positive stop price for {req.symbol}",
                    }
                ib_order_type = "STP"
                limit_price = 0.0
                stop_price = quantize_price(entry_ref, tick_size=0.0, digits=digits)
            else:
                ib_order_type = "MKT"
                limit_price = 0.0
                stop_price = 0.0

            if sl_price is not None and entry_ref is not None and not allow_unprotected_close:
                if validated_stop_distance(direction_norm, entry_ref, sl_price) is None:
                    return {
                        "success": False,
                        "ticket": None,
                        "price": None,
                        "executed_volume": 0.0,
                        "slippage_pips": 0.0,
                        "error": f"Invalid SL {sl_price} vs entry {entry_ref} for {direction_norm} {req.symbol}",
                    }

            action = direction_norm.upper()
            close_action = "SELL" if action == "BUY" else "BUY"
            has_children = (sl_price is not None or tp_price is not None) and not allow_unprotected_close

            parent_order = self._make_ib_order(
                order_type=ib_order_type,
                action=action,
                quantity=total_units,
                limit_price=limit_price,
                stop_price=stop_price,
                transmit=not has_children,
                order_ref=req.client_order_id or "",
            )
            parent_trade = self._ib.placeOrder(contract, parent_order)
            parent_id = int(getattr(parent_trade.order, "orderId", 0) or 0)
            bracket_ids: list[int] = [parent_id] if parent_id > 0 else []

            if has_children:
                if parent_id <= 0:
                    raise RuntimeError("IBKR parent order did not yield a valid orderId before bracket attachment")
                oca_group = f"monika_oca_{parent_id}"
                children_specs: list[tuple[str, float, float]] = []
                if tp_price is not None:
                    children_specs.append(("LMT", tp_price, 0.0))
                if sl_price is not None:
                    children_specs.append(("STP", 0.0, sl_price))

                for idx, (child_type, child_lmt, child_stp) in enumerate(children_specs):
                    is_last = idx == (len(children_specs) - 1)
                    child_order = self._make_ib_order(
                        order_type=child_type,
                        action=close_action,
                        quantity=total_units,
                        limit_price=child_lmt,
                        stop_price=child_stp,
                        transmit=is_last,
                        parent_id=parent_id,
                        oca_group=oca_group,
                        order_ref=f"{req.client_order_id}:{child_type}" if req.client_order_id else "",
                    )
                    child_trade = self._ib.placeOrder(contract, child_order)
                    cid = int(getattr(child_trade.order, "orderId", 0) or 0)
                    if cid > 0:
                        bracket_ids.append(cid)

            # Await real fill / broker acknowledgment bounded by fill_wait_timeout_seconds
            try:
                async with asyncio.timeout(self.fill_wait_timeout_seconds):
                    while True:
                        os_obj = getattr(parent_trade, "orderStatus", None)
                        status_str = str(getattr(os_obj, "status", "") or "")
                        is_done = bool(parent_trade.isDone()) if hasattr(parent_trade, "isDone") else False
                        if is_done or status_str in _TERMINAL_ORDER_STATUSES:
                            break
                        if ib_order_type in ("LMT", "STP") and status_str in _ACCEPTED_PENDING_STATUSES:
                            break
                        await asyncio.sleep(0.05)
            except TimeoutError:
                os_obj = getattr(parent_trade, "orderStatus", None)
                status_str = str(getattr(os_obj, "status", "") or "PendingSubmit")
                filled_units = float(getattr(os_obj, "filled", 0.0) or 0.0)
                filled_lots = round(filled_units / contract_size, 4) if contract_size > 0 else 0.0
                avg_price = float(getattr(os_obj, "avgFillPrice", 0.0) or 0.0)
                if filled_lots <= 0.0:
                    return {
                        "success": False,
                        "status": "AMBIGUOUS_RECONCILE_REQUIRED",
                        "ticket": int(getattr(parent_trade.order, "permId", 0) or parent_id or 0) or None,
                        "price": avg_price if avg_price > 0 else None,
                        "executed_volume": 0.0,
                        "slippage_pips": 0.0,
                        "bracket_order_ids": bracket_ids,
                        "error": f"IBKR fill wait timed out after {self.fill_wait_timeout_seconds}s (status={status_str})",
                    }

            os_obj = getattr(parent_trade, "orderStatus", None)
            status_str = str(getattr(os_obj, "status", "") or "Submitted")
            perm_id = int(getattr(parent_trade.order, "permId", 0) or 0)
            ticket = perm_id if perm_id > 0 else parent_id
            filled_units = float(getattr(os_obj, "filled", 0.0) or 0.0)
            executed_lots = round(filled_units / contract_size, 4) if filled_units > 0 and contract_size > 0 else 0.0
            if status_str in ("Cancelled", "ApiCancelled", "Inactive"):
                return {
                    "success": False,
                    "ticket": ticket or None,
                    "price": None,
                    "executed_volume": executed_lots,
                    "slippage_pips": 0.0,
                    "status": status_str,
                    "bracket_order_ids": bracket_ids,
                    "error": f"IBKR order terminated with status={status_str}",
                }

            raw_avg = float(getattr(os_obj, "avgFillPrice", 0.0) or 0.0)
            fill_price = raw_avg if raw_avg > 0.0 else entry_ref
            slippage_pips = 0.0
            if fill_price and entry_ref and pip_size > 0:
                raw_diff = (fill_price - entry_ref) if action == "BUY" else (entry_ref - fill_price)
                slippage_pips = round(raw_diff / pip_size, 2)

            return {
                "success": True,
                "ticket": ticket,
                "price": fill_price,
                "executed_volume": executed_lots if ib_order_type == "MKT" else (executed_lots or q_volume),
                "slippage_pips": slippage_pips,
                "status": status_str,
                "bracket_order_ids": bracket_ids,
                "error": None,
            }
        except Exception as e:
            logger.error("[IBKR] Order submission failed: %s", e)
            return {
                "success": False,
                "ticket": None,
                "price": None,
                "executed_volume": 0.0,
                "slippage_pips": 0.0,
                "error": str(e),
            }

    async def cancel_order(self, client_order_id: str) -> bool:
        """Cancel an active order by numeric orderId/permId or client_order_id orderRef."""
        if not await self.is_connected() or self._ib is None:
            return False
        try:
            target_key = str(client_order_id).strip()
            target_int: int | None = int(target_key) if target_key.lstrip("-").isdigit() else None
            for trade in self._ib.openTrades():
                ord_obj = getattr(trade, "order", None)
                if ord_obj is None:
                    continue
                oid = getattr(ord_obj, "orderId", None)
                pid = getattr(ord_obj, "permId", None)
                ref = str(getattr(ord_obj, "orderRef", "") or "")
                if (target_int is not None and (oid == target_int or pid == target_int)) or (ref and ref == target_key):
                    self._ib.cancelOrder(ord_obj)
                    return True
            return False
        except Exception as e:
            logger.error("[IBKR] Cancel order failed for %s: %s", client_order_id, e)
            return False

    async def get_orders(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        """Return list of active pending orders."""
        if not await self.is_connected() or self._ib is None:
            return []
        try:
            orders: list[dict[str, Any]] = []
            target_clean = strip_broker_affixes(symbol).upper() if symbol else None
            for t in self._ib.openTrades():
                sec = str(getattr(t.contract, "symbol", "") or "")
                if target_clean and strip_broker_affixes(sec).upper() != target_clean:
                    continue
                ord_obj = t.order
                os_obj = getattr(t, "orderStatus", None)
                orders.append(
                    {
                        "ticket": int(getattr(ord_obj, "permId", 0) or getattr(ord_obj, "orderId", 0) or 0),
                        "order_id": int(getattr(ord_obj, "orderId", 0) or 0),
                        "client_order_id": str(getattr(ord_obj, "orderRef", "") or ""),
                        "symbol": sec,
                        "type": str(getattr(ord_obj, "action", "") or ""),
                        "order_type": str(getattr(ord_obj, "orderType", "") or ""),
                        "volume": float(getattr(ord_obj, "totalQuantity", 0.0) or 0.0),
                        "price": float(getattr(ord_obj, "lmtPrice", 0.0) or getattr(ord_obj, "auxPrice", 0.0) or 0.0),
                        "status": str(getattr(os_obj, "status", "") or ""),
                    }
                )
            return orders
        except Exception as e:
            logger.error("[IBKR] Error fetching orders: %s", e)
            return []

    async def get_positions(self) -> list[dict[str, Any]]:
        """Return open positions with cross-process deterministic positive tickets."""
        if not await self.is_connected() or self._ib is None:
            return []
        try:
            positions: list[dict[str, Any]] = []
            for p in self._ib.positions():
                sym = str(getattr(p.contract, "symbol", "") or "")
                sec_type = str(getattr(p.contract, "secType", "") or "")
                con_id = getattr(p.contract, "conId", None)
                raw_pos = float(getattr(p, "position", 0.0) or 0.0)
                if raw_pos == 0.0:
                    continue
                try:
                    c_size = _get_contract_size(sym)
                except ValueError:
                    c_size = 1.0
                vol_lots = round(abs(raw_pos) / c_size, 4) if c_size > 0 else abs(raw_pos)
                account_str = str(getattr(p, "account", "") or "")
                ticket = _deterministic_position_ticket(account_str, con_id, sym, sec_type)
                positions.append(
                    {
                        "ticket": ticket,
                        "con_id": con_id,
                        "symbol": sym,
                        "type": "BUY" if raw_pos > 0 else "SELL",
                        "direction": "buy" if raw_pos > 0 else "sell",
                        "volume": vol_lots,
                        "units": abs(raw_pos),
                        "price_open": float(getattr(p, "avgCost", 0.0) or 0.0),
                        "account": account_str,
                    }
                )
            return positions
        except Exception as e:
            logger.error("[IBKR] Error fetching positions: %s", e)
            return []

    async def get_account_info(self) -> dict[str, Any]:
        """Return finite float account metrics with fail-closed zero values when disconnected."""
        if not await self.is_connected() or self._ib is None:
            return {
                "balance": 0.0,
                "equity": 0.0,
                "margin": 0.0,
                "free_margin": 0.0,
                "leverage": 0.0,
                "connected": False,
                "broker": "Interactive Brokers",
            }
        try:
            summary = self._ib.accountSummary()
            acc_dict: dict[str, float] = {}
            for item in summary:
                try:
                    val = float(item.value)
                except TypeError, ValueError:
                    continue
                if math.isfinite(val):
                    acc_dict[str(item.tag)] = val

            equity = acc_dict.get("NetLiquidation", 0.0)
            balance = acc_dict.get("TotalCashValue", equity)
            margin = acc_dict.get("InitMarginReq", 0.0)
            free_margin = acc_dict.get("AvailableFunds", max(0.0, equity - margin))
            gross_pos = acc_dict.get("GrossPositionValue")
            leverage: float | None = (
                round(abs(gross_pos) / equity, 4) if gross_pos is not None and equity > 0.0 else None
            )

            return {
                "balance": balance,
                "equity": equity,
                "margin": margin,
                "free_margin": free_margin,
                "leverage": leverage,
                "connected": True,
                "broker": "Interactive Brokers",
            }
        except Exception as e:
            logger.error("[IBKR] Error reading account info: %s", e)
            return {
                "balance": 0.0,
                "equity": 0.0,
                "margin": 0.0,
                "free_margin": 0.0,
                "leverage": 0.0,
                "connected": False,
                "error": str(e),
                "broker": "Interactive Brokers",
            }

    async def close_position(self, ticket: int, lots: Optional[float] = None) -> dict[str, Any]:
        """Close an open position by submitting a reduce-only opposite market order."""
        positions = await self.get_positions()
        target = next((p for p in positions if p.get("ticket") == ticket), None)
        if not target:
            return {
                "success": False,
                "ticket": ticket,
                "price": None,
                "pnl": 0.0,
                "error": f"Position {ticket} not found",
            }

        opposite_dir = "SELL" if target["type"] == "BUY" else "BUY"
        close_vol = min(float(lots), float(target["volume"])) if lots is not None else float(target["volume"])
        order = OrderRequest(
            symbol=target["symbol"],
            direction=opposite_dir,
            volume=close_vol,
            order_type="MARKET",
            comment=f"Close {ticket}",
        )
        res = await self.submit_order(order, _allow_unprotected_close=True)
        return {
            "success": bool(res.get("success", False)),
            "ticket": ticket,
            "close_ticket": res.get("ticket"),
            "price": res.get("price"),
            "pnl": 0.0,
            "error": res.get("error"),
        }


__all__ = [
    "IBKRBrokerAdapter",
    "IBKRClientProtocol",
    "IBKR_LIVE_PORTS",
    "IBKR_PAPER_PORTS",
]
