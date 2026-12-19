# ==============================================================================
# File: infrastructure/adapters/broker_gateway_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #2 (BrokerGatewayPort)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any, Mapping, Optional, Sequence

from monika.domain.ports.broker_gateway_port import (
    BrokerClockPort,
    BrokerClockSnapshot,
    BrokerGatewayPort,
    BrokerHealthPort,
    BrokerHealthSnapshot,
    BrokerOrderFlowSnapshot,
    OrderFlowPort,
    OrderIdempotencyPort,
    OrderRateThrottlerPort,
    RateLimitVerdict,
)
from monika.domain.ports.execution import BrokerPort
from monika.infrastructure.brokers import mt5_compat
from monika.infrastructure.brokers.broker_factory import create_broker_adapter_from_settings
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import HeartbeatManager
from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard, get_idempotency_guard
from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver
from monika.infrastructure.brokers.mt5_order_flow_adapter import Mt5OrderFlowAdapter
from monika.infrastructure.brokers.rate_throttler import RateThrottler


class InfrastructureBrokerClockAdapter(BrokerClockPort):
    """Concrete BrokerClockPort delegating to BrokerTimeResolver."""

    def resolve_offset_seconds(
        self,
        settings: Optional[Mapping[str, object]] = None,
        *,
        force_refresh: bool = False,
    ) -> int:
        cfg = dict(settings) if settings is not None else None
        return int(BrokerTimeResolver.resolve_offset_seconds(settings=cfg, force_refresh=force_refresh))

    def get_clock_snapshot(self, settings: Optional[Mapping[str, object]] = None) -> BrokerClockSnapshot:
        offset = self.resolve_offset_seconds(settings=settings)
        return BrokerClockSnapshot(
            utc_now=datetime.now(timezone.utc),
            offset_seconds=offset,
            source="broker_time_resolver",
        )


class InfrastructureBrokerHealthAdapter(BrokerHealthPort):
    """Concrete BrokerHealthPort probing terminal availability and EA watchdog liveness."""

    def __init__(self, heartbeat_manager: Optional[HeartbeatManager] = None) -> None:
        self._heartbeat = heartbeat_manager or HeartbeatManager()

    async def probe_health(self) -> BrokerHealthSnapshot:
        native = bool(mt5_compat.is_native_mt5_available())
        linux_bridge = bool(mt5_compat.is_mt5linux_available())
        backend = "native_terminal" if native else ("remote_bridge" if linux_bridge else "simulated")
        alive, age = self._heartbeat.check_ea_alive()
        return BrokerHealthSnapshot(
            connected=native or linux_bridge,
            backend=backend,
            watchdog_alive=bool(alive),
            watchdog_age_seconds=int(age) if age >= 0 else None,
            detail="healthy" if (native or linux_bridge or alive) else "offline_or_paper",
        )

    def check_watchdog_alive(self, stale_threshold_seconds: Optional[float] = None) -> tuple[bool, int]:
        alive, age = self._heartbeat.check_ea_alive(stale_threshold_seconds=stale_threshold_seconds)
        return (bool(alive), int(age))

    def check_watchdog_alive_for_path(
        self,
        terminal_common_path: Optional[str] = None,
        *,
        stale_threshold_seconds: Optional[float] = None,
    ) -> tuple[bool, int]:
        mgr = HeartbeatManager(mt5_common_path=terminal_common_path) if terminal_common_path else self._heartbeat
        alive, age = mgr.check_ea_alive(stale_threshold_seconds=stale_threshold_seconds)
        return (bool(alive), int(age))


class InfrastructureOrderIdempotencyAdapter(OrderIdempotencyPort):
    """Concrete OrderIdempotencyPort wrapping IdempotencyGuard."""

    def __init__(self, guard: Optional[IdempotencyGuard] = None) -> None:
        self._guard = guard or get_idempotency_guard()

    def generate_key(
        self,
        *,
        symbol: str,
        direction: str,
        entry_price: float = 0.0,
        analysis_id: Optional[int] = None,
        proposal_id: Optional[str] = None,
    ) -> str:
        return self._guard.generate_key(
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            analysis_id=analysis_id,
            proposal_id=proposal_id,
        )

    async def acquire_lock(
        self,
        key: str,
        symbol: str,
        direction: str,
        *,
        ttl_seconds: float = 60.0,
        require_durable: bool = True,
    ) -> tuple[bool, Optional[str]]:
        acquired, reason = await self._guard.acquire_lock(
            key,
            symbol=symbol,
            direction=direction,
            ttl_seconds=ttl_seconds,
            require_durable=require_durable,
        )
        return (bool(acquired), str(reason) if reason is not None else None)

    async def mark_completed(
        self,
        key: str,
        ticket: Optional[int],
        metadata: Optional[Mapping[str, object]] = None,
    ) -> None:
        await self._guard.mark_completed(key, ticket=ticket, metadata=dict(metadata) if metadata else None)

    async def mark_failed(self, key: str, error: str) -> None:
        await self._guard.mark_failed(key, error=error)

    async def mark_ambiguous(
        self,
        key: str,
        reason: str,
        metadata: Optional[Mapping[str, object]] = None,
    ) -> None:
        await self._guard.mark_ambiguous(key, reason, metadata=dict(metadata) if metadata else None)

    async def release_if_unsettled(self, key: str) -> None:
        await self._guard.release_if_unsettled(key)

    async def release_lock(self, key: str) -> None:
        await self._guard.release_lock(key)


