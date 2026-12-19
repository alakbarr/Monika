# ==============================================================================
# File: domain/ports/broker_gateway_port.py
# ==============================================================================

"""
Canonical Domain Port #2: Broker Gateway Port.

Encapsulates concrete broker transports (live terminal, remote gateway, IBKR,
simulated paper engine) behind strictly typed domain protocols and immutable DTOs.
Zero broker-SDK specifics leak into the domain or application layers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Optional, Protocol, Sequence, runtime_checkable

from monika.domain.ports.execution import BrokerPort


@dataclass(frozen=True)
class BrokerHealthSnapshot:
    """Typed connectivity and watchdog health state for the active broker."""

    connected: bool
    backend: str
    watchdog_alive: bool = False
    watchdog_age_seconds: Optional[int] = None
    detail: str = ""


@dataclass(frozen=True)
class BrokerClockSnapshot:
    """Typed broker clock offset relative to UTC."""

    utc_now: datetime
    offset_seconds: int
    source: str = "broker_clock"


@dataclass(frozen=True)
class RateLimitVerdict:
    """Typed verdict from the broker order rate throttler."""

    allowed: bool
    reason: str = ""
    retry_after_seconds: float = 0.0

    @property
    def retry_after(self) -> float:
        """Backward-compatible alias for retry_after_seconds."""
        return self.retry_after_seconds


@dataclass(frozen=True)
class BrokerOrderFlowSnapshot:
    """Typed order-book / DOM snapshot for an instrument."""

    symbol: str
    dom_supported: bool
    bid_volume: float = 0.0
    ask_volume: float = 0.0
    imbalance: float = 0.0
    levels_count: int = 0


@runtime_checkable
class BrokerClockPort(Protocol):
    """Pure domain port resolving broker server UTC offset and canonical bar timestamps."""

    def resolve_offset_seconds(
        self,
        settings: Optional[Mapping[str, object]] = None,
        *,
        force_refresh: bool = False,
    ) -> int:
        """Resolve broker server UTC offset in seconds."""
        ...

    def get_clock_snapshot(self, settings: Optional[Mapping[str, object]] = None) -> BrokerClockSnapshot:
        """Return current UTC time alongside active broker offset."""
        ...


@runtime_checkable
class BrokerHealthPort(Protocol):
    """Pure domain port probing broker terminal connectivity and EA watchdog liveness."""

    async def probe_health(self) -> BrokerHealthSnapshot:
        """Probe broker connectivity and watchdog status."""
        ...

    def check_watchdog_alive(self, stale_threshold_seconds: Optional[float] = None) -> tuple[bool, int]:
        """Return `(is_alive, age_seconds)` from the execution watchdog."""
        ...

    def check_watchdog_alive_for_path(
        self,
        terminal_common_path: Optional[str] = None,
        *,
        stale_threshold_seconds: Optional[float] = None,
    ) -> tuple[bool, int]:
        """Check execution watchdog heartbeat liveness at an explicit terminal common directory."""
        ...


@runtime_checkable
class OrderIdempotencyPort(Protocol):
    """Pure domain port guarding against duplicate broker order submissions."""

    def generate_key(
        self,
        *,
        symbol: str,
        direction: str,
        entry_price: float = 0.0,
        analysis_id: Optional[int] = None,
        proposal_id: Optional[str] = None,
    ) -> str:
        """Compute deterministic idempotency key for an order intent."""
        ...

    async def acquire_lock(
        self,
        key: str,
        symbol: str,
        direction: str,
        *,
        ttl_seconds: float = 60.0,
        require_durable: bool = True,
    ) -> tuple[bool, Optional[str]]:
        """Acquire exclusive submission lock for `key`; returns `(acquired, rejection_reason)`."""
        ...

    async def mark_completed(
        self,
        key: str,
        ticket: Optional[int],
        metadata: Optional[Mapping[str, object]] = None,
    ) -> None:
        """Record successful broker ticket completion for `key`."""
        ...

    async def mark_failed(self, key: str, error: str) -> None:
        """Record terminal failure for `key`."""
        ...

    async def release_lock(self, key: str) -> None:
        """Release an in-flight idempotency lock."""
        ...


@runtime_checkable
class OrderRateThrottlerPort(Protocol):
    """Pure domain port enforcing broker submission rate limits."""

    async def acquire(self, *, category: str = "orders") -> RateLimitVerdict:
        """Attempt to acquire a rate-limit token immediately."""
        ...

    async def wait_and_acquire(self, *, timeout: float = 10.0, category: str = "orders") -> RateLimitVerdict:
        """Wait up to `timeout` seconds for a rate-limit token."""
        ...


@runtime_checkable
class OrderFlowPort(Protocol):
    """Pure domain port reading broker depth-of-market / order-flow snapshots."""

    async def fetch_snapshot(self, symbol: str) -> BrokerOrderFlowSnapshot:
        """Fetch aggregated DOM / order-flow snapshot for `symbol`."""
        ...


@runtime_checkable
class BrokerGatewayPort(Protocol):
    """Canonical gateway resolving typed broker adapters, clock, health, idempotency, throttling, and order flow."""

    def resolve_broker(
        self,
        settings: Mapping[str, object],
        *,
        dry_run: Optional[bool] = None,
    ) -> Optional[BrokerPort]:
        """Resolve configured BrokerPort (Simulated, Live Terminal, Remote Gateway, or IBKR)."""
        ...

    def create_simulated_broker(
        self,
        *,
        initial_balance: float = 10000.0,
        atr_slippage_pips: float = 0.5,
    ) -> BrokerPort:
        """Create an isolated simulated BrokerPort for paper trading or backtesting."""
        ...

    def create_named_broker(self, name: str, **kwargs: object) -> BrokerPort:
        """Instantiate a named broker adapter ('live', 'simulated', 'remote_gateway', 'ibkr')."""
        ...

    def create_terminal_client(self, settings: Mapping[str, object]) -> object:
        """Instantiate the default broker terminal transport client for execution services."""
        ...

    def create_heartbeat_manager(self, common_path: str = "", expected_magic: Optional[int] = None) -> object:
        """Instantiate the EA bridge heartbeat manager bound to `common_path`."""
        ...

    def create_live_broker(
        self,
        client: object,
        *,
        settings: Mapping[str, object],
        dry_run: bool = True,
        service: Optional[object] = None,
    ) -> BrokerPort:
        """Instantiate the live terminal BrokerPort adapter wrapping `client`."""
        ...

    def create_rate_throttler(self, settings: Mapping[str, object]) -> OrderRateThrottlerPort:
        """Instantiate a configured OrderRateThrottlerPort for execution throttling."""
        ...

    def is_live_terminal_broker(self, adapter: object) -> bool:
        """Return True when `adapter` is a live terminal broker adapter."""
        ...

    async def fetch_terminal_deal_history(
        self,
        client: object,
        broker_ticket: Optional[int] = None,
        *,
        symbol: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        as_dicts: bool = False,
    ) -> list[object]:
        """Fetch terminal deal history records filtered by ticket, symbol, and/or date range."""
        ...

    async def fetch_terminal_order_history(
        self,
        client: object,
        broker_ticket: Optional[int] = None,
        *,
        symbol: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        as_dicts: bool = False,
    ) -> list[object]:
        """Fetch terminal historical orders filtered by ticket, symbol, and/or date range."""
        ...

    async def discover_broker_universe(
        self,
        client: object,
        *,
        include_equities: bool = False,
        base_watchlist: Sequence[str] = (),
        max_symbols: int = 60,
    ) -> list[dict[str, Any]]:
        """Discover deduplicated tradable liquid symbols from the connected broker terminal."""
        ...

    @property
    def clock(self) -> BrokerClockPort:
        """Broker clock offset resolution port."""
        ...

    @property
    def health(self) -> BrokerHealthPort:
        """Broker connectivity and watchdog health port."""
        ...

    @property
    def idempotency(self) -> OrderIdempotencyPort:
        """Order submission idempotency guard port."""
        ...

    @property
    def throttler(self) -> OrderRateThrottlerPort:
        """Broker API rate-limiting port."""
        ...

    @property
    def order_flow(self) -> OrderFlowPort:
        """Depth-of-market / order-flow inspection port."""
        ...


__all__ = [
    "BrokerClockPort",
    "BrokerClockSnapshot",
    "BrokerGatewayPort",
    "BrokerHealthPort",
    "BrokerHealthSnapshot",
    "OrderFlowPort",
    "BrokerOrderFlowSnapshot",
    "OrderIdempotencyPort",
    "OrderRateThrottlerPort",
    "RateLimitVerdict",
]
