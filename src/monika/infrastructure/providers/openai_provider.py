"""Backwards-compatible facade for modularized OpenAI provider."""

from __future__ import annotations

from monika.infrastructure.providers.openai.client import OpenAIProvider
from monika.infrastructure.providers.openai.stream_recovery import (
    OPENAI_DIRECT_MODEL_ALIASES,
    _BLOCKED_METADATA_HOSTS,
    logger,
    validate_provider_base_url,
)
from monika.infrastructure.providers.openai_protocol import (
    _canonicalize_schema,
    _extract_message_text,
    make_openai_strict_schema,
    sanitize_tool_parameters_schema,
)

__all__ = [
    "OPENAI_DIRECT_MODEL_ALIASES",
    "OpenAIProvider",
    "_BLOCKED_METADATA_HOSTS",
    "_canonicalize_schema",
    "_extract_message_text",
    "logger",
    "make_openai_strict_schema",
    "sanitize_tool_parameters_schema",
    "validate_provider_base_url",
]