class InfrastructureOrderRateThrottlerAdapter(OrderRateThrottlerPort):
    """Concrete OrderRateThrottlerPort wrapping RateThrottler."""

    def __init__(self, throttler: Optional[RateThrottler] = None) -> None:
        self._throttler = throttler or RateThrottler()

    async def acquire(self, *, category: str = "orders") -> RateLimitVerdict:
        verdict = await self._throttler.acquire(category=category)
        return RateLimitVerdict(
            allowed=bool(verdict.allowed),
            reason=str(verdict.reason or ""),
            retry_after_seconds=float(verdict.retry_after or 0.0),
        )

    async def wait_and_acquire(self, *, timeout: float = 10.0, category: str = "orders") -> RateLimitVerdict:
        verdict = await self._throttler.wait_and_acquire(timeout=timeout, category=category)
        return RateLimitVerdict(
            allowed=bool(verdict.allowed),
            reason=str(verdict.reason or ""),
            retry_after_seconds=float(verdict.retry_after or 0.0),
        )


class InfrastructureOrderFlowAdapter(OrderFlowPort):
    """Concrete OrderFlowPort wrapping broker depth-of-market reads."""

    def __init__(self, dom_adapter: Optional[Mt5OrderFlowAdapter] = None) -> None:
        self._dom = dom_adapter or Mt5OrderFlowAdapter()

    async def fetch_snapshot(self, symbol: str) -> BrokerOrderFlowSnapshot:
        supported = await self._dom.check_dom_support(symbol)
        if not supported:
            return BrokerOrderFlowSnapshot(symbol=symbol, dom_supported=False)
        books = await self._dom.fetch_dom_books(symbol)
        if not books:
            return BrokerOrderFlowSnapshot(symbol=symbol, dom_supported=True, levels_count=0)
        bid_vol = 0.0
        ask_vol = 0.0
        for item in books:
            vol = float(getattr(item, "volume_real", 0.0) or getattr(item, "volume", 0.0) or 0.0)
            entry_type = int(getattr(item, "type", 0) or 0)
            if entry_type == 2:
                bid_vol += vol
            elif entry_type == 1:
                ask_vol += vol
        total = bid_vol + ask_vol
        imbalance = (bid_vol - ask_vol) / total if total > 0.0 else 0.0
        return BrokerOrderFlowSnapshot(
            symbol=symbol,
            dom_supported=True,
            bid_volume=bid_vol,
            ask_volume=ask_vol,
            imbalance=imbalance,
            levels_count=len(books),
        )


