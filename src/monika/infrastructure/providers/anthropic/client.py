"""AnthropicProvider async Messages API client with streaming and structured repair."""

import asyncio
import logging
import os
import sys
from typing import Any, Optional

import anthropic
from anthropic import (
    APIConnectionError as AnthropicAPIConnectionError,
)
from anthropic import (
    APIStatusError as AnthropicAPIStatusError,
)
from anthropic import (
    APITimeoutError as AnthropicAPITimeoutError,
)
from anthropic import (
    RateLimitError as AnthropicRateLimitError,
)

from monika.infrastructure.llm.rate_limiting.claude_rate_limiter import ClaudeRateLimiter
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamConfig,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
)
from monika.infrastructure.providers.anthropic.message_builder import (
    ANTHROPIC_MODEL_ALIASES,
    THINKING_BUDGETS,
    THINKING_CAPABLE_MODELS,
    _build_system_blocks,
    normalize_agent_messages,
    resolve_anthropic_tool_choice,
    sanitize_anthropic_messages,
)
from monika.infrastructure.providers.anthropic.transport import (
    classify_structured_schema,
    consume_anthropic_stream,
)
from monika.infrastructure.providers.base_provider import BaseLLMClient

logger = logging.getLogger("TradingAgent.LLM")
_FACADE_MODULE = "monika.infrastructure.providers.anthropic_provider"


def _facade_attr(name: str, default: Any) -> Any:
    mod = sys.modules.get(_FACADE_MODULE)
    return getattr(mod, name, default) if mod is not None else default


def _safe_int(val: Any) -> int:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return int(val)
    return 0


