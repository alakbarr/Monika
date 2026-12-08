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

from monika.core.contracts.plugin import PluginCategory, PluginMetadata, TradingPlugin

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
        from monika.core.config.antigravity_spec import is_antigravity_provider, parse_antigravity_provider_spec

        key = provider_name.lower().strip()
        call_kwargs = dict(kwargs)
        if is_antigravity_provider(key):
            _, profile_id = parse_antigravity_provider_spec(key)
            key = "antigravity"
            call_kwargs.setdefault("profile_id", profile_id or "default")
        provider = cls.get(key)
        if not provider:
            from monika.core.models.store import ModelCatalogStore

            snap = ModelCatalogStore.get_instance().get_snapshot()
            pspec = snap.provider_index.get(key)
            if pspec is not None:
                proto = str(kwargs.get("wire_protocol") or pspec.protocol or "openai_chat")
                if proto in ("openai_chat", "openai_responses"):
                    from monika.infrastructure.providers.openai_provider import OpenAIProvider

                    prov_cfg = dict(call_kwargs.get("provider_config") or {})
                    resolved_base = prov_cfg.get("base_url") or call_kwargs.get("base_url") or pspec.base_url
                    resolved_headers = (
                        call_kwargs.get("default_headers") or prov_cfg.get("default_headers") or pspec.default_headers
                    )
                    raw_key = call_kwargs.get("api_key")
                    if not raw_key and pspec.auth_mode == "none":
                        raw_key = "none"
                    return OpenAIProvider(
                        model_name,
                        max_tokens=role_config.get("max_tokens", 8192),
                        max_tool_turns=role_config.get("max_tool_turns", 15),
                        thinking_level=call_kwargs.get("thinking_level", "none"),
                        settings=settings,
                        temperature=float(role_config.get("temperature", 0.0)),
                        base_url=resolved_base,
                        provider_name=pspec.id,
                        role=task_role,
                        api_key=str(raw_key) if raw_key else None,
                        default_headers=dict(resolved_headers) if resolved_headers else None,
                        resolve_openai_env_key=False,
                    )
                if proto == "anthropic_messages":
                    provider = cls.get("anthropic")
                elif proto in ("gemini_generate", "gemini_interactions"):
                    provider = cls.get("gemini")
                elif proto == "ollama_chat":
                    provider = cls.get("ollama")
        if not provider:
            logger.error(f"[ProviderRegistry] Provider '{provider_name}' not implemented or registered.")
            return None

        # If it's an LLMProviderPlugin instance
        if hasattr(provider, "create_client"):
            return provider.create_client(
                model_name=model_name, settings=settings, role_config=role_config, task_role=task_role, **call_kwargs
            )
        # If it's a factory callable
        if callable(provider):
            return provider(
                model_name=model_name, settings=settings, role_config=role_config, task_role=task_role, **call_kwargs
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
        from monika.core.analytics.gemini_model_families import (
            is_gemini_decision_model,
            is_gemini_interactions_agent_model,
        )

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        pooled_key = kwargs.get("api_key")
        gemini_tier = kwargs.get("gemini_tier") or role_config.get("gemini_tier") or role_config.get("tier")
        key_kwargs: dict[str, Any] = {"gemini_tier": gemini_tier} if gemini_tier else {}
        if pooled_key:
            key_kwargs["api_key"] = pooled_key

        if is_gemini_decision_model(model_name):
            from monika.infrastructure.providers.gemini.decision_provider import GeminiDecisionProvider

            raw_conf = kwargs.get("confidence_threshold")
            if raw_conf is None:
                raw_conf = role_config.get("confidence_threshold", 0.70)
            client = GeminiDecisionProvider(
                model_name,
                max_tokens,
                max_tool_turns,
                "none",
                settings,
                temperature,
                role=task_role,
                confidence_threshold=float(raw_conf),
                **key_kwargs,
            )
        elif is_gemini_interactions_agent_model(model_name):
            from monika.infrastructure.providers.gemini.interactions_provider import GeminiInteractionsProvider

            client = GeminiInteractionsProvider(
                model_name,
                max_tokens,
                max_tool_turns,
                thinking_level,
                settings,
                temperature,
                role=task_role,
                role_config=role_config,
                **key_kwargs,
            )
        else:
            from monika.infrastructure.providers.gemini_provider import GeminiProvider

            client = GeminiProvider(
                model_name,
                max_tokens,
                max_tool_turns,
                thinking_level,
                settings,
                temperature,
                role=task_role,
                **key_kwargs,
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
        raw_api_key = kwargs.get("api_key")
        return OpenAIProvider(
            model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            role=task_role,
            api_key=str(raw_api_key) if raw_api_key else None,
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

        provider_config = kwargs.get("provider_config", {})
        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        base_url = provider_config.get("base_url") or kwargs.get("base_url")
        api_key = kwargs.get("api_key") or provider_config.get("api_key")
        extra_kw: dict[str, Any] = {}
        if base_url:
            extra_kw["base_url"] = base_url
        if api_key:
            extra_kw["api_key"] = api_key
        return OllamaProvider(
            model_name,
            settings,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            temperature=temperature,
            role=task_role,
            **extra_kw,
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
        from monika.core.security.credential_vault import vault
        from monika.infrastructure.providers.capabilities import normalize_decision_model_alias
        from monika.infrastructure.providers.typesafe_provider import TypeSafeProvider

        provider_config = kwargs.get("provider_config", {})
        m_lower = model_name.lower()
        is_openrouter = (
            model_name.startswith("openrouter/")
            or m_lower.startswith(("typesafe/", "google/"))
            or any(k in m_lower for k in ("kev", "liquid", "lfm-", "luna", "mercury"))
            or provider_config.get("use_openrouter", False)
        )
        if is_openrouter:
            default_base = "https://openrouter.ai/api"
            default_key = (
                vault.get_secret("OPENROUTER_API_KEY")
                or vault.get_secret("OPENROUTER_PAID_API_KEY")
                or os.getenv("OPENROUTER_API_KEY")
                or os.getenv("OPENROUTER_PAID_API_KEY")
            )
            clean_model = normalize_decision_model_alias(model_name, strip_openrouter_prefix=True)
            base_url = kwargs.get("base_url") or default_base
            resolved_key = kwargs.get("api_key") or default_key
        else:
            default_base = "https://api.typesafe.ai"
            default_key = vault.get_secret("TYPESAFE_API_KEY") or os.getenv("TYPESAFE_API_KEY")
            clean_model = model_name
            base_url = provider_config.get("base_url") or kwargs.get("base_url") or default_base
            resolved_key = kwargs.get("api_key") or provider_config.get("api_key") or default_key
        confidence_thresh = float(role_config.get("confidence_threshold", 0.70))
        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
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
        from monika.core.models.store import ModelCatalogStore
        from monika.infrastructure.providers.openai_provider import OpenAIProvider

        provider_config = kwargs.get("provider_config", {})
        snap = ModelCatalogStore.get_instance().get_snapshot()
        pspec = snap.provider_index.get("openai_compatible")
        base_url = (
            provider_config.get("base_url")
            or kwargs.get("base_url")
            or (pspec.base_url if pspec else None)
            or "http://127.0.0.1:1234/v1"
        )
        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        raw_api_key = kwargs.get("api_key")
        return OpenAIProvider(
            model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            base_url=base_url,
            role=task_role,
            api_key=str(raw_api_key) if raw_api_key else None,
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
        from monika.core.config.antigravity_spec import resolve_configured_antigravity_profiles
        from monika.infrastructure.auth.antigravity_bridge import DEFAULT_ANTIGRAVITY_PROXY_URL
        from monika.infrastructure.providers.antigravity_provider import AntigravityProvider
        from monika.infrastructure.providers.circuit_breaker import EndpointBlackhole

        if EndpointBlackhole.is_blackholed("antigravity"):
            return None

        profile_id = str(kwargs.get("profile_id") or "default").strip().lower()
        llm_section = (settings or {}).get("llm")
        explicit_arg = llm_section if (isinstance(llm_section, dict) and llm_section.get("providers")) else None
        profiles = resolve_configured_antigravity_profiles(explicit_arg)
        profile_cfg = profiles.get(profile_id)
        if profile_cfg is None or not profile_cfg.enabled:
            return None

        provider_config = kwargs.get("provider_config", {})
        base_url = provider_config.get("base_url") or kwargs.get("base_url") or DEFAULT_ANTIGRAVITY_PROXY_URL
        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        max_retries = provider_config.get("max_retries", 0)
        explicit_api_key = kwargs.get("api_key")

        return AntigravityProvider(
            model=model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            role=task_role,
            api_key=explicit_api_key,
            provider_name="antigravity",
            base_url=base_url,
            max_retries=max_retries,
            profile_id=profile_id,
            antigravity_auth_method=profile_cfg.auth_method,
        )

    def _create_opencode(model_name, settings, role_config, task_role="default", **kwargs):
        from monika.infrastructure.providers.opencode_provider import OpenCodeProvider

        max_tokens = role_config.get("max_tokens", 8192)
        max_tool_turns = role_config.get("max_tool_turns", 15)
        temperature = float(role_config.get("temperature", 0.0))
        thinking_level = kwargs.get("thinking_level", "none")
        provider_config = kwargs.get("provider_config", {})
        base_url = kwargs.get("base_url") or provider_config.get("base_url")
        plan = kwargs.get("plan") or provider_config.get("plan")
        transport = kwargs.get("transport") or provider_config.get("transport")
        cli_path = kwargs.get("cli_path") or provider_config.get("cli_path")
        zdr_only = kwargs.get("zdr_only") if kwargs.get("zdr_only") is not None else provider_config.get("zdr_only")
        key_kwargs = {"api_key": kwargs.get("api_key")} if kwargs.get("api_key") else {}
        return OpenCodeProvider(
            model=model_name,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            base_url=base_url,
            plan=plan,
            transport=transport,
            cli_path=cli_path,
            zdr_only=zdr_only,
            role=task_role,
            **key_kwargs,
        )

    def _create_opencode_go(model_name, settings, role_config, task_role="default", **kwargs):
        if "plan" not in kwargs or not kwargs.get("plan"):
            kwargs = {**kwargs, "plan": "go"}
        return _create_opencode(model_name, settings, role_config, task_role=task_role, **kwargs)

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
    ProviderRegistry.register("opencode_go", _create_opencode_go)
    ProviderRegistry.register("opencode-go", _create_opencode_go)
    ProviderRegistry.register("claude_agent", _create_claude_agent)
    ProviderRegistry.register("claude-agent", _create_claude_agent)
    ProviderRegistry.register("ca", _create_claude_agent)


_register_builtins()
