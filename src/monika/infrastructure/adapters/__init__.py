# ==============================================================================
# File: infrastructure/adapters/__init__.py
# ==============================================================================

"""Concrete Infrastructure Adapters implementing the 8 Canonical Domain Ports (PEP 562 lazy)."""

from __future__ import annotations

import importlib
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "DurableGraphCheckpointAdapter": (
        "monika.infrastructure.adapters.auth_mcp_adapter",
        "DurableGraphCheckpointAdapter",
    ),
    "FileAlphaCatalogAdapter": ("monika.infrastructure.adapters.auth_mcp_adapter", "FileAlphaCatalogAdapter"),
    "InfrastructureAuthMcpAdapter": ("monika.infrastructure.adapters.auth_mcp_adapter", "InfrastructureAuthMcpAdapter"),
    "InfrastructureBrokerClockAdapter": (
        "monika.infrastructure.adapters.broker_gateway_adapter",
        "InfrastructureBrokerClockAdapter",
    ),
    "InfrastructureBrokerGatewayAdapter": (
        "monika.infrastructure.adapters.broker_gateway_adapter",
        "InfrastructureBrokerGatewayAdapter",
    ),
    "InfrastructureBrokerHealthAdapter": (
        "monika.infrastructure.adapters.broker_gateway_adapter",
        "InfrastructureBrokerHealthAdapter",
    ),
    "InfrastructureOrderFlowAdapter": (
        "monika.infrastructure.adapters.broker_gateway_adapter",
        "InfrastructureOrderFlowAdapter",
    ),
    "InfrastructureOrderIdempotencyAdapter": (
        "monika.infrastructure.adapters.broker_gateway_adapter",
        "InfrastructureOrderIdempotencyAdapter",
    ),
    "InfrastructureOrderRateThrottlerAdapter": (
        "monika.infrastructure.adapters.broker_gateway_adapter",
        "InfrastructureOrderRateThrottlerAdapter",
    ),
    "InfrastructureLlmRuntimeAdapter": (
        "monika.infrastructure.adapters.llm_runtime_adapter",
        "InfrastructureLlmRuntimeAdapter",
    ),
    "InfrastructureMarketDataFeedAdapter": (
        "monika.infrastructure.adapters.market_data_feed_adapter",
        "InfrastructureMarketDataFeedAdapter",
    ),
    "InfrastructureModelDiscoveryAdapter": (
        "monika.infrastructure.adapters.model_discovery_adapter",
        "InfrastructureModelDiscoveryAdapter",
    ),
    "InfrastructureModelProviderAdapter": (
        "monika.infrastructure.adapters.model_provider_adapter",
        "InfrastructureModelProviderAdapter",
    ),
    "InfrastructureNotificationAdapter": (
        "monika.infrastructure.adapters.notification_adapter",
        "InfrastructureNotificationAdapter",
    ),
    "SqlAlchemyCostTrackingAdapter": (
        "monika.infrastructure.adapters.persistence_adapter",
        "SqlAlchemyCostTrackingAdapter",
    ),
    "SqlAlchemyDatabaseMaintenanceAdapter": (
        "monika.infrastructure.adapters.persistence_adapter",
        "SqlAlchemyDatabaseMaintenanceAdapter",
    ),
    "SqlAlchemyEventStoreAdapter": (
        "monika.infrastructure.adapters.persistence_adapter",
        "SqlAlchemyEventStoreAdapter",
    ),
    "SqlAlchemyPersistenceAdapter": (
        "monika.infrastructure.adapters.persistence_adapter",
        "SqlAlchemyPersistenceAdapter",
    ),
    "SqlAlchemyUnitOfWorkFactory": (
        "monika.infrastructure.adapters.persistence_adapter",
        "SqlAlchemyUnitOfWorkFactory",
    ),
    "InfrastructureRuntimeIntrospectionAdapter": (
        "monika.infrastructure.adapters.runtime_introspection_adapter",
        "InfrastructureRuntimeIntrospectionAdapter",
    ),
    "InfrastructureSandboxStorageAdapter": (
        "monika.infrastructure.adapters.sandbox_storage_adapter",
        "InfrastructureSandboxStorageAdapter",
    ),
}

__all__ = [
    "DurableGraphCheckpointAdapter",
    "FileAlphaCatalogAdapter",
    "InfrastructureAuthMcpAdapter",
    "InfrastructureBrokerClockAdapter",
    "InfrastructureBrokerGatewayAdapter",
    "InfrastructureBrokerHealthAdapter",
    "InfrastructureLlmRuntimeAdapter",
    "InfrastructureMarketDataFeedAdapter",
    "InfrastructureModelDiscoveryAdapter",
    "InfrastructureModelProviderAdapter",
    "InfrastructureNotificationAdapter",
    "InfrastructureOrderFlowAdapter",
    "InfrastructureOrderIdempotencyAdapter",
    "InfrastructureOrderRateThrottlerAdapter",
    "InfrastructureRuntimeIntrospectionAdapter",
    "InfrastructureSandboxStorageAdapter",
    "SqlAlchemyCostTrackingAdapter",
    "SqlAlchemyDatabaseMaintenanceAdapter",
    "SqlAlchemyEventStoreAdapter",
    "SqlAlchemyPersistenceAdapter",
    "SqlAlchemyUnitOfWorkFactory",
]


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    value = getattr(importlib.import_module(mod_name), attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