class AnthropicProvider(BaseLLMClient):
    """Klien async Anthropic (Claude) dengan dukungan tool loop multi-turn."""

    THINKING_CAPABLE_MODELS = THINKING_CAPABLE_MODELS
    THINKING_BUDGETS = THINKING_BUDGETS

    def __init__(
        self,
        model: str,
        max_tokens: int = 8192,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        **kwargs,
    ):
        clean_model = model[len("anthropic/") :] if model.lower().startswith("anthropic/") else model
        resolved_model = ANTHROPIC_MODEL_ALIASES.get(clean_model.lower(), clean_model)
        super().__init__(resolved_model, max_tokens, max_tool_turns, thinking_level, settings, temperature, **kwargs)
        self.raw_model_name = model
        self.provider_name = "anthropic"
        from monika.core.security.credential_vault import vault

        api_key = kwargs.get("api_key") or vault.get_secret("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_API_KEY", "")
        auth_token = kwargs.get("auth_token")

        if isinstance(api_key, str) and api_key.startswith("sk-ant-oat"):
            logger.error(
                "AnthropicProvider cannot use consumer OAuth tokens (sk-ant-oat*) on direct /v1/messages. "
                "Use provider 'claude_agent' for Claude Pro/Max/Ultra subscriptions or a Console ANTHROPIC_API_KEY."
            )
            api_key = ""

        if not api_key and not auth_token:
            logger.error(
                "ANTHROPIC_API_KEY not found for AnthropicProvider. "
                "For Claude Pro/Max/Ultra subscriptions, use 'claude_agent' instead."
            )
            self.api_key = ""
            self.client = None
        else:
            self.api_key = api_key or ""
            provider_cfg = (settings or {}).get("llm", {}).get("providers", {}).get("anthropic", {})
            max_retries = int(provider_cfg.get("max_retries", 0))
            timeout_sec = float(provider_cfg.get("timeout_seconds", 360.0))
            client_kwargs: dict[str, Any] = {"max_retries": max_retries, "timeout": timeout_sec}
            if auth_token:
                client_kwargs["auth_token"] = auth_token
            else:
                client_kwargs["api_key"] = api_key
            self.client = anthropic.AsyncAnthropic(**client_kwargs)

    def set_api_key(self, api_key: str) -> None:
        """Update active API key and underlying AsyncAnthropic client."""
        if isinstance(api_key, str) and api_key.startswith("sk-ant-oat"):
            raise ValueError(
                "AnthropicProvider refuses consumer OAuth tokens (sk-ant-oat*); use 'claude_agent' or a Console API key."
            )
        super().set_api_key(api_key)
        self.api_key = api_key
        old_client = getattr(self, "client", None)
        if old_client is not None and hasattr(old_client, "close"):
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(old_client.close())
                task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
            except RuntimeError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        try:
            provider_cfg = (self.settings or {}).get("llm", {}).get("providers", {}).get("anthropic", {})
            max_retries = int(provider_cfg.get("max_retries", 0))
            timeout_sec = float(provider_cfg.get("timeout_seconds", 360.0))
            self.client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=max_retries, timeout=timeout_sec)
        except Exception as e:
            logger.debug("Failed to re-initialize Anthropic client on key update: %s", e)

    def set_thinking_budget(self, budget: int) -> None:
        """Set thinking budget and resolve corresponding Anthropic thinking parameters."""
        if budget == 0:
            self.thinking_budget = 0
            self.thinking_level = "none"
            return
        try:
            from monika.infrastructure.llm.adaptive_thinking import QuantizedThinkingAllocator

            quantized_budget = QuantizedThinkingAllocator.quantize(budget)
        except Exception:
            quantized_budget = 4096 if budget >= 4000 else 1024
        self.thinking_budget = quantized_budget
        if quantized_budget >= 24000:
            self.thinking_level = "max"
        elif quantized_budget >= 13000:
            self.thinking_level = "xhigh"
        elif quantized_budget >= 7000:
            self.thinking_level = "high"
        elif quantized_budget >= 2500:
            self.thinking_level = "medium"
        else:
            self.thinking_level = "low"

    def _build_stream_config(self) -> StreamConfig:
        provider_cfg = (self.settings or {}).get("llm", {}).get("providers", {}).get("anthropic", {})
        stream_cfg = provider_cfg.get("streaming", {})
        return StreamConfig(
            idle_timeout=float(stream_cfg.get("idle_timeout_seconds", 120.0)),
            safety_timeout=float(stream_cfg.get("safety_timeout_seconds", 1200.0)),
            first_chunk_timeout=float(stream_cfg.get("first_chunk_timeout_seconds", 300.0)),
        )

    async def _consume_anthropic_stream(self, create_kwargs: dict, config: Optional[StreamConfig] = None):
        """Consume Anthropic async message stream with idle-timeout liveness tracking."""
        if config is None:
            config = self._build_stream_config()
        return await consume_anthropic_stream(self.client, self.model, create_kwargs, config)

    def _is_thinking_capable(self) -> bool:
        clean = self.model.lower().replace("anthropic/", "")
        clean_bare = clean[7:] if clean.startswith("claude-") else clean
        return any(x in clean or x.replace("claude-", "") in clean_bare for x in self.THINKING_CAPABLE_MODELS)

    async def _dispatch_messages_request(self, create_kwargs: dict) -> Any:
        assert self.client is not None
        limiter_cls = _facade_attr("ClaudeRateLimiter", ClaudeRateLimiter)
        await limiter_cls.acquire_session_slot(self.model)
        provider_cfg = (self.settings or {}).get("llm", {}).get("providers", {}).get("anthropic", {})
        use_streaming = provider_cfg.get("streaming", {}).get("enabled", bool(self.settings))
        if use_streaming:
            return await self._consume_anthropic_stream(create_kwargs)
        return await self.client.messages.create(**create_kwargs)

    async def generate(
        self,
        prompt: str,
        system: str = "",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        """Single-turn text generation with fail-loud error propagation to FallbackClientWrapper."""
        if not self.client:
            raise APIStatusError(
                status=401,
                message="Anthropic API client not initialized.",
                status_name="Unauthorized",
            )

        if not system and "system_prompt" in kwargs:
            system = kwargs.pop("system_prompt")

        use_thinking = bool(
            self.thinking_level and str(self.thinking_level).lower() != "none" and self._is_thinking_capable()
        )
        thinking_budget = getattr(self, "thinking_budget", None) or self.THINKING_BUDGETS.get(self.thinking_level, 4096)

        eff_tokens = max_tokens if max_tokens is not None else self.max_tokens
        is_haiku = "haiku" in self.model.lower()
        if is_haiku:
            safe_max = min(eff_tokens, 8192)
        elif use_thinking:
            safe_max = min(max(eff_tokens, (thinking_budget or 4096) + 4096), 64000)
        else:
            safe_max = min(eff_tokens, 64000)
        eff_temp = temperature if temperature is not None else self.default_temperature

        create_kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
        }
        cache_ttl = kwargs.get("cache_ttl")
        if system:
            create_kwargs["system"] = _build_system_blocks(system, cache_ttl=cache_ttl)

        model_ceiling = 8192 if is_haiku else 64000
        if use_thinking:
            create_kwargs["max_tokens"] = min(max(safe_max, thinking_budget + 4000), model_ceiling)
            create_kwargs["temperature"] = 1.0
            if not kwargs.get("adaptive_only", False):
                create_kwargs["thinking"] = {"type": "enabled", "budget_tokens": thinking_budget}
            if self.thinking_level and str(self.thinking_level).lower() != "none":
                from monika.infrastructure.providers.capabilities import map_effort_for_model

                eff_out = map_effort_for_model(self.thinking_level, model_name=self.model, provider_name="anthropic")
                if eff_out:
                    create_kwargs["output_config"] = {"effort": eff_out}
        else:
            create_kwargs["max_tokens"] = safe_max
            create_kwargs["temperature"] = eff_temp

        try:
            response = await self._dispatch_messages_request(create_kwargs)

            if hasattr(response, "usage") and response.usage:
                from monika.core.analytics.pricing import CanonicalUsage

                canonical = CanonicalUsage.from_anthropic(response.usage)
                cached_1h = _safe_int(getattr(response.usage, "ephemeral_1h_input_tokens", 0))
                cached_in = (
                    max(canonical.cache_read_tokens, cached_1h) if cached_1h > 0 else canonical.cache_read_tokens
                )
                outp_details = getattr(response.usage, "output_tokens_details", None)
                thinking = _safe_int(getattr(outp_details, "thinking_tokens", 0)) if outp_details else 0
                inp = canonical.input_tokens + cached_in + canonical.cache_creation_tokens
                await self._save_token_usage(
                    self.model,
                    "generate",
                    inp,
                    canonical.output_tokens,
                    cached_tokens=cached_in,
                    cache_creation_tokens=canonical.cache_creation_tokens,
                    thinking_tokens=thinking,
                )

            if response.content:
                for block in response.content:
                    txt = getattr(block, "text", None)
                    if txt:
                        return txt
            return None
        except (
            StreamTimeoutError,
            StreamSafetyTimeoutError,
            AnthropicAPITimeoutError,
            AnthropicAPIConnectionError,
            AnthropicRateLimitError,
            AnthropicAPIStatusError,
        ) as e:
            logger.warning(f"Anthropic generate error with {self.model}: {e}")
            raise

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[dict]:
        """Menghasilkan output JSON valid."""
        if not self.client:
            raise APIStatusError(
                status=401,
                message="Anthropic API client not initialized.",
                status_name="Unauthorized",
            )
        from monika.infrastructure.providers.base_provider import extract_and_parse_json

        eff_tokens = max_tokens if max_tokens is not None else self.max_tokens
        eff_temp = temperature if temperature is not None else self.default_temperature
        if schema:
            return await self._classify_structured_schema(prompt, system_prompt, schema, eff_temp, eff_tokens, **kwargs)

        try:
            res = await self.generate_text(
                prompt + "\n\nRespond with ONLY valid JSON, no markdown, no explanation.",
                system_prompt=system_prompt or "",
                temperature=eff_temp,
            )
        except RuntimeError:
            return None
        if not res or res.startswith("ERROR:"):
            return None
        parsed = extract_and_parse_json(res)
        if parsed is not None:
            return parsed

        logger.warning(
            f"JSON decode/validation failed in Anthropic classify_json (invalid or unparseable JSON): {res[:200]}"
        )
        repair_prompt = (
            f"{prompt}\n\n[SELF-CORRECTION REQUIRED]: Your previous response failed JSON validation (invalid or unparseable JSON). "
            f"Respond with ONLY a valid JSON object matching the schema (no markdown, no explanation)."
        )
        try:
            retry_res = await self.generate_text(
                repair_prompt,
                system_prompt=system_prompt or "",
                temperature=eff_temp,
            )
        except RuntimeError:
            return None
        if retry_res and not retry_res.startswith("ERROR:"):
            repaired = extract_and_parse_json(retry_res)
            if repaired is not None:
                return repaired
        return None

    async def _classify_structured_schema(
        self,
        prompt: str,
        system_prompt: Optional[str],
        schema: dict,
        eff_temp: float,
        eff_tokens: int,
        **kwargs: Any,
    ) -> Optional[dict]:
        return await classify_structured_schema(
            self,
            prompt,
            system_prompt,
            schema,
            eff_temp,
            eff_tokens,
            self._dispatch_messages_request,
            **kwargs,
        )

    def _sanitize_messages(self, messages: list[dict], preserve_historical_thinking: bool = True) -> list[dict]:
        return sanitize_anthropic_messages(messages, preserve_historical_thinking=preserve_historical_thinking)

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: str | tuple,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        """Low-level multi-turn tool-calling."""
        if not self.client:
            raise Exception("Anthropic API client not initialized")

        eff_thinking_level = kwargs.get("thinking_level", self.thinking_level)
        use_thinking = bool(
            eff_thinking_level and str(eff_thinking_level).lower() != "none" and self._is_thinking_capable()
        )
        req_tb = kwargs.get("thinking_budget")
        thinking_budget = (
            req_tb
            if isinstance(req_tb, int) and req_tb > 0
            else (getattr(self, "thinking_budget", None) or self.THINKING_BUDGETS.get(eff_thinking_level, 4096))
        )

        system_block = _build_system_blocks(system_prompt)
        from monika.infrastructure.providers.schema_normalizer import ToolSchemaNormalizer

        cached_tools = ToolSchemaNormalizer.to_anthropic(tools)
        if cached_tools:
            last = dict(cached_tools[-1])
            last["cache_control"] = {"type": "ephemeral"}
            cached_tools = cached_tools[:-1] + [last]

        normalized_messages = normalize_agent_messages(messages)
        sanitized_messages = self._sanitize_messages(normalized_messages, preserve_historical_thinking=True)

        from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager

        cached_messages = CacheBreakpointManager().apply_to_messages(sanitized_messages)

        create_kwargs: dict[str, Any] = {
            "model": self.model,
            "system": system_block,
            "tools": cached_tools,
            "messages": cached_messages,
        }
        resolved_tc = resolve_anthropic_tool_choice(tool_choice)
        if resolved_tc is not None:
            create_kwargs["tool_choice"] = resolved_tc

        is_haiku = "haiku" in self.model.lower()
        model_ceiling = 8192 if is_haiku else 64000
        req_max = kwargs.get("max_tokens")
        req_temp = kwargs.get("temperature")
        eff_temp = req_temp if req_temp is not None else self.default_temperature

        if isinstance(req_max, int) and req_max > 0:
            safe_max = min(req_max, model_ceiling)
        else:
            safe_max = min(self.max_tokens, model_ceiling)

        if use_thinking:
            create_kwargs["max_tokens"] = min(max(safe_max, thinking_budget + 4000), model_ceiling)
            create_kwargs["temperature"] = 1.0
            if not kwargs.get("adaptive_only", False):
                create_kwargs["thinking"] = {"type": "enabled", "budget_tokens": thinking_budget}
            if eff_thinking_level and str(eff_thinking_level).lower() != "none":
                from monika.infrastructure.providers.capabilities import map_effort_for_model

                eff_out = map_effort_for_model(
                    str(eff_thinking_level), model_name=self.model, provider_name="anthropic"
                )
                if eff_out:
                    create_kwargs["output_config"] = {"effort": eff_out}
        else:
            create_kwargs["max_tokens"] = safe_max
            create_kwargs["temperature"] = eff_temp

        return await self._dispatch_messages_request(create_kwargs)


__all__ = ["AnthropicProvider"]
