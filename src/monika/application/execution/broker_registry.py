# ==============================================================================
# File: execution/broker_registry.py
# ==============================================================================

"""
Broker Adapter & Plugin Registry.
Provides centralized registration, lifecycle management, and active broker resolution
for live MT5, simulation, remote gateways, and custom BrokerPlugin implementations.
"""

import logging
from typing import Any, Dict, List, Optional, Type, Union

logger = logging.getLogger("TradingAgent.BrokerRegistry")


class BrokerUnavailableError(RuntimeError):
    """Raised when a requested or active broker adapter cannot be resolved."""


class BrokerAdapterRegistry:
    """
    Central registry for broker execution adapters and pluggable broker implementations.
    """

    _adapters: Dict[str, Any] = {}
    _adapter_factories: Dict[str, Any] = {}
    _active_name: str = "simulated"

    @classmethod
    def register(cls, name: str, adapter_or_factory: Any) -> None:
        """Register a broker adapter instance or factory callable."""
        key = name.lower().strip()
        if callable(adapter_or_factory) and not hasattr(adapter_or_factory, "submit_order"):
            cls._adapter_factories[key] = adapter_or_factory
        else:
            cls._adapters[key] = adapter_or_factory
        logger.info(f"[BrokerAdapterRegistry] Registered adapter: {key}")

    @classmethod
    def get(cls, name: str, **kwargs) -> Optional[Any]:
        """Resolve a registered broker adapter, instantiating via factory if necessary."""
        key = name.lower().strip()
        if key in cls._adapters:
            return cls._adapters[key]
        if key in cls._adapter_factories:
            factory = cls._adapter_factories[key]
            instance = factory(**kwargs) if kwargs else factory()
            cls._adapters[key] = instance
            return instance
        return None

    @classmethod
    def set_active(cls, name: str) -> None:
        """Set the active broker adapter key."""
        key = name.lower().strip()
        cls._active_name = key
        logger.info(f"[BrokerAdapterRegistry] Active broker adapter set to: {key}")

    @classmethod
    def get_active(cls, **kwargs) -> Any:
        """Retrieve the currently active broker adapter, failing closed if unresolved."""
        adapter = cls.get(cls._active_name, **kwargs)
        if adapter is None:
            raise BrokerUnavailableError(
                f"Active broker '{cls._active_name}' could not be resolved; refusing silent simulated fallback."
            )
        return adapter

    @classmethod
    def list_registered(cls) -> List[str]:
        """List all registered adapter identifiers."""
        keys = set(cls._adapters.keys()) | set(cls._adapter_factories.keys())
        return sorted(list(keys))

    @classmethod
    def reset(cls) -> None:
        """Reset internal registries (primarily for testing)."""
        cls._adapters.clear()
        cls._adapter_factories.clear()
        cls._active_name = "simulated"


# Register standard built-in factories lazily
def _register_builtins():
    def _create_mt5(**kwargs):
        from monika.infrastructure.brokers.broker_adapter import MT5LiveAdapter

        return MT5LiveAdapter(**kwargs)

    def _create_simulated(**kwargs):
        from monika.infrastructure.brokers.broker_adapter import SimulatedBrokerAdapter

        return SimulatedBrokerAdapter(**kwargs)

    def _create_remote(**kwargs):
        from monika.infrastructure.brokers.broker_adapter import MT5RemoteGatewayAdapter

        return MT5RemoteGatewayAdapter(**kwargs)

    def _create_ibkr(**kwargs):
        from monika.infrastructure.brokers.ibkr_adapter import IBKRBrokerAdapter

        return IBKRBrokerAdapter(**kwargs)

    def _create_multi_account(**kwargs):
        from monika.application.execution.service.multi_account_adapter import MultiAccountBrokerAdapter

        master = kwargs.pop("master_adapter", None)
        if master is None:
            master = BrokerAdapterRegistry.get("mt5_live")
        if master is None:
            raise BrokerUnavailableError("Master broker adapter 'mt5_live' unavailable for multi_account")
        return MultiAccountBrokerAdapter(master_adapter=master, **kwargs)

    BrokerAdapterRegistry.register("mt5_live", _create_mt5)
    BrokerAdapterRegistry.register("mt5", _create_mt5)
    BrokerAdapterRegistry.register("simulated", _create_simulated)
    BrokerAdapterRegistry.register("paper", _create_simulated)
    BrokerAdapterRegistry.register("remote_gateway", _create_remote)
    BrokerAdapterRegistry.register("ibkr", _create_ibkr)
    BrokerAdapterRegistry.register("interactive_brokers", _create_ibkr)
    BrokerAdapterRegistry.register("multi_account", _create_multi_account)
    BrokerAdapterRegistry.register("copier", _create_multi_account)


_register_builtins()


def get_broker(name: str = "mt5", **kwargs: Any) -> Optional[Any]:
    """Retrieve or instantiate a registered broker adapter by name."""
    return BrokerAdapterRegistry.get(name, **kwargs)


def get_active_broker(**kwargs: Any) -> Optional[Any]:
    """Retrieve the currently active broker adapter."""
    return BrokerAdapterRegistry.get_active(**kwargs)


__all__ = [
    "BrokerAdapterRegistry",
    "BrokerUnavailableError",
    "get_broker",
    "get_active_broker",
]
