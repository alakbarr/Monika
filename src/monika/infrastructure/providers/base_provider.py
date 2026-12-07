"""
Base LLM Client — interface abstrak yang WAJIB diimplementasikan oleh setiap provider.
Facade delegating base contracts, call preparation, JSON parsing, and telemetry to
`monika.infrastructure.providers.base`.
"""

from monika.core.primitives import _flatten_system_prompt
from monika.infrastructure.providers.base import (
    BaseLLMClient,
    MockBlock,
    MockResponse,
    PreparedCall,
    TokenFlushWorkerRuntime,
    _drain_queue_to_db,
    _flush_token_usage_worker,
    _get_token_usage_queue,
    extract_and_parse_json,
    extract_retry_after,
    prepare_provider_call,
    resolve_catalog_api_key,
    resolve_catalog_model_spec,
    resolve_catalog_wire_model,
    resolve_provider_runtime_config,
    resolve_provider_stream_config,
    resolve_streaming_enabled,
    schedule_async_client_close,
)
from monika.infrastructure.providers.capabilities import resolve_effective_max_tokens

__all__ = [
    "BaseLLMClient",
    "MockBlock",
    "MockResponse",
    "PreparedCall",
    "TokenFlushWorkerRuntime",
    "_drain_queue_to_db",
    "_flatten_system_prompt",
    "_flush_token_usage_worker",
    "_get_token_usage_queue",
    "extract_and_parse_json",
    "extract_retry_after",
    "prepare_provider_call",
    "resolve_catalog_api_key",
    "resolve_catalog_model_spec",
    "resolve_catalog_wire_model",
    "resolve_effective_max_tokens",
    "resolve_provider_runtime_config",
    "resolve_provider_stream_config",
    "resolve_streaming_enabled",
    "schedule_async_client_close",
]