class InfrastructureBrokerGatewayAdapter(BrokerGatewayPort):
    """Concrete BrokerGatewayPort encapsulating all broker adapters and supporting infrastructure."""

    def __init__(
        self,
        *,
        clock_port: Optional[BrokerClockPort] = None,
        health_port: Optional[BrokerHealthPort] = None,
        idempotency_port: Optional[OrderIdempotencyPort] = None,
        throttler_port: Optional[OrderRateThrottlerPort] = None,
        order_flow_port: Optional[OrderFlowPort] = None,
    ) -> None:
        self._clock = clock_port or InfrastructureBrokerClockAdapter()
        self._health = health_port or InfrastructureBrokerHealthAdapter()
        self._idempotency = idempotency_port or InfrastructureOrderIdempotencyAdapter()
        self._throttler = throttler_port or InfrastructureOrderRateThrottlerAdapter()
        self._order_flow = order_flow_port or InfrastructureOrderFlowAdapter()

    def resolve_broker(
        self,
        settings: Mapping[str, object],
        *,
        dry_run: Optional[bool] = None,
    ) -> Optional[BrokerPort]:
        _ = dry_run
        return create_broker_adapter_from_settings(dict(settings))

    def create_simulated_broker(
        self,
        *,
        initial_balance: float = 10000.0,
        atr_slippage_pips: float = 0.5,
    ) -> BrokerPort:
        return SimulatedBrokerAdapter(
            initial_balance=initial_balance,
            atr_slippage_pips=atr_slippage_pips,
        )

    def create_named_broker(self, name: str, **kwargs: object) -> BrokerPort:
        key = str(name or "").strip().lower()
        kw: dict[str, Any] = dict(kwargs)
        if key in ("live", "mt5", "mt5_live"):
            from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter

            return MT5LiveAdapter(**kw)
        if key in ("simulated", "paper"):
            return SimulatedBrokerAdapter(**kw)
        if key == "remote_gateway":
            from monika.infrastructure.brokers.mt5_remote_gateway_adapter import MT5RemoteGatewayAdapter

            return MT5RemoteGatewayAdapter(**kw)
        if key in ("ibkr", "interactive_brokers"):
            from monika.infrastructure.brokers.ibkr_adapter import IBKRBrokerAdapter

            return IBKRBrokerAdapter(**kw)
        raise ValueError(f"Unsupported named broker adapter: {name}")

    def create_terminal_client(self, settings: Mapping[str, object]) -> object:
        from monika.infrastructure.brokers.mt5.client import MT5Client

        cfg = dict(settings)
        if not isinstance(MT5Client, type):
            return MT5Client(settings=cfg)
        existing = MT5Client._instance
        if existing is not None and not getattr(existing, "settings", None) and cfg:
            MT5Client.reset()
            existing = None
        return existing if existing is not None else MT5Client.get_instance(settings=cfg)

    def create_heartbeat_manager(self, common_path: str = "", expected_magic: Optional[int] = None) -> object:
        from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import HeartbeatManager

        return HeartbeatManager(mt5_common_path=common_path, expected_magic=expected_magic)

    def create_live_broker(
        self,
        client: object,
        *,
        settings: Mapping[str, object],
        dry_run: bool = True,
        service: Optional[object] = None,
    ) -> BrokerPort:
        from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter

        client_obj: Any = client
        return MT5LiveAdapter(client_obj, settings=dict(settings), dry_run=dry_run, service=service)

    def create_rate_throttler(self, settings: Mapping[str, object]) -> OrderRateThrottlerPort:
        return InfrastructureOrderRateThrottlerAdapter(RateThrottler(settings=dict(settings)))

    def is_live_terminal_broker(self, adapter: object) -> bool:
        from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter

        return isinstance(adapter, MT5LiveAdapter)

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
        from monika.infrastructure.brokers.mt5 import client as mt5_client_mod

        cli: Any = client
        if hasattr(cli, "get_deal_history"):
            try:
                return list(
                    await cli.get_deal_history(
                        ticket=broker_ticket,
                        symbol=symbol,
                        date_from=date_from,
                        date_to=date_to,
                        as_dicts=as_dicts,
                    )
                )
            except TypeError as exc:
                logging.getLogger(__name__).debug(f"Gateway get_deal_history signature fallback: {exc}")
        if broker_ticket is not None and symbol is None and date_from is None and date_to is None and not as_dicts:
            deals = await cli._run(mt5_client_mod._get_deal_history, broker_ticket)
        else:
            deals = await cli._run(
                mt5_client_mod._get_deal_history,
                broker_ticket,
                symbol,
                date_from,
                date_to,
                0,
                as_dicts,
            )
        return list(deals) if deals else []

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
        from monika.infrastructure.brokers.mt5 import client as mt5_client_mod

        cli: Any = client
        if hasattr(cli, "get_order_history"):
            try:
                return list(
                    await cli.get_order_history(
                        ticket=broker_ticket,
                        symbol=symbol,
                        date_from=date_from,
                        date_to=date_to,
                        as_dicts=as_dicts,
                    )
                )
            except TypeError as exc:
                logging.getLogger(__name__).debug(f"Gateway get_deal_history signature fallback: {exc}")
        orders = await cli._run(
            mt5_client_mod._get_order_history,
            broker_ticket,
            symbol,
            date_from,
            date_to,
            0,
            as_dicts,
        )
        return list(orders) if orders else []

    async def discover_broker_universe(
        self,
        client: object,
        *,
        include_equities: bool = False,
        base_watchlist: Sequence[str] = (),
        max_symbols: int = 60,
    ) -> list[dict[str, Any]]:
        from monika.infrastructure.brokers.mt5.universe_discovery import discover_broker_universe

        return await discover_broker_universe(
            client,
            include_equities=include_equities,
            base_watchlist=base_watchlist,
            max_symbols=max_symbols,
        )

    @property
    def clock(self) -> BrokerClockPort:
        return self._clock

    @property
    def health(self) -> BrokerHealthPort:
        return self._health

    @property
    def idempotency(self) -> OrderIdempotencyPort:
        return self._idempotency

    @property
    def throttler(self) -> OrderRateThrottlerPort:
        return self._throttler

    @property
    def order_flow(self) -> OrderFlowPort:
        return self._order_flow


__all__ = [
    "InfrastructureBrokerClockAdapter",
    "InfrastructureBrokerGatewayAdapter",
    "InfrastructureBrokerHealthAdapter",
    "InfrastructureOrderFlowAdapter",
    "InfrastructureOrderIdempotencyAdapter",
    "InfrastructureOrderRateThrottlerAdapter",
]
