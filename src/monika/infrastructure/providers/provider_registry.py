# ==============================================================================
# File: analysis/providers/provider_registry.py
# ==============================================================================

"""
Pluggable LLM Provider Registry & Plugin Specification (Phase 3b).
Decouples LLM client creation from hardcoded if/elif chains into dynamic provider plugins.
"""

import logging
import os
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional

from monika.application.plugins.engine.contract import PluginCategory, PluginMetadata, TradingPlugin

logger = logging.getLogger("TradingAgent.ProviderRegistry")


class LLMProviderPlugin(TradingPlugin, ABC):
    """
    Base contract for all LLM Provider Plugins in Monika.
    Allows external plugins to introduce custom LLM backends (e.g. Bedrock, Mistral, Vertex).
    """

    metadata: PluginMetadata

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if hasattr(self, "metadata"):
            self.metadata.category = PluginCategory.LLM_PROVIDER

    @abstractmethod
    def create_client(
        self, model_name: str, settings: dict, role_config: dict, task_role: str = "default", **kwargs
    ) -> Any:
        """Create and configure a provider client instance."""
        pass


class ProviderRegistry:
    """
    Central registry for LLM providers and provider plugins.
    Replaces monolithic if/elif cascades in LLMFactory with dynamic resolution.
    """

    _providers: Dict[str, Any] = {}

    @classmethod
    def register(cls, name: str, provider_or_factory: Any) -> None:
        """Register an LLM provider plugin or factory callable."""
        key = name.lower().strip()
        cls._providers[key] = provider_or_factory
        logger.info(f"[ProviderRegistry] Registered LLM provider: {key}")

    @classmethod
    def get(cls, name: str) -> Optional[Any]:
        """Get registered provider by name."""
        return cls._providers.get(name.lower().strip())

    @classmethod
    def list_providers(cls) -> List[str]:
        """List all registered provider keys."""
        return sorted(list(cls._providers.keys()))

    @classmethod
    def create_client(
        cls,
        provider_name: str,
        model_name: str,
        settings: dict,
        role_config: dict,
        task_role: str = "default",
        **kwargs,
    ) -> Optional[Any]:
        """
        Dynamically instantiate an LLM client through the registered provider.
        """
        key = provider_name.lower().strip()
        provider = cls.get(key)
        if not provider:
            logger.error(f"[ProviderRegistry] Provider '{provider_name}' not implemented or registered.")
            return None

        # If it's an LLMProviderPlugin instance
        if hasattr(provider, "create_client"):
            return provider.create_client(
                model_name=model_name, settings=settings, role_config=role_config, task_role=task_role, **kwargs
            )
        # If it's a factory callable
        if callable(provider):
            return provider(
                model_name=model_name, settings=settings, role_config=role_config, task_role=task_role, **kwargs
            )

        logger.error(f"[ProviderRegistry] Registered provider for '{key}' is neither a plugin nor callable.")
        return None

    @classmethod
    def reset(cls) -> None:
        """Clear all registered providers (primarily for unit tests)."""
        cls._providers.clear()
        _register_builtins()


