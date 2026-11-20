"""Backwards-compatible facade for modularized GeminiProvider."""

from __future__ import annotations

from monika.core.security.log_redactor import mask_credential
from monika.infrastructure.database.db import get_session
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
    GeminiRateLimiter,
    canonical_gemini_model_name,
    seconds_until_midnight_pt,
)
from monika.infrastructure.llm.rate_limiting.http_retry import (
    APIStatusError,
    RateLimitError,
    fetch_with_retry,
    format_api_error_summary,
)
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamConfig,
    StreamResult,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
    streaming_request,
)
from monika.infrastructure.providers.gemini.auth_cooldown import logger
from monika.infrastructure.providers.gemini.client import GeminiProvider
from monika.infrastructure.providers.gemini_protocol import (
    GEMINI_MODEL_ALIASES,
    GEMINI_THINKING_LEVEL_MAP,
    _check_gemini_block,
    _gemini_stream_parser,
    _sanitize_schema_for_gemini,
)

__all__ = [
    "APIStatusError",
    "GEMINI_MODEL_ALIASES",
    "GEMINI_THINKING_LEVEL_MAP",
    "GeminiProvider",
    "GeminiRateLimiter",
    "RateLimitError",
    "StreamConfig",
    "StreamResult",
    "StreamSafetyTimeoutError",
    "StreamTimeoutError",
    "_check_gemini_block",
    "_gemini_stream_parser",
    "_sanitize_schema_for_gemini",
    "canonical_gemini_model_name",
    "fetch_with_retry",
    "format_api_error_summary",
    "get_session",
    "logger",
    "mask_credential",
    "seconds_until_midnight_pt",
    "streaming_request",
]
