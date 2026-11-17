# ==============================================================================
# File: infrastructure/providers/antigravity_provider.py
# ==============================================================================

"""
AntigravityProvider — Dedicated client for Monika's local Google Antigravity ACP bridge.

Subclasses OpenAIProvider so `is_subclass_provider` is True: upstream 429/401/403/504
and transport exceptions propagate directly to FallbackClientWrapper for deterministic
immediate failover instead of being silently swallowed or delayed by retry loops.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from monika.infrastructure.auth.antigravity_bridge import (
    DEFAULT_ANTIGRAVITY_PROXY_URL,
    get_antigravity_bridge_token,
)
from monika.infrastructure.providers.openai_provider import OpenAIProvider

logger = logging.getLogger("TradingAgent.AntigravityProvider")


class AntigravityProvider(OpenAIProvider):
    """OpenAI-compatible client targeting the local hardened Antigravity ACP bridge."""

    provider_name: str = "antigravity"
    _allow_openai_env_fallback: bool = False
    _propagate_classify_errors: bool = True
    supports_non_streaming: bool = False

    def __init__(
        self,
        model: str,
        max_tokens: int = 8192,
        api_key: Optional[str] = None,
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        **kwargs: Any,
    ):
        provider_cfg = (settings or {}).get("llm", {}).get("providers", {}).get("antigravity", {}) or {}
        resolved_base_url = kwargs.get("base_url") or provider_cfg.get("base_url") or DEFAULT_ANTIGRAVITY_PROXY_URL
        self._explicit_api_key = bool(api_key and str(api_key).strip())
        resolved_token = (
            str(api_key).strip()
            if self._explicit_api_key
            else (get_antigravity_bridge_token() or "antigravity_local_token")
        )

        init_kwargs = dict(kwargs)
        init_kwargs["provider_name"] = "antigravity"
        init_kwargs["base_url"] = resolved_base_url
        init_kwargs.setdefault("max_retries", provider_cfg.get("max_retries", 0))

        super().__init__(
            model=model,
            max_tokens=max_tokens,
            api_key=resolved_token,
            settings=settings,
            temperature=temperature,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            **init_kwargs,
        )
        self.provider_name = "antigravity"
        self._prompt_cache_key_supported = False

    def _get_provider_name(self) -> str:
        return "antigravity"

    def _refresh_local_bridge_token(self) -> None:
        """Pick up rotated per-boot `.bridge_token` transparently after a local bridge restart."""
        if self._explicit_api_key:
            return
        latest = get_antigravity_bridge_token()
        if latest and latest != self.api_key:
            self.set_api_key(latest)

    async def generate(
        self,
        prompt: str,
        system: Optional[Any] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        self._refresh_local_bridge_token()
        return await super().generate(
            prompt,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

    async def generate_content(
        self,
        system_prompt: str = "",
        user_message: str = "",
        response_schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        self._refresh_local_bridge_token()
        return await super().generate_content(
            system_prompt,
            user_message,
            response_schema=response_schema,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: str,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ):
        self._refresh_local_bridge_token()
        return await super().run_tool_agent(
            messages=messages,
            tools=tools,
            system_prompt=system_prompt,
            tool_choice=tool_choice,
            **kwargs,
        )
