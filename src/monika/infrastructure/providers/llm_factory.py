"""
LLM Factory: Satu pintu masuk untuk membuat klien LLM.
Facade delegating resolution and instantiation to `monika.infrastructure.providers.factory`.
"""

import logging

from monika.infrastructure.llm.rate_limiting.streaming import StreamSafetyTimeoutError, StreamTimeoutError
from monika.infrastructure.providers.base_provider import BaseLLMClient, MockBlock, MockResponse
from monika.infrastructure.providers.factory import (
    KNOWN_PROVIDER_PREFIXES,
    ROLE_ALIASES,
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

logger = logging.getLogger("TradingAgent.LLMFactory")

__all__ = [
    "BaseLLMClient",
    "EndpointBlackhole",
    "FallbackClientWrapper",
    "HOT_PATH_ROLES",
    "KNOWN_PROVIDER_PREFIXES",
    "LLMFactory",
    "MockBlock",
    "MockResponse",
    "ProviderCircuitBreaker",
    "ROLE_ALIASES",
    "StreamSafetyTimeoutError",
    "StreamTimeoutError",
    "_UNSUPPORTED_SCHEMA_ROUTES",
    "_safe_clone",
    "create_client",
    "get_client_for_task",
    "logger",
    "resolve_task_client_or_fallback",
]
