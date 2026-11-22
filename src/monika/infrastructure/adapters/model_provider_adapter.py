# ==============================================================================
# File: infrastructure/adapters/model_provider_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #5 (ModelProviderGatewayPort)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.infrastructure.providers import capabilities, runtime_model_registry, structured_fallback
from monika.infrastructure.providers.base_provider import BaseLLMClient, extract_and_parse_json
from monika.infrastructure.providers.llm_factory import (
    create_client,
    get_client_for_task,
    resolve_task_client_or_fallback,
)


class InfrastructureModelProviderAdapter(ModelProviderGatewayPort):
    """Concrete ModelProviderGatewayPort bridging LLM factory, providers, and structured repair."""

    def create_client(self, *args: Any, **kwargs: Any) -> Any:
        return create_client(*args, **kwargs)

    def get_client_for_task(self, task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
        return get_client_for_task(task_role, settings)

    def resolve_task_client_or_fallback(
        self, task_role: str, settings: Optional[Dict[str, Any]] = None, **kwargs: Any
    ) -> Any:
        return resolve_task_client_or_fallback(task_role, settings, **kwargs)

    def get_base_client_class(self) -> Any:
        return BaseLLMClient

    def get_provider_class(self, provider_name: str) -> Any:
        name = (provider_name or "").strip().lower()
        if name == "anthropic":
            from monika.infrastructure.providers.anthropic_provider import AnthropicProvider

            return AnthropicProvider
        if name == "gemini":
            from monika.infrastructure.providers.gemini_provider import GeminiProvider

            return GeminiProvider
        if name == "openai":
            from monika.infrastructure.providers.openai_provider import OpenAIProvider

            return OpenAIProvider
        if name == "openrouter":
            from monika.infrastructure.providers.openrouter_provider import OpenRouterProvider

            return OpenRouterProvider
        if name == "deepseek":
            from monika.infrastructure.providers.deepseek_provider import DeepSeekProvider

            return DeepSeekProvider
        if name == "groq":
            from monika.infrastructure.providers.groq_provider import GroqProvider

            return GroqProvider
        if name == "ollama":
            from monika.infrastructure.providers.ollama_provider import OllamaProvider

            return OllamaProvider
        raise KeyError(f"Unknown LLM provider: '{provider_name}'")

    def get_capabilities_facade(self) -> Any:
        return capabilities

    def get_runtime_model_registry(self) -> Any:
        return runtime_model_registry

    def get_structured_fallback(self) -> Any:
        return structured_fallback

    def extract_and_parse_json(self, text: str) -> Any:
        return extract_and_parse_json(text)


__all__ = ["InfrastructureModelProviderAdapter"]
