import logging
import os
from typing import Any, Optional

from monika.infrastructure.providers.base_provider import (
    resolve_catalog_api_key,
    resolve_provider_runtime_config,
)
from monika.infrastructure.providers.openai_provider import OpenAIProvider, validate_provider_base_url

logger = logging.getLogger("TradingAgent.OllamaProvider")


class OllamaProvider(OpenAIProvider):
    """
    Provider untuk model Ollama (local inference via native OpenAI-compatible API).
    Endpoints: http://localhost:11434/v1
    Mendukung full tool calling, streaming, dan structured output.
    """

    def __init__(
        self,
        model_name: Optional[str] = None,
        settings: Optional[dict] = None,
        max_tokens: int = 8192,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        temperature: float = 0.0,
        **kwargs: Any,
    ):
        effective_model = model_name or model or "llama3"
        effective_settings = settings or {}
        ollama_cfg = resolve_provider_runtime_config(effective_settings, "ollama")
        raw_base = (
            base_url or os.getenv("OLLAMA_BASE_URL") or ollama_cfg.get("base_url") or "http://localhost:11434"
        ).rstrip("/")
        if not raw_base.endswith("/v1"):
            raw_base = f"{raw_base}/v1"
        validated_base_url = validate_provider_base_url(raw_base)
        resolved_api_key = (
            resolve_catalog_api_key(
                "ollama",
                explicit_key=api_key,
                settings=effective_settings,
                fallback_envs=("OLLAMA_API_KEY",),
            )
            or "ollama"
        )
        super().__init__(
            effective_model,
            max_tokens=max_tokens,
            api_key=resolved_api_key,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=effective_settings,
            temperature=temperature,
            provider_name="ollama",
            init_client=False,
            resolve_openai_env_key=False,
            **kwargs,
        )
        self.provider_name = "ollama"
        self.base_url = validated_base_url
        self.api_key = resolved_api_key
        self.kwargs = kwargs

        try:
            from openai import AsyncOpenAI

            timeout = float(ollama_cfg.get("timeout_seconds", 180.0))
            explicit_retries = kwargs.get("max_retries")
            max_retries = int(explicit_retries if explicit_retries is not None else ollama_cfg.get("max_retries", 0))
            self.client = AsyncOpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=timeout,
                max_retries=max_retries,
            )
        except ImportError:
            logger.warning("OpenAI package not installed for Ollama client. Run `pip install openai`.")
            self.client = None

    def _apply_reasoning_params(
        self,
        kwargs: dict,
        *,
        thinking_level_override: Optional[str] = None,
        thinking_budget_override: Optional[int] = None,
    ) -> None:
        super()._apply_reasoning_params(
            kwargs,
            thinking_level_override=thinking_level_override,
            thinking_budget_override=thinking_budget_override,
        )
        extra = kwargs.setdefault("extra_body", {})
        if isinstance(extra, dict) and "keep_alive" not in extra:
            # Keep model & KV cache resident in memory to maximize prompt cache hits across cycles
            extra["keep_alive"] = "1h"
