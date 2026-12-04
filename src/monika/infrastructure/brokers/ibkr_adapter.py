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
from collections import OrderedDict
import hashlib
import importlib
import logging
import math
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from monika.core.primitives.bounded_lru_cache import BoundedLRUCache
import monika.core.primitives.clock as clock
from monika.domain.execution.broker_plugin import OrderRequest, normalize_order_request
from monika.domain.market.instrument_identity import strip_broker_affixes
from monika.domain.risk.position_math import (
    quantize_price,
    quantize_volume_down,
    validated_stop_distance,
)
from monika.infrastructure.brokers._ibkr_execution_helpers import (
    cancel_order as _cancel_order_helper,
    close_position as _close_position_helper,
    get_account_info as _get_account_info_helper,
    get_orders as _get_orders_helper,
    get_positions as _get_positions_helper,
    modify_pending_order as _modify_pending_order_helper,
    submit_order as _submit_order_helper,
)
from monika.infrastructure.brokers.broker_adapter import (
    BrokerAdapter,
    _get_contract_size,
    _get_pip_size,
)

logger = logging.getLogger("TradingAgent.IBKRAdapter")

IBKR_PAPER_PORTS: frozenset[int] = frozenset({7497, 4002})
IBKR_LIVE_PORTS: frozenset[int] = frozenset({7496, 4001})
_TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset({"Filled", "Cancelled", "ApiCancelled", "Inactive"})
_ACCEPTED_PENDING_STATUSES: frozenset[str] = frozenset({"Submitted", "PreSubmitted"})
_EXPORTED_SEAMS = (
    OrderRequest,
    normalize_order_request,
    quantize_price,
    quantize_volume_down,
    validated_stop_distance,
    _get_contract_size,
    _get_pip_size,
    _TERMINAL_ORDER_STATUSES,
    _ACCEPTED_PENDING_STATUSES,
)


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
        return await _submit_order_helper(self, order, **kwargs)

    async def cancel_order(self, client_order_id: str) -> bool:
        return await _cancel_order_helper(self, client_order_id)

    async def modify_pending_order(
        self,
        ticket_or_id: Any,
        *,
        price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        expiration_utc: Optional[Any] = None,
    ) -> dict[str, Any]:
        return await _modify_pending_order_helper(
            self,
            ticket_or_id,
            price=price,
            sl=sl,
            tp=tp,
            expiration_utc=expiration_utc,
        )

    async def get_orders(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        return await _get_orders_helper(self, symbol=symbol)

    async def get_positions(self) -> list[dict[str, Any]]:
        return await _get_positions_helper(self)

    async def get_account_info(self) -> dict[str, Any]:
        return await _get_account_info_helper(self)

    async def close_position(self, ticket: int, lots: Optional[float] = None) -> dict[str, Any]:
        return await _close_position_helper(self, ticket, lots=lots)


__all__ = [
    "IBKRBrokerAdapter",
    "IBKRClientProtocol",
    "IBKR_LIVE_PORTS",
    "IBKR_PAPER_PORTS",
]
