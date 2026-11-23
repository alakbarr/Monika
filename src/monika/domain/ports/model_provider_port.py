# ==============================================================================
# File: domain/ports/model_provider_port.py
# ==============================================================================

"""
Canonical Domain Port #5: Model Provider & LLM Client Gateway Port.

Defines strictly typed protocols and immutable DTOs for resolving `LlmPort` clients
by task role or explicit provider/model, querying model capabilities and available
runtime models, and executing structured JSON generation with repair fallback.
Pure JSON extraction helpers live in `monika.core.llm.json_parsing`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Protocol, runtime_checkable

from monika.domain.ports.llm import LlmPort


@dataclass(frozen=True)
class ModelCapabilitySpec:
    """Typed context window, output ceiling, and feature capabilities for a model."""

    provider: str
    model: str
    context_window: int
    max_output_tokens: int
    supports_tools: bool = True
    supports_thinking: bool = False
    supports_vision: bool = False


@dataclass(frozen=True)
class StructuredGenerationResult:
    """Typed result of structured JSON LLM generation with automatic validation/repair."""

    succeeded: bool
    parsed: Optional[dict[str, object]] = None
    raw_text: str = ""
    repaired: bool = False
    error: Optional[str] = None


@runtime_checkable
class ModelProviderGatewayPort(Protocol):
    """Canonical typed gateway for resolving LlmPort clients, capabilities, and structured generation."""

    def resolve_client_for_role(
        self,
        task_role: str,
        settings: Optional[Mapping[str, object]] = None,
    ) -> LlmPort:
        """Resolve configured LlmPort client for a logical task role."""
        ...

    def resolve_client_with_fallback(
        self,
        task_role: str,
        settings: Optional[Mapping[str, object]] = None,
    ) -> LlmPort:
        """Resolve task client with deterministic tier fallback."""
        ...

    def create_client(
        self,
        provider: str,
        model: str,
        settings: Optional[Mapping[str, object]] = None,
    ) -> LlmPort:
        """Instantiate an LlmPort client for an explicit provider and model."""
        ...

    def get_model_capabilities(self, model: str, *, provider: str = "") -> ModelCapabilitySpec:
        """Return typed capability limits for `model`."""
        ...

    def list_candidate_models(
        self,
        settings: Optional[Mapping[str, object]] = None,
        *,
        tier: Optional[str] = None,
    ) -> list[str]:
        """Return ordered runtime candidate model identifiers."""
        ...

    async def generate_structured_with_repair(
        self,
        task_role: str,
        prompt: str,
        *,
        system_prompt: str = "",
        required_fields: Optional[list[str]] = None,
        settings: Optional[Mapping[str, object]] = None,
    ) -> StructuredGenerationResult:
        """Invoke an LLM role client and return validated/repaired JSON structure."""
        ...

    def resolve_voice_client_and_keys(
        self,
        settings: Mapping[str, object],
    ) -> dict[str, object]:
        """Resolve voice transcription LLM client and provider API keys."""
        ...


__all__ = [
    "ModelCapabilitySpec",
    "ModelProviderGatewayPort",
    "StructuredGenerationResult",
]
