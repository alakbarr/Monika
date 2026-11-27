# ==============================================================================
# File: tests/analysis/test_provider_registry.py
# ==============================================================================

import pytest
from unittest.mock import MagicMock
from monika.infrastructure.providers.provider_registry import ProviderRegistry, LLMProviderPlugin
from monika.application.plugins.engine.contract import PluginCategory, PluginMetadata


def test_provider_registry_builtins():
    providers = ProviderRegistry.list_providers()
    assert "anthropic" in providers
    assert "gemini" in providers
    assert "openai" in providers
    assert "deepseek" in providers
    assert "ollama" in providers
    assert "groq" in providers
    assert "openrouter" in providers
    assert "typesafe" in providers
    assert "openai_compatible" in providers


def test_provider_registry_custom_plugin():
    class CustomProviderPlugin(LLMProviderPlugin):
        metadata = PluginMetadata(
            id="custom-llm",
            name="Custom LLM Plugin",
            version="1.0.0",
            category=PluginCategory.LLM_PROVIDER,
        )

        def create_client(self, model_name, settings, role_config, task_role="default", **kwargs):
            mock_client = MagicMock()
            mock_client.model = model_name
            mock_client.role = task_role
            return mock_client

    plugin = CustomProviderPlugin()
    assert plugin.metadata.category == PluginCategory.LLM_PROVIDER

    ProviderRegistry.register("custom-llm", plugin)
    client = ProviderRegistry.create_client(
        provider_name="custom-llm",
        model_name="custom-model-v1",
        settings={},
        role_config={},
        task_role="test_role",
    )
    assert client is not None
    assert client.model == "custom-model-v1"
    assert client.role == "test_role"


def test_provider_registry_unknown_returns_none():
    client = ProviderRegistry.create_client(
        provider_name="non_existent_provider_xyz",
        model_name="foo",
        settings={},
        role_config={},
    )
    assert client is None


def test_provider_registry_gemini_specialized_subclasses():
    from monika.infrastructure.providers.gemini.client import GeminiProvider
    from monika.infrastructure.providers.gemini.decision_provider import GeminiDecisionProvider
    from monika.infrastructure.providers.gemini.interactions_provider import GeminiInteractionsProvider

    dec = ProviderRegistry.create_client(
        provider_name="gemini",
        model_name="gemini-decision-1",
        settings={},
        role_config={"confidence_threshold": 0.85},
        task_role="decision_news_realtime",
    )
    assert isinstance(dec, GeminiDecisionProvider)
    assert isinstance(dec, GeminiProvider)
    assert dec.confidence_threshold == pytest.approx(0.85)
    assert dec.supports_native_decisions is True

    dec_kwarg = ProviderRegistry.create_client(
        provider_name="gemini",
        model_name="gemini-decision-1",
        settings={},
        role_config={"confidence_threshold": 0.85},
        task_role="decision_news_realtime",
        confidence_threshold=0.91,
    )
    assert isinstance(dec_kwarg, GeminiDecisionProvider)
    assert dec_kwarg.confidence_threshold == pytest.approx(0.91)

    inter = ProviderRegistry.create_client(
        provider_name="gemini",
        model_name="antigravity-preview-latest",
        settings={},
        role_config={"per_model_timeout_seconds": 300.0},
        task_role="strategy_discovery",
    )
    assert isinstance(inter, GeminiInteractionsProvider)
    assert isinstance(inter, GeminiProvider)
    assert inter.default_timeout_sec == pytest.approx(300.0)
    assert inter.supports_non_streaming is False

    std = ProviderRegistry.create_client(
        provider_name="gemini",
        model_name="gemini-3.8-flash",
        settings={},
        role_config={},
        task_role="debate_judge",
    )
    assert type(std) is GeminiProvider
    assert not hasattr(std, "decide")
