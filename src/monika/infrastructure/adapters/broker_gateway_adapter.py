# ==============================================================================
# File: infrastructure/adapters/broker_gateway_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #2 (BrokerGatewayPort)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.execution import BrokerPort
from monika.infrastructure.brokers import mt5_compat
from monika.infrastructure.brokers.audit_logger import TradeAuditLogger
from monika.infrastructure.brokers.broker_adapter import (
    BrokerAdapter,
    MT5LiveAdapter,
    MT5RemoteGatewayAdapter,
    SimulatedBrokerAdapter,
    create_broker_adapter_from_settings,
)
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import HeartbeatManager
from monika.infrastructure.brokers.ea_bridge.watchdog import EAWatchdog
from monika.infrastructure.brokers.ibkr_adapter import IBKRBrokerAdapter
from monika.infrastructure.brokers.idempotency_guard import get_idempotency_guard
from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver
from monika.infrastructure.brokers.mt5.client import MT5Client, get_mt5_client
from monika.infrastructure.brokers.mt5_order_flow_adapter import Mt5OrderFlowAdapter
from monika.infrastructure.brokers.rate_throttler import RateThrottler


class InfrastructureBrokerGatewayAdapter(BrokerGatewayPort):
    """Concrete BrokerGatewayPort unifying MT5, IBKR, Simulated, EA Watchdog, and Audit adapters."""

    def get_mt5_client(self, settings: Optional[Dict[str, Any]] = None) -> Any:
        return get_mt5_client(settings=settings)

    def create_mt5_client(self, settings: Optional[Dict[str, Any]] = None) -> Any:
        return MT5Client(settings=settings)

    def create_broker_adapter(self, settings: Dict[str, Any], **kwargs: Any) -> Optional[BrokerPort]:
        return create_broker_adapter_from_settings(settings, **kwargs)

    def get_adapter_class(self, kind: str) -> Any:
        mapping: dict[str, Any] = {
            "base": BrokerAdapter,
            "mt5_live": MT5LiveAdapter,
            "simulated": SimulatedBrokerAdapter,
            "remote": MT5RemoteGatewayAdapter,
            "ibkr": IBKRBrokerAdapter,
        }
        key = (kind or "base").strip().lower()
        if key not in mapping:
            raise KeyError(f"Unknown broker adapter kind: '{kind}'")
        return mapping[key]

    def get_heartbeat_manager(self, *args: Any, **kwargs: Any) -> Any:
        return HeartbeatManager(*args, **kwargs)

    def get_ea_watchdog(self, *args: Any, **kwargs: Any) -> Any:
        return EAWatchdog(*args, **kwargs)

    def get_idempotency_guard(self) -> Any:
        return get_idempotency_guard()

    def get_trade_audit_logger(self, *args: Any, **kwargs: Any) -> Any:
        return TradeAuditLogger(*args, **kwargs)

    def get_broker_time_resolver(self) -> Any:
        return BrokerTimeResolver

    def get_order_flow_adapter(self, *args: Any, **kwargs: Any) -> Any:
        return Mt5OrderFlowAdapter(*args, **kwargs)

    def get_rate_throttler(self, *args: Any, **kwargs: Any) -> Any:
        return RateThrottler(*args, **kwargs)

    def get_mt5_compat_status(self) -> Dict[str, Any]:
        return {
            "native_available": bool(mt5_compat.is_native_mt5_available()),
            "mt5linux_available": bool(mt5_compat.is_mt5linux_available()),
        }

    def ensure_mt5_module(self) -> Any:
        return mt5_compat.ensure_mt5_module()


__all__ = ["InfrastructureBrokerGatewayAdapter"]
