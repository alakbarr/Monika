"""Modular LLMFactory package."""

from monika.infrastructure.providers.factory.factory import (
    EndpointBlackhole,
    FallbackClientWrapper,
    HOT_PATH_ROLES,
    LLMFactory,
    ProviderCircuitBreaker,
    _UNSUPPORTED_SCHEMA_ROUTES,
    _safe_clone,
    create_client,
    get_client_for_task,
    resolve_task_client_or_fallback,
)
from monika.infrastructure.providers.factory.provider_resolver import (
    KNOWN_PROVIDER_PREFIXES,
    ROLE_ALIASES,
)

__all__ = [
    "EndpointBlackhole",
    "FallbackClientWrapper",
    "HOT_PATH_ROLES",
    "KNOWN_PROVIDER_PREFIXES",
    "LLMFactory",
    "ProviderCircuitBreaker",
    "ROLE_ALIASES",
    "_UNSUPPORTED_SCHEMA_ROUTES",
    "_safe_clone",
    "create_client",
    "get_client_for_task",
    "resolve_task_client_or_fallback",
]