def _register_builtins():
    """Register Monika's built-in LLM providers."""

    def _create_anthropic(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.anthropic_provider import AnthropicProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return AnthropicProvider(
            model_name, max_tokens, max_tool_turns, thinking_level, settings, temperature, role=task_role, **key_kwargs
        )

    def _create_gemini(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.gemini_provider import GeminiProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        pooled_key = kwargs.get("api_key")
        gemini_tier = kwargs.get("gemini_tier") or role_config.get("gemini_tier") or role_config.get("tier")
        key_kwargs = {"gemini_tier": gemini_tier} if gemini_tier else {}
        if pooled_key:
            key_kwargs["api_key"] = pooled_key
        client = GeminiProvider(
            model_name, max_tokens, max_tool_turns, thinking_level, settings, temperature, role=task_role, **key_kwargs
        )
        if pooled_key and hasattr(client, "api_key"):
            setattr(client, "api_key", pooled_key)
        return client

    def _create_openai(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.openai_provider import OpenAIProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return OpenAIProvider(
            model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            role=task_role,
            **key_kwargs,
        )

    def _create_deepseek(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.deepseek_provider import DeepSeekProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return DeepSeekProvider(
            model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            role=task_role,
            **key_kwargs,
        )

    def _create_ollama(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.ollama_provider import OllamaProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        thinking_level = kwargs.get("thinking_level", "none")
        return OllamaProvider(
            model_name,
            settings,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            role=task_role,
        )

    def _create_groq(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.groq_provider import GroqProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return GroqProvider(
            model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            role=task_role,
            **key_kwargs,
        )

    def _create_openrouter(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.openrouter_provider import OpenRouterProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return OpenRouterProvider(
            model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            role=task_role,
            **key_kwargs,
        )

    def _create_typesafe(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.typesafe_provider import TypeSafeProvider

        provider_config = kwargs.get("provider_config", {})
        m_lower = model_name.lower()
        is_openrouter = (
            model_name.startswith("openrouter/")
            or any(k in m_lower for k in ("kev", "liquid", "luna", "mercury"))
            or (model_name.startswith("typesafe/") and "openrouter" in m_lower)
            or provider_config.get("use_openrouter", False)
        )
        if is_openrouter:
            default_base = "https://openrouter.ai/api"
            default_key = os.getenv("OPENROUTER_API_KEY")
            clean_model = model_name.replace("openrouter/", "")
            if clean_model.lower() in ("kev", "kev-4b"):
                clean_model = "jaredpalmer/kev-4b"
            elif clean_model.lower() in ("liquid-d1", "lfm-7b-d1", "liquid/lfm-7b-d1"):
                clean_model = "liquid/lfm-7b-d1"
            elif clean_model.lower() in (
                "luna-decision",
                "luna/decision",
                "gpt-6-luna-decisions",
                "openai/gpt-6-luna-decisions",
            ):
                clean_model = "openai/gpt-6-luna-decisions"
            elif clean_model.lower() in ("mercury-decide", "mercury/decide"):
                clean_model = "mercury/decide"
        else:
            default_base = "https://api.typesafe.ai"
            default_key = os.getenv("TYPESAFE_API_KEY")
            clean_model = model_name

        base_url = provider_config.get("base_url") or default_base
        confidence_thresh = float(role_config.get("confidence_threshold", 0.70))
        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        resolved_key = kwargs.get("api_key") or default_key
        key_kwargs = {"api_key": resolved_key} if resolved_key else {}
        return TypeSafeProvider(
            model=clean_model,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level="none",
            settings=settings,
            temperature=temperature,
            base_url=base_url,
            confidence_threshold=confidence_thresh,
            role=task_role,
            **key_kwargs,
        )

    def _create_openai_compatible(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.openai_provider import OpenAIProvider

        provider_config = kwargs.get("provider_config", {})
        base_url = provider_config.get("base_url", "http://localhost:8000/v1")
        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return OpenAIProvider(
            model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            base_url=base_url,
            role=task_role,
            **key_kwargs,
        )

    def _create_9router(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.nine_router_provider import NineRouterProvider

        provider_config = kwargs.get("provider_config", {})
        base_url = provider_config.get("base_url") or kwargs.get("base_url")
        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return NineRouterProvider(
            model=model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            base_url=base_url,
            role=task_role,
            **key_kwargs,
        )

    def _create_zai(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.zai_provider import ZAIProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        provider_config = kwargs.get("provider_config", {})
        base_url = provider_config.get("base_url") or kwargs.get("base_url")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return ZAIProvider(
            model=model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            base_url=base_url,
            role=task_role,
            **key_kwargs,
        )

    def _create_codex(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.codex_provider import CodexProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        provider_config = kwargs.get("provider_config", {})
        base_url = provider_config.get("base_url") or kwargs.get("base_url")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return CodexProvider(
            model=model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            base_url=base_url,
            role=task_role,
            **key_kwargs,
        )

    def _create_antigravity(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.auth.antigravity_bridge import (
            DEFAULT_ANTIGRAVITY_PROXY_URL,
            check_antigravity_bridge_health,
            resolve_antigravity_access_token,
        )
        from monika.infrastructure.providers.gemini_provider import GeminiProvider
        from monika.infrastructure.providers.openai_provider import OpenAIProvider

        provider_config = kwargs.get("provider_config", {})
        base_url = provider_config.get("base_url") or kwargs.get("base_url") or DEFAULT_ANTIGRAVITY_PROXY_URL
        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")

        # 1. Healthy proxy (local or remote) -> use OpenAIProvider directly
        is_local_bridge = "127.0.0.1" in base_url or "localhost" in base_url
        if check_antigravity_bridge_health(base_url).get("healthy"):
            return OpenAIProvider(
                model=model_name,
                max_tokens=max_tokens,
                max_tool_turns=max_tool_turns,
                thinking_level=thinking_level,
                settings=settings,
                temperature=temperature,
                role=task_role,
                api_key="antigravity_local_token",
                provider_name="antigravity",
                base_url=base_url,
            )

        # 2. Try auto-spawning local Antigravity Bridge proxy in a separate terminal if offline
        from monika.infrastructure.auth.antigravity_bridge import ensure_antigravity_bridge_running

        if is_local_bridge and ensure_antigravity_bridge_running(base_url):
            return OpenAIProvider(
                model=model_name,
                max_tokens=max_tokens,
                max_tool_turns=max_tool_turns,
                thinking_level=thinking_level,
                settings=settings,
                temperature=temperature,
                role=task_role,
                api_key="antigravity_local_token",
                provider_name="antigravity",
                base_url=base_url,
            )

        # If remote custom_base was explicitly supplied and not local, return OpenAIProvider
        custom_base = provider_config.get("base_url") or kwargs.get("base_url")
        if custom_base and not is_local_bridge:
            return OpenAIProvider(
                model=model_name,
                max_tokens=max_tokens,
                max_tool_turns=max_tool_turns,
                thinking_level=thinking_level,
                settings=settings,
                temperature=temperature,
                role=task_role,
                api_key="antigravity_local_token",
                provider_name="antigravity",
                base_url=base_url,
            )

        # 3. Native Google OAuth PKCE token available -> route directly to GeminiProvider without local proxy
        oauth_token = resolve_antigravity_access_token()
        if oauth_token:
            return GeminiProvider(
                model=model_name,
                max_tokens=max_tokens,
                max_tool_turns=max_tool_turns,
                thinking_level=thinking_level,
                settings=settings,
                temperature=temperature,
                api_key=oauth_token,
            )

        # 4. Fallback to default local proxy
        return OpenAIProvider(
            model=model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            role=task_role,
            api_key="antigravity_local_token",
            provider_name="antigravity",
            base_url=base_url,
        )

    def _create_opencode(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.opencode_provider import OpenCodeProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        provider_config = kwargs.get("provider_config", {})
        base_url = provider_config.get("base_url") or kwargs.get("base_url")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return OpenCodeProvider(
            model=model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            base_url=base_url,
            role=task_role,
            **key_kwargs,
        )

    def _create_claude_agent(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.claude_agent_provider import ClaudeAgentProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        provider_config = kwargs.get("provider_config", {})
        cli_path = provider_config.get("cli_path") or kwargs.get("cli_path")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return ClaudeAgentProvider(
            model=model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            cli_path=cli_path,
            role=task_role,
            **key_kwargs,
        )

    ProviderRegistry.register("anthropic", _create_anthropic)
    ProviderRegistry.register("gemini", _create_gemini)
    ProviderRegistry.register("openai", _create_openai)
    ProviderRegistry.register("deepseek", _create_deepseek)
    ProviderRegistry.register("ollama", _create_ollama)
    ProviderRegistry.register("groq", _create_groq)
    ProviderRegistry.register("openrouter", _create_openrouter)
    ProviderRegistry.register("typesafe", _create_typesafe)
    ProviderRegistry.register("openai_compatible", _create_openai_compatible)
    ProviderRegistry.register("9router", _create_9router)
    ProviderRegistry.register("ninerouter", _create_9router)
    ProviderRegistry.register("nine_router", _create_9router)
    ProviderRegistry.register("zai", _create_zai)
    ProviderRegistry.register("glm", _create_zai)
    ProviderRegistry.register("z-ai", _create_zai)
    ProviderRegistry.register("z.ai", _create_zai)
    ProviderRegistry.register("codex", _create_codex)
    ProviderRegistry.register("antigravity", _create_antigravity)
    ProviderRegistry.register("agy", _create_antigravity)
    ProviderRegistry.register("opencode", _create_opencode)
    ProviderRegistry.register("opencode_go", _create_opencode)
    ProviderRegistry.register("opencode-go", _create_opencode)
    ProviderRegistry.register("claude_agent", _create_claude_agent)
    ProviderRegistry.register("claude-agent", _create_claude_agent)
    ProviderRegistry.register("ca", _create_claude_agent)


_register_builtins()
