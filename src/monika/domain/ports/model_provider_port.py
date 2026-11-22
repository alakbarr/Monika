# ==============================================================================
# File: domain/ports/model_provider_port.py
# ==============================================================================

"""
Canonical Domain Port #5: Model Provider & LLM Client Gateway Port.

Unifies LlmPort, provider client creation, task-role routing, failover, model
capabilities, runtime model registry, and structured JSON repair.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Protocol, runtime_checkable


@runtime_checkable
class ModelProviderGatewayPort(Protocol):
    """Canonical gateway for LLM provider resolution, routing, capabilities, and failover."""

    def create_client(self, *args: Any, **kwargs: Any) -> Any:
        """Instantiate an LLM client for a specific provider/model."""
        ...

    def get_client_for_task(self, task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
        """Resolve configured LLM client for a logical task role."""
        ...

    def resolve_task_client_or_fallback(
        self, task_role: str, settings: Optional[Dict[str, Any]] = None, **kwargs: Any
    ) -> Any:
        """Resolve task client with deterministic tier fallback."""
        ...

    def get_base_client_class(self) -> Any:
        """Return BaseLLMClient base class (for agent harness factory registration or type checks)."""
        ...

    def get_provider_class(self, provider_name: str) -> Any:
        """Return concrete provider class by canonical name ('anthropic', 'gemini', 'openai', 'openrouter', etc.)."""
        ...

    def get_capabilities_facade(self) -> Any:
        """Return model capabilities/headroom helper facade."""
        ...

    def get_runtime_model_registry(self) -> Any:
        """Return runtime model registry facade."""
        ...

    def get_structured_fallback(self) -> Any:
        """Return structured JSON fallback & repair facade."""
        ...

    def extract_and_parse_json(self, text: str) -> Any:
        """Extract and parse JSON payload from LLM output text."""
        ...


_MODEL_PROVIDER_PORT: Optional[ModelProviderGatewayPort] = None


def register_model_provider_port(port: ModelProviderGatewayPort) -> None:
    """Register the canonical ModelProviderGatewayPort from bootstrap."""
    global _MODEL_PROVIDER_PORT
    _MODEL_PROVIDER_PORT = port


def get_model_provider_port() -> ModelProviderGatewayPort:
    """Return the registered ModelProviderGatewayPort (fail-closed if unregistered)."""
    if _MODEL_PROVIDER_PORT is None:
        raise RuntimeError("ModelProviderGatewayPort is not registered in domain.ports.model_provider_port")
    return _MODEL_PROVIDER_PORT


__all__ = [
    "ModelProviderGatewayPort",
    "register_model_provider_port",
    "get_model_provider_port",
]
