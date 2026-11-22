# ==============================================================================
# File: domain/ports/broker_gateway_port.py
# ==============================================================================

"""
Canonical Domain Port #2: Broker Gateway Port.

Unifies BrokerPort, BrokerPlugin, MT5 client lifecycle, EA heartbeat/watchdog,
idempotency guard, trade audit logging, broker clock resolution, and order flow
adapters behind a pure domain protocol.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Protocol, runtime_checkable

from monika.domain.ports.execution import BrokerPort


@runtime_checkable
class BrokerGatewayPort(Protocol):
    """Canonical gateway for broker adapters, client lifecycle, EA watchdog, and audit logging."""

    def get_mt5_client(self, settings: Optional[Dict[str, Any]] = None) -> Any:
        """Return singleton/configured MT5 client adapter."""
        ...

    def create_mt5_client(self, settings: Optional[Dict[str, Any]] = None) -> Any:
        """Instantiate a fresh MT5 client adapter."""
        ...

    def create_broker_adapter(self, settings: Dict[str, Any], **kwargs: Any) -> Optional[BrokerPort]:
        """Create configured broker adapter (Paper/Simulated, MT5 Live, Remote Gateway, or IBKR)."""
        ...

    def get_adapter_class(self, kind: str) -> Any:
        """Return broker adapter class by kind ('base', 'mt5_live', 'simulated', 'remote', 'ibkr')."""
        ...

    def get_heartbeat_manager(self, *args: Any, **kwargs: Any) -> Any:
        """Create or resolve EA HeartbeatManager."""
        ...

    def get_ea_watchdog(self, *args: Any, **kwargs: Any) -> Any:
        """Create or resolve EAWatchdog monitor."""
        ...

    def get_idempotency_guard(self) -> Any:
        """Return canonical broker order IdempotencyGuard."""
        ...

    def get_trade_audit_logger(self, *args: Any, **kwargs: Any) -> Any:
        """Return TradeAuditLogger."""
        ...

    def get_broker_time_resolver(self) -> Any:
        """Return BrokerTimeResolver utility."""
        ...

    def get_order_flow_adapter(self, *args: Any, **kwargs: Any) -> Any:
        """Return broker order-flow/DOM adapter."""
        ...

    def get_rate_throttler(self, *args: Any, **kwargs: Any) -> Any:
        """Return broker API rate throttler."""
        ...

    def get_mt5_compat_status(self) -> Dict[str, Any]:
        """Return native/mt5linux compatibility probe helpers and status."""
        ...

    def ensure_mt5_module(self) -> Any:
        """Resolve native/compat MetaTrader5 module via infrastructure compat layer."""
        ...


_BROKER_GATEWAY_PORT: Optional[BrokerGatewayPort] = None


def register_broker_gateway_port(port: BrokerGatewayPort) -> None:
    """Register the canonical BrokerGatewayPort from the composition root."""
    global _BROKER_GATEWAY_PORT
    _BROKER_GATEWAY_PORT = port


def get_broker_gateway_port() -> BrokerGatewayPort:
    """Return the registered BrokerGatewayPort (fail-closed if unregistered)."""
    if _BROKER_GATEWAY_PORT is None:
        raise RuntimeError("BrokerGatewayPort is not registered in domain.ports.broker_gateway_port")
    return _BROKER_GATEWAY_PORT


__all__ = [
    "BrokerGatewayPort",
    "register_broker_gateway_port",
    "get_broker_gateway_port",
]
