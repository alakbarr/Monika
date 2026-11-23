"""Unit tests for model capabilities and structured output fallback (Phase 6)."""

import pytest
from pydantic import BaseModel, Field
from unittest.mock import AsyncMock, MagicMock

from monika.infrastructure.providers.capabilities import (
    ModelCapabilities,
    get_model_capabilities as get_capabilities,
)


class SampleDecision(BaseModel):
    bias: str = Field(description="Market bias")
    confidence: float = Field(description="Confidence score 0 to 1")


def test_model_capabilities_lookup():
    claude_caps = get_capabilities("claude-3-5-sonnet-20241022")
    assert claude_caps.prompt_cache_strategy == "anthropic_system_and_3"
    assert claude_caps.context_window == 200000

    gemini_caps = get_capabilities("gemini-2.5-flash")
    assert gemini_caps.prompt_cache_strategy == "gemini_context"
    assert gemini_caps.supports_tool_choice is True

    deepseek_caps = get_capabilities("deepseek-reasoner")
    assert deepseek_caps.requires_reasoning_roundtrip is True
    assert deepseek_caps.supports_tool_choice is False

    unknown_caps = get_capabilities("unknown-future-model")
    assert isinstance(unknown_caps, ModelCapabilities)
    assert unknown_caps.prompt_cache_strategy == "none"
