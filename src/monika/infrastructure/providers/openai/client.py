"""OpenAIProvider client implementation delegating to modular OpenAI helpers."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamConfig,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
)
from monika.infrastructure.providers.openai.completion_flow import (
    create_chat_completion,
    init_openai_provider_state,
    prepare_generation_inputs,
    resolve_direct_model_name,
    try_credit_clamp_retry,
)
from monika.infrastructure.providers.openai.reasoning import (
    apply_reasoning_params,
    quantize_and_set_thinking_budget,
)
from monika.infrastructure.providers.openai.stream_recovery import (
    OPENAI_DIRECT_MODEL_ALIASES,
    build_stream_config,
    call_chat_completions_with_recovery,
    consume_openai_stream,
    extract_usage,
    logger,
    record_response_usage,
    validate_provider_base_url,
)
from monika.infrastructure.providers.openai.structured import (
    configure_schema_kwargs,
    run_classify_json,
    validate_or_repair_structured_content,
    validate_parsed_json_against_schema,
)
from monika.infrastructure.providers.openai_chat import OpenAIChatComponent
from monika.infrastructure.providers.openai_protocol import _extract_message_text

_OPENAI_VALID_PARAMS: frozenset[str] = frozenset(
    {
        "model",
        "messages",
        "max_tokens",
        "max_completion_tokens",
        "temperature",
        "top_p",
        "n",
        "stream",
        "stream_options",
        "stop",
        "presence_penalty",
        "frequency_penalty",
        "logit_bias",
        "user",
        "response_format",
        "seed",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "timeout",
        "extra_body",
        "extra_query",
        "extra_headers",
        "reasoning_effort",
        "prompt_cache_key",
    }
)


class OpenAIProvider(OpenAIChatComponent):
    """Async OpenAI and OpenAI-compatible provider client."""

    _UNSUPPORTED_PROMPT_CACHE_PROVIDERS: frozenset[str] = frozenset({"groq", "antigravity", "agy"})
    _propagate_classify_errors: bool = False
    _UNSUPPORTED_PROMPT_CACHE_MODELS: set[str] = {
        "qwen/qwen3.8-27b",
        "qwen3.8-27b",
        "groq-qwen3.8-27b",
        "qwen/qwen3.6-27b",
        "qwen3.6-27b",
    }
    _allow_openai_env_fallback: bool = True

    def __init__(
        self,
        model: str,
        max_tokens: int = 2048,
        api_key: Optional[str] = None,
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        init_client: bool = True,
        **kwargs,
    ):
        target_prov = kwargs.get("provider_name") or getattr(self, "provider_name", "") or "openai"
        resolved_model = resolve_direct_model_name(self.__class__.__name__, model, target_prov)
        super().__init__(
            resolved_model,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            **kwargs,
        )
        if not hasattr(self, "raw_model_name"):
            self.raw_model_name = model
        self.provider_name = target_prov
        self._bg_close_tasks: set[asyncio.Task[Any]] = set()
        self.client: Any = None
        self.api_key: Optional[str] = None
        self._configured_base_url: Optional[str] = None
        self._configured_max_retries: Any = 0
        self._prompt_cache_key_supported: bool = True
        self.last_served_model: Optional[str] = None
        init_openai_provider_state(self, model, api_key, settings, init_client, kwargs)

    def set_api_key(self, api_key: str) -> None:
        """Update active API key and re-initialize underlying AsyncOpenAI client."""
        super().set_api_key(api_key)
        self.api_key = api_key
        old_client = getattr(self, "client", None)
        if old_client is not None and hasattr(old_client, "close"):
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(old_client.close())
                self._bg_close_tasks.add(task)

                def _on_close_done(t: asyncio.Task[Any]) -> None:
                    self._bg_close_tasks.discard(t)
                    if not t.cancelled():
                        t.exception()

                task.add_done_callback(_on_close_done)
            except RuntimeError:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
        try:
            from openai import AsyncOpenAI
            from monika.core.config.antigravity_spec import base_provider_name

            prov_key = self._get_provider_name()
            cfg_prov = base_provider_name(str(prov_key))
            provider_cfg = (self.settings or {}).get("llm", {}).get("providers", {}).get(cfg_prov, {})
            max_retries = getattr(self, "_configured_max_retries", provider_cfg.get("max_retries", 0))
            timeout_sec = float(provider_cfg.get("timeout_seconds", 360.0))
            base_url = (getattr(self.client, "base_url", None) if self.client is not None else None) or getattr(
                self, "_configured_base_url", None
            )
            client_kwargs: dict[str, Any] = {"api_key": api_key, "max_retries": max_retries, "timeout": timeout_sec}
            if base_url:
                client_kwargs["base_url"] = str(base_url)
            default_headers = getattr(self, "_default_headers", None)
            if isinstance(default_headers, dict) and default_headers:
                client_kwargs["default_headers"] = dict(default_headers)
            self.client = AsyncOpenAI(**client_kwargs)
        except Exception as exc:
            logger.debug(f"Failed to re-initialize OpenAI client on key update: {exc}")

    def _get_provider_name(self) -> str:
        if getattr(self, "provider_name", None) and self.provider_name != "openai":
            return self.provider_name
        cls_name = self.__class__.__name__.lower()
        for hint in ("openrouter", "groq"):
            if hint in cls_name:
                return hint
        if (
            getattr(self, "_is_deepseek", False)
            or "deepseek" in cls_name
            or ("deepseek" in str(getattr(self, "model", "")).lower() and "openrouter" not in cls_name)
        ):
            return "deepseek"
        client_url = getattr(self.client, "base_url", None)
        if client_url and "mock" not in client_url.__class__.__name__.lower():
            url_str = str(client_url).lower()
            for hint in ("openrouter", "groq", "deepseek"):
                if hint in url_str:
                    return hint
        return "openai"

    def set_thinking_budget(self, budget: int) -> None:
        """Sets thinking budget and resolves corresponding reasoning effort."""
        quantize_and_set_thinking_budget(self, budget)

    def _apply_reasoning_params(
        self,
        kwargs: dict,
        *,
        thinking_level_override: Optional[str] = None,
        thinking_budget_override: Optional[int] = None,
    ) -> None:
        apply_reasoning_params(
            self,
            self._get_provider_name(),
            kwargs,
            thinking_level_override=thinking_level_override,
            thinking_budget_override=thinking_budget_override,
        )

    def _build_stream_config(self) -> StreamConfig:
        return build_stream_config(self.settings, self._get_provider_name())

    async def _consume_openai_stream(self, stream: Any, config: Optional[StreamConfig] = None) -> Any:
        return await consume_openai_stream(self, stream, config=config)

    async def _call_chat_completions_with_recovery(self, target_kwargs: Optional[dict] = None, **kwargs: Any) -> Any:
        return await call_chat_completions_with_recovery(self, target_kwargs, **kwargs)

    def _supports_prompt_cache_key(self, provider_name: str) -> bool:
        """Return True if the active provider and model support the prompt_cache_key parameter."""
        if not getattr(self, "_prompt_cache_key_supported", True):
            return False
        if provider_name in self._UNSUPPORTED_PROMPT_CACHE_PROVIDERS:
            return False
        model_id = str(getattr(self, "model", "")).strip()
        if model_id in self._UNSUPPORTED_PROMPT_CACHE_MODELS:
            return False
        return f"{provider_name}:{model_id}" not in self._UNSUPPORTED_PROMPT_CACHE_MODELS

    async def _create_chat_completion(self, kwargs: dict) -> Any:
        return await create_chat_completion(self, kwargs)

    @staticmethod
    def _extract_usage(usage: Any) -> tuple[int, int, int, int, Optional[float], int]:
        return extract_usage(usage)

    async def generate(
        self,
        prompt: str,
        system: Optional[Any] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        if not self.client:
            return None
        if not system and "system_prompt" in kwargs:
            system = kwargs.pop("system_prompt")
        _prov, messages, eff_temp, max_tok, usage_ctx = prepare_generation_inputs(
            self, prompt, system, temperature, max_tokens, kwargs, flatten_system=True
        )
        from monika.infrastructure.providers.capabilities import headroom_already_resolved

        call_kwargs = {k: v for k, v in kwargs.items() if k in _OPENAI_VALID_PARAMS}
        call_kwargs.update({"model": self.model, "messages": messages, "max_tokens": max_tok, "temperature": eff_temp})
        with headroom_already_resolved():
            self._apply_reasoning_params(call_kwargs)
        try:
            response = await self._create_chat_completion(call_kwargs)
            if not response:
                return None
            self.last_served_model = getattr(response, "model", None)
            await record_response_usage(self, response, "generate", **usage_ctx)
            if not response.choices:
                return ""
            choice = response.choices[0]
            if getattr(choice, "finish_reason", None) == "length":
                logger.warning(
                    f"[{self.model}] generate: response truncated by token limit (finish_reason='length', max_tokens={call_kwargs.get('max_tokens') or call_kwargs.get('max_completion_tokens')})"
                )
            return _extract_message_text(choice)
        except (StreamTimeoutError, StreamSafetyTimeoutError) as exc:
            logger.warning(f"[{self.model}] generate streaming timeout: {exc}")
            raise
        except Exception as exc:
            handled, clamp_text = await try_credit_clamp_retry(
                self, exc, call_kwargs, "generate", usage_ctx, empty_response_return=None
            )
            if handled:
                return clamp_text
            logger.warning(f"OpenAI generate failed with {self.model}: {exc}")
            raise

    async def generate_content(
        self,
        system_prompt: str = "",
        user_message: str = "",
        response_schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        if not response_schema:
            return await self.generate(
                user_message, system_prompt, temperature=temperature, max_tokens=max_tokens, **kwargs
            )
        provider_name, messages, eff_temp, max_tok, usage_ctx = prepare_generation_inputs(
            self, user_message, system_prompt, temperature, max_tokens, kwargs, flatten_system=False
        )
        from monika.infrastructure.providers.capabilities import headroom_already_resolved

        is_array_schema = isinstance(response_schema, dict) and response_schema.get("type") == "array"
        req_kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tok,
            "temperature": eff_temp,
        }
        configure_schema_kwargs(self, provider_name, req_kwargs, response_schema, is_array_schema)
        with headroom_already_resolved():
            self._apply_reasoning_params(req_kwargs)
        try:
            response = await self._create_chat_completion(req_kwargs)
            if not response:
                return None
            self.last_served_model = getattr(response, "model", None)
            await record_response_usage(self, response, "generate_content", **usage_ctx)
            if not response.choices:
                return None
            choice = response.choices[0]
            if getattr(choice, "finish_reason", None) == "length":
                logger.warning(
                    f"[{self.model}] generate_content: response truncated by token limit (finish_reason='length', max_tokens={req_kwargs.get('max_tokens') or req_kwargs.get('max_completion_tokens')})"
                )
            return await self._validate_or_repair_structured_content(
                content=_extract_message_text(choice),
                response_schema=response_schema,
                base_kwargs=req_kwargs,
                is_array_schema=is_array_schema,
            )
        except (StreamTimeoutError, StreamSafetyTimeoutError) as exc:
            logger.warning(f"[{self.model}] generate_content streaming timeout: {exc}")
            raise
        except Exception as exc:
            err_str = str(exc).lower()
            handled, clamp_text = await try_credit_clamp_retry(
                self, exc, req_kwargs, "generate_content", usage_ctx, empty_response_return=""
            )
            if handled:
                return clamp_text
            if "402" in err_str or "fewer max_tokens" in err_str or "can only afford" in err_str:
                raise
            if any(tok in err_str for tok in ("json_schema", "response_format", "400", "schema", "unsupported")):
                logger.warning(
                    f"Structured response_format rejected by {self.model} ({exc}), falling back to prompt-only JSON instruction."
                )
                req_kwargs.pop("response_format", None)
                json_hint = f"\n\nYou MUST return valid JSON without commentary or wrapper text. Schema:\n{json.dumps(response_schema)}"
                user_msg = req_kwargs["messages"][-1]["content"]
                if isinstance(user_msg, str) and "You MUST return valid JSON" not in user_msg:
                    req_kwargs["messages"][-1]["content"] += json_hint
                elif isinstance(user_msg, list):
                    req_kwargs["messages"][-1]["content"].append({"type": "text", "text": json_hint})
                response = await self._create_chat_completion(req_kwargs)
                if not response:
                    return ""
                await record_response_usage(self, response, "generate_content", **usage_ctx)
                if not response.choices:
                    return None
                return await self._validate_or_repair_structured_content(
                    content=_extract_message_text(response.choices[0]),
                    response_schema=response_schema,
                    base_kwargs=req_kwargs,
                    is_array_schema=is_array_schema,
                )
            logger.warning(f"OpenAI generate_content failed for {self.model}: {exc}")
            raise

    @staticmethod
    def _validate_parsed_json_against_schema(
        parsed: Any, response_schema: dict, *, is_array_schema: bool
    ) -> Optional[str]:
        return validate_parsed_json_against_schema(parsed, response_schema, is_array_schema=is_array_schema)

    async def _validate_or_repair_structured_content(
        self,
        *,
        content: str,
        response_schema: dict,
        base_kwargs: dict[str, Any],
        is_array_schema: bool,
    ) -> Optional[str]:
        return await validate_or_repair_structured_content(
            self,
            content=content,
            response_schema=response_schema,
            base_kwargs=base_kwargs,
            is_array_schema=is_array_schema,
        )

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[dict]:
        return await run_classify_json(
            self,
            prompt,
            system_prompt=system_prompt,
            schema=schema,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )


__all__ = [
    "OPENAI_DIRECT_MODEL_ALIASES",
    "OpenAIProvider",
    "logger",
    "validate_provider_base_url",
]

OpenAIChatMixin = OpenAIChatComponent
