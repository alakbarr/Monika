"""OpenCodeProvider multi-dialect client implementation."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Optional

from monika.core.security.credential_vault import vault
from monika.infrastructure.llm.rate_limiting.streaming import StreamConfig
from monika.infrastructure.providers.base_provider import BaseLLMClient, MockResponse, extract_and_parse_json
from monika.infrastructure.providers.openai_provider import validate_provider_base_url
from monika.infrastructure.providers.opencode.alt_transports import (
    dispatch_generate_content,
    dispatch_messages,
)
from monika.infrastructure.providers.opencode.models import (
    DEFAULT_OPENCODE_BASE_URL,
    clamp_reasoning_effort,
    clamp_tool_choice,
    compute_cost_telemetry,
    make_opencode_request_id,
    make_opencode_session_id,
    normalize_opencode_root,
    resolve_opencode_model,
)
from monika.infrastructure.providers.opencode.openai_transports import (
    dispatch_chat_completions,
    dispatch_responses,
)
from monika.infrastructure.providers.opencode.wire_formatters import (
    format_anthropic_system_payload,
    format_system_prompt_text,
    generate_structured_opencode,
    messages_to_anthropic_wire,
    messages_to_gemini_wire,
    messages_to_openai_wire,
    parse_json_dict,
)

logger = logging.getLogger("TradingAgent.Providers.OpenCode")


def _close_task_done_cb(task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.debug("OpenCode client close task failed: %s", exc)


class OpenCodeProvider(BaseLLMClient):
    """Multi-dialect provider for OpenCode Go & OpenCode Zen."""

    _allow_openai_env_fallback: bool = False

    def __init__(
        self,
        model: str,
        max_tokens: int = 4096,
        api_key: Optional[str] = None,
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        base_url: Optional[str] = None,
        plan: Optional[str] = None,
        **kwargs: Any,
    ):
        wire_model, spec = resolve_opencode_model(model)
        super().__init__(
            wire_model,
            max_tokens=min(max_tokens, spec.max_output_tokens),
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            provider_name="opencode",
            **kwargs,
        )
        self.raw_model_name = model
        self.provider_name = "opencode"
        self.model_spec = spec
        self.session_id = str(kwargs.get("session_id") or make_opencode_session_id())

        provider_cfg = (settings or {}).get("llm", {}).get("providers", {}).get("opencode", {})
        raw_plan = (
            plan
            or kwargs.get("opencode_plan")
            or os.getenv("OPENCODE_PLAN")
            or (provider_cfg.get("plan") if isinstance(provider_cfg, dict) else None)
            or ""
        )
        resolved_base = (
            base_url
            or os.getenv("OPENCODE_BASE_URL")
            or (provider_cfg.get("base_url") if isinstance(provider_cfg, dict) else None)
            or DEFAULT_OPENCODE_BASE_URL
        )
        inferred_plan = "go" if "/go" in resolved_base.lower() else "zen"
        self.plan = str(raw_plan).strip().lower() or inferred_plan
        self.base_root = validate_provider_base_url(normalize_opencode_root(resolved_base, self.plan))
        self.base_url = f"{self.base_root}/openai/v1"

        resolved_key = (
            api_key
            or vault.get_secret("OPENCODE_API_KEY")
            or os.getenv("OPENCODE_API_KEY")
            or (provider_cfg.get("api_key") if isinstance(provider_cfg, dict) else None)
        )
        self.api_key = resolved_key.strip() if isinstance(resolved_key, str) and resolved_key.strip() else None
        self.client: Any = None
        self._anthropic_client: Any = None
        self._bg_close_tasks: set[asyncio.Task[Any]] = set()
        if not self.api_key:
            logger.warning("No OPENCODE_API_KEY set. OpenCode models will fail closed.")

    @property
    def provider(self) -> str:
        return "opencode"

    def _default_headers(self) -> dict[str, str]:
        return {
            "User-Agent": "Monika-TradingAgent/1.0",
            "x-opencode-session": self.session_id,
            "x-opencode-request": make_opencode_request_id(),
        }

    def _build_stream_config(self) -> StreamConfig:
        provider_cfg = (self.settings or {}).get("llm", {}).get("providers", {}).get("opencode", {})
        stream_cfg = provider_cfg.get("streaming", {}) if isinstance(provider_cfg, dict) else {}
        timeout_sec = float(provider_cfg.get("timeout_seconds", 180.0)) if isinstance(provider_cfg, dict) else 180.0
        return StreamConfig(
            idle_timeout=float(stream_cfg.get("idle_timeout_seconds", 60.0)),
            safety_timeout=float(stream_cfg.get("safety_timeout_seconds", max(timeout_sec, 600.0))),
            first_chunk_timeout=float(stream_cfg.get("first_chunk_timeout_seconds", 120.0)),
        )

    def _get_openai_client(self) -> Any:
        if not self.api_key:
            return None
        if self.client is None:
            from openai import AsyncOpenAI

            provider_cfg = (self.settings or {}).get("llm", {}).get("providers", {}).get("opencode", {})
            max_retries = int(provider_cfg.get("max_retries", 0)) if isinstance(provider_cfg, dict) else 0
            timeout_sec = float(provider_cfg.get("timeout_seconds", 180.0)) if isinstance(provider_cfg, dict) else 180.0
            self.client = AsyncOpenAI(
                api_key=self.api_key,
                base_url=f"{self.base_root}/openai/v1",
                max_retries=max_retries,
                timeout=timeout_sec,
                default_headers={"User-Agent": "Monika-TradingAgent/1.0", "x-opencode-session": self.session_id},
            )
        return self.client

    def _get_anthropic_client(self) -> Any:
        if not self.api_key:
            return None
        if self._anthropic_client is None:
            from anthropic import AsyncAnthropic

            provider_cfg = (self.settings or {}).get("llm", {}).get("providers", {}).get("opencode", {})
            max_retries = int(provider_cfg.get("max_retries", 0)) if isinstance(provider_cfg, dict) else 0
            timeout_sec = float(provider_cfg.get("timeout_seconds", 180.0)) if isinstance(provider_cfg, dict) else 180.0
            self._anthropic_client = AsyncAnthropic(
                auth_token=self.api_key,
                base_url=f"{self.base_root}/anthropic",
                max_retries=max_retries,
                timeout=timeout_sec,
                default_headers={"User-Agent": "Monika-TradingAgent/1.0", "x-opencode-session": self.session_id},
            )
        return self._anthropic_client

    async def aclose(self) -> None:
        for attr in ("client", "_anthropic_client"):
            cli = getattr(self, attr, None)
            if cli is not None and hasattr(cli, "close"):
                try:
                    await cli.close()
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
                setattr(self, attr, None)

    def set_api_key(self, api_key: str) -> None:
        super().set_api_key(api_key)
        self.api_key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        for attr in ("client", "_anthropic_client"):
            old_cli = getattr(self, attr, None)
            setattr(self, attr, None)
            if old_cli is not None and hasattr(old_cli, "close"):
                try:
                    loop = asyncio.get_running_loop()
                    task = loop.create_task(old_cli.close())
                    self._bg_close_tasks.add(task)
                    task.add_done_callback(self._bg_close_tasks.discard)
                    task.add_done_callback(_close_task_done_cb)
                except RuntimeError:
                    logging.getLogger("monika.suppressed").debug("suppressed")

    def _clamp_tool_choice(self, tool_choice: Any, has_tools: bool) -> Any:
        return clamp_tool_choice(self.model_spec, tool_choice, has_tools)

    def _clamp_reasoning_effort(self, thinking_level: Optional[str]) -> Optional[str]:
        return clamp_reasoning_effort(self.model_spec, self.thinking_level, thinking_level)

    def _compute_cost_telemetry(self, usage_obj: Any) -> tuple[bool, float, str]:
        return compute_cost_telemetry(self.model, self.plan, self.model_spec.is_free, usage_obj)

    def _touch_watchdog(self) -> None:
        watchdog = getattr(self, "_active_watchdog", None)
        if watchdog is not None and hasattr(watchdog, "advance_generation"):
            try:
                watchdog.advance_generation(1)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

    def _effective_max_tokens(self, max_tokens: Optional[int]) -> int:
        if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0:
            return min(max_tokens, self.model_spec.max_output_tokens)
        return self.max_tokens

    @staticmethod
    def _parse_json_dict(raw: Any) -> dict[str, Any]:
        return parse_json_dict(raw)

    def _messages_to_openai_wire(self, messages: list[Any], system_prompt: Any) -> list[dict[str, Any]]:
        return messages_to_openai_wire(messages, system_prompt)

    def _messages_to_anthropic_wire(self, messages: list[Any]) -> list[dict[str, Any]]:
        return messages_to_anthropic_wire(messages)

    def _messages_to_gemini_wire(self, messages: list[Any]) -> list[dict[str, Any]]:
        return messages_to_gemini_wire(messages)

    async def _dispatch_chat_completions(self, **kwargs: Any) -> MockResponse:
        return await dispatch_chat_completions(self, **kwargs)

    async def _dispatch_responses(self, **kwargs: Any) -> MockResponse:
        return await dispatch_responses(self, **kwargs)

    async def _dispatch_messages(self, **kwargs: Any) -> MockResponse:
        return await dispatch_messages(self, **kwargs)

    async def _dispatch_generate_content(self, **kwargs: Any) -> MockResponse:
        return await dispatch_generate_content(self, **kwargs)

    async def _generate_raw(
        self,
        messages: list[Any],
        system_prompt: Any = None,
        tools: Optional[list[Any]] = None,
        tool_choice: Any = None,
        on_delta: Optional[Any] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        thinking_level: Optional[str] = None,
        task_name: str = "opencode_inference",
        **kwargs: Any,
    ) -> MockResponse:
        dialect = self.model_spec.dialect
        response_format = kwargs.get("response_format")
        common = dict(
            messages=messages,
            system_prompt=system_prompt,
            tools=tools,
            tool_choice=tool_choice,
            temperature=temperature,
            max_tokens=max_tokens,
            thinking_level=thinking_level,
            on_delta=on_delta,
            task_name=task_name,
        )
        if dialect == "responses":
            return await self._dispatch_responses(response_format=response_format, **common)
        if dialect == "messages":
            return await self._dispatch_messages(**common)
        if dialect == "generate-content":
            return await self._dispatch_generate_content(response_format=response_format, **common)
        return await self._dispatch_chat_completions(response_format=response_format, **common)

    @staticmethod
    def _format_system_prompt_text(system_prompt: Any) -> str:
        return format_system_prompt_text(system_prompt)

    @staticmethod
    def _format_anthropic_system_payload(system_prompt: Any) -> Any:
        return format_anthropic_system_payload(system_prompt)

    async def _generate_structured(
        self,
        system_prompt: Any,
        user_message: str,
        json_schema: dict,
        schema_name: str = "output",
        temperature: Optional[float] = None,
        task_name: str = "opencode_structured",
        **kwargs: Any,
    ) -> tuple[dict, Any]:
        return await generate_structured_opencode(
            self,
            logger,
            system_prompt,
            user_message,
            json_schema,
            schema_name=schema_name,
            temperature=temperature,
            task_name=task_name,
            **kwargs,
        )

    @staticmethod
    def _extract_text_from_response(resp: MockResponse) -> str:
        return "\n".join(getattr(b, "text", "") for b in (resp.content or []) if getattr(b, "type", None) == "text")

    async def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        resp = await self._generate_raw(
            messages=[{"role": "user", "content": prompt}],
            system_prompt=system,
            temperature=temperature,
            max_tokens=max_tokens,
            thinking_level=kwargs.pop("thinking_level", None),
            task_name=kwargs.pop("task_name", "generate"),
            **kwargs,
        )
        return self._extract_text_from_response(resp)

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[dict]:
        thinking_lvl = kwargs.pop("thinking_level", None)
        if schema:
            parsed, _ = await self._generate_structured(
                system_prompt=system_prompt,
                user_message=prompt,
                json_schema=schema,
                schema_name="classification",
                temperature=temperature,
                max_tokens=max_tokens,
                thinking_level=thinking_lvl,
                task_name=kwargs.pop("task_name", "classify_json"),
                **kwargs,
            )
            return parsed
        resp = await self._generate_raw(
            messages=[{"role": "user", "content": prompt}],
            system_prompt=system_prompt,
            response_format={"type": "json_object"} if self.model_spec.supports_structured_output else None,
            temperature=temperature,
            max_tokens=max_tokens,
            thinking_level=thinking_lvl,
            task_name=kwargs.pop("task_name", "classify_json"),
            **kwargs,
        )
        return extract_and_parse_json(self._extract_text_from_response(resp))

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        return await self._generate_raw(
            messages=messages,
            system_prompt=system_prompt,
            tools=tools,
            tool_choice=tool_choice,
            max_tokens=kwargs.pop("max_tokens", None),
            thinking_level=kwargs.pop("thinking_level", None),
            task_name=kwargs.pop("task_name", "run_tool_agent"),
            **kwargs,
        )


__all__ = ["OpenCodeProvider", "logger"]
