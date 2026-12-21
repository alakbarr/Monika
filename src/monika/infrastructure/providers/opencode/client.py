"""OpenCodeProvider dual-transport (local ACP keyless Free Tier + Cloud HTTP v2 multi-dialect) client."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Optional
from urllib.parse import urlparse

from monika.core.security.credential_vault import vault as vault

from monika.core.primitives.decision_primitives import (
    list_to_decision_questions,
    parse_decision_response_to_dict,
    schema_to_decision_questions,
)
from monika.core.primitives.liveness_context import advance_active_turn_generation
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.streaming import StreamConfig
from monika.infrastructure.providers.base_provider import (
    BaseLLMClient,
    MockResponse,
    extract_and_parse_json,
    resolve_catalog_api_key,
    resolve_provider_runtime_config,
    resolve_provider_stream_config,
)
from monika.infrastructure.providers.openai_provider import validate_provider_base_url
from monika.infrastructure.providers.opencode.acp_sandbox import find_opencode_binary
from monika.infrastructure.providers.opencode.acp_transport import dispatch_acp
from monika.infrastructure.providers.opencode.acp_worker import get_shared_opencode_acp_worker
from monika.infrastructure.providers.opencode.alt_transports import (
    dispatch_generate_content,
    dispatch_messages,
    dispatch_systemone,
)
from monika.infrastructure.providers.opencode.models import (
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


def _parse_bool_flag(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


class OpenCodeProvider(BaseLLMClient):
    """Dual-transport provider for OpenCode v2 Free Tier (ACP), Console/Zen, Go, and System One."""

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
        transport: Optional[str] = None,
        cli_path: Optional[str] = None,
        zdr_only: Optional[bool] = None,
        acp_worker: Optional[Any] = None,
        **kwargs: Any,
    ):
        provider_cfg = resolve_provider_runtime_config(settings, "opencode", "opencode_go")

        resolved_key = resolve_catalog_api_key(
            "opencode",
            explicit_key=api_key,
            settings=settings,
            fallback_envs=("OPENCODE_API_KEY",),
        )
        clean_key = resolved_key.strip() if isinstance(resolved_key, str) and resolved_key.strip() else None

        model_low = str(model or "").strip().lower()
        is_go_prefixed = model_low.startswith(("opencode_go:", "opencode_go/", "opencode-go:", "opencode-go/"))

        has_settings_llm = isinstance(settings, dict) and bool(settings.get("llm"))
        cfg_plan = str(provider_cfg.get("plan") or "").strip().lower() if has_settings_llm else ""
        raw_explicit_plan = str(plan or kwargs.get("opencode_plan") or os.getenv("OPENCODE_PLAN") or "").strip().lower()
        is_override_plan = bool(raw_explicit_plan and raw_explicit_plan != cfg_plan)
        raw_plan = raw_explicit_plan or cfg_plan or ("go" if is_go_prefixed else "")
        if raw_plan == "console":
            raw_plan = "zen"

        raw_explicit_base = (base_url or os.getenv("OPENCODE_BASE_URL") or "").strip()
        cfg_base = str(provider_cfg.get("base_url") or "").strip() if has_settings_llm else ""
        is_override_base = bool(raw_explicit_base and raw_explicit_base != cfg_base)

        pre_wire, pre_spec = resolve_opencode_model(model, plan=raw_plan or "go")
        if (
            pre_spec.is_free
            and not is_go_prefixed
            and not is_override_base
            and (not is_override_plan or (not clean_key and raw_plan == "go"))
        ):
            resolved_plan = "free"
        elif raw_plan:
            resolved_plan = raw_plan
        elif raw_explicit_base:
            resolved_plan = "go" if "/go" in raw_explicit_base.lower() else "zen"
        elif cfg_base:
            resolved_plan = "go" if "/go" in cfg_base.lower() else "zen"
        else:
            resolved_plan = "go" if clean_key else "free"

        wire_model, spec = (
            (pre_wire, pre_spec)
            if resolved_plan == (raw_plan or "go")
            else resolve_opencode_model(model, plan=resolved_plan)
        )

        if is_override_base:
            effective_raw_base = raw_explicit_base
        elif resolved_plan in ("zen", "free") and (not cfg_base or "/go" in cfg_base.lower()):
            effective_raw_base = ""
        else:
            effective_raw_base = raw_explicit_base or cfg_base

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
        self.confidence_threshold: float = float(kwargs.get("confidence_threshold", 0.70))
        self.session_id = str(kwargs.get("session_id") or make_opencode_session_id())
        self.plan = resolved_plan
        self.base_root = validate_provider_base_url(normalize_opencode_root(effective_raw_base, self.plan))
        self.base_url = f"{self.base_root}/openai/v1"
        self.api_key = clean_key

        raw_transport = (
            transport
            or kwargs.get("opencode_transport")
            or os.getenv("OPENCODE_TRANSPORT")
            or provider_cfg.get("transport")
            or "auto"
        )
        self.transport_mode = str(raw_transport).strip().lower() or "auto"

        raw_cli = (
            cli_path
            or kwargs.get("opencode_cli_path")
            or os.getenv("OPENCODE_CLI_PATH")
            or provider_cfg.get("cli_path")
        )
        self.cli_path = str(raw_cli).strip() if isinstance(raw_cli, str) and raw_cli.strip() else None

        if zdr_only is not None:
            self.zdr_only = bool(zdr_only)
        elif os.getenv("OPENCODE_ZDR_ONLY") is not None:
            self.zdr_only = _parse_bool_flag(os.getenv("OPENCODE_ZDR_ONLY"))
        else:
            self.zdr_only = _parse_bool_flag(provider_cfg.get("zdr_only", False))

        raw_llm = settings.get("llm") if isinstance(settings, dict) else None
        raw_ens = raw_llm.get("decision_ensemble") if isinstance(raw_llm, dict) else None
        raw_pace = raw_ens.get("multi_key_payload_qps_pacing_seconds") if isinstance(raw_ens, dict) else None
        self.pacing_seconds: float = (
            max(0.0, float(raw_pace))
            if isinstance(raw_pace, (int, float))
            and not isinstance(raw_pace, bool)
            and float(raw_pace) == float(raw_pace)
            else 0.35
        )
        self._acp_worker: Any = acp_worker
        self.client: Any = None
        self._anthropic_client: Any = None
        self._bg_close_tasks: set[asyncio.Task[Any]] = set()

        if not self.api_key:
            if self.model_spec.dialect == "systemone" and self.model_spec.is_free:
                logger.info("OpenCode System One free model '%s' ready in keyless HTTP mode.", self.model)
            elif (
                (self.model_spec.is_free or self.transport_mode == "acp")
                and self.transport_mode != "http"
                and self._is_official_opencode_host()
                and (self._acp_worker is not None or find_opencode_binary(self.cli_path) is not None)
            ):
                logger.info("OpenCode '%s' ready in keyless local ACP Free Tier mode.", self.model)
            else:
                logger.warning(
                    "No OPENCODE_API_KEY set. Non-free OpenCode model '%s' will fail closed (401).",
                    self.model,
                )

    @property
    def provider(self) -> str:
        return "opencode"

    @property
    def supports_native_decisions(self) -> bool:
        """Return True when this OpenCode model uses the native System One decision endpoint."""
        return self.model_spec.dialect == "systemone"

    def _is_official_opencode_host(self) -> bool:
        host = (urlparse(self.base_root).hostname or "").strip().lower()
        return host in ("opencode.ai", "www.opencode.ai") or host.endswith(".opencode.ai")

    def _resolve_effective_transport(self) -> str:
        if self.zdr_only and not self.model_spec.zdr:
            raise APIStatusError(
                status=403,
                message=f"OpenCode model '{self.model}' blocked by zdr_only policy (not Zero Data Retention).",
                url=self.base_root,
            )
        if self.model_spec.dialect == "systemone":
            return "systemone"
        if self.transport_mode == "acp":
            return "acp"
        if self.transport_mode == "http":
            return "http"
        if self._is_official_opencode_host() and self.model_spec.is_free:
            return "acp"
        return "http"

    def _get_acp_worker(self) -> Any:
        if self._acp_worker is not None:
            return self._acp_worker
        worker_key = None if self.model_spec.is_free else self.api_key
        return get_shared_opencode_acp_worker(self.cli_path, api_key=worker_key)

    def _default_headers(self) -> dict[str, str]:
        return {
            "User-Agent": "Monika-TradingAgent/1.0",
            "x-opencode-session": self.session_id,
            "x-opencode-request": make_opencode_request_id(),
        }

    def _build_stream_config(self) -> StreamConfig:
        provider_cfg = resolve_provider_runtime_config(self.settings, "opencode", "opencode_go")
        timeout_sec = float(provider_cfg.get("timeout_seconds", 180.0)) if isinstance(provider_cfg, dict) else 180.0
        return resolve_provider_stream_config(
            self.settings,
            "opencode",
            default_idle=60.0,
            default_first=120.0,
            default_safety=max(timeout_sec, 600.0),
        )

    def _get_openai_client(self) -> Any:
        if not self.api_key:
            return None
        if self.client is None:
            from openai import AsyncOpenAI

            provider_cfg = resolve_provider_runtime_config(self.settings, "opencode", "opencode_go")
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

            provider_cfg = resolve_provider_runtime_config(self.settings, "opencode", "opencode_go")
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
                except Exception as exc:
                    logger.debug("OpenCode %s client close error ignored: %s", attr, exc)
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
                except RuntimeError as exc:
                    logger.debug("Skipping async OpenCode transport close without running loop: %s", exc)

    def _clamp_tool_choice(self, tool_choice: Any, has_tools: bool) -> Any:
        return clamp_tool_choice(self.model_spec, tool_choice, has_tools)

    def _clamp_reasoning_effort(self, thinking_level: Optional[str]) -> Optional[str]:
        return clamp_reasoning_effort(self.model_spec, self.thinking_level, thinking_level)

    def _compute_cost_telemetry(self, usage_obj: Any) -> tuple[bool, float, str]:
        return compute_cost_telemetry(self.model, self.plan, self.model_spec.is_free, usage_obj)

    def _touch_watchdog(self) -> None:
        advance_active_turn_generation(self, 1)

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

    async def _dispatch_acp(self, **kwargs: Any) -> MockResponse:
        return await dispatch_acp(self, **kwargs)

    async def _dispatch_chat_completions(self, **kwargs: Any) -> MockResponse:
        return await dispatch_chat_completions(self, **kwargs)

    async def _dispatch_responses(self, **kwargs: Any) -> MockResponse:
        return await dispatch_responses(self, **kwargs)

    async def _dispatch_messages(self, **kwargs: Any) -> MockResponse:
        return await dispatch_messages(self, **kwargs)

    async def _dispatch_generate_content(self, **kwargs: Any) -> MockResponse:
        return await dispatch_generate_content(self, **kwargs)

    async def _dispatch_systemone(self, **kwargs: Any) -> Any:
        return await dispatch_systemone(self, **kwargs)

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
        effective_transport = self._resolve_effective_transport()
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
        if effective_transport == "acp":
            return await self._dispatch_acp(response_format=response_format, **common)
        if effective_transport == "systemone":
            raise APIStatusError(
                status=400,
                message=f"OpenCode decision model '{self.model}' must be invoked via classify_json().",
                url=f"{self.base_root}/systemone/v1/systemone",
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

    async def generate_content(
        self,
        system_prompt: str = "",
        user_message: str = "",
        response_schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        if self.model_spec.dialect == "systemone":
            if kwargs.get("decision_questions") is not None or response_schema is not None:
                res = await self.classify_json(
                    prompt=user_message,
                    system_prompt=system_prompt,
                    schema=response_schema,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    **kwargs,
                )
                return json.dumps(res) if res is not None else None
            raise NotImplementedError(
                f"OpenCode System One model '{self.model}' requires decision_questions or response_schema."
            )
        return await super().generate_content(
            system_prompt=system_prompt,
            user_message=user_message,
            response_schema=response_schema,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

    async def decide(
        self,
        state: Any,
        questions: dict[str, Any] | list[dict[str, Any]],
        timeout: float = 15.0,
        **kwargs: Any,
    ) -> Any:
        """Execute a native closed-set Decision Model evaluation via OpenCode System One."""
        if self.model_spec.dialect != "systemone":
            raise NotImplementedError(
                f"OpenCode model '{self.model}' ({self.model_spec.dialect}) does not support native decide()."
            )
        self._resolve_effective_transport()
        q_map = list_to_decision_questions(questions) if isinstance(questions, list) else questions
        if not isinstance(q_map, dict) or not q_map:
            raise ValueError("OpenCodeProvider.decide() requires non-empty typed questions; failing closed.")
        if state is None or (isinstance(state, (str, dict, list)) and not state):
            raise ValueError("OpenCodeProvider.decide() requires non-empty input state; failing closed.")
        return await self._dispatch_systemone(
            state=state,
            questions=q_map,
            timeout=max(1.0, float(timeout or 15.0)),
            task_name=str(kwargs.get("task_name") or getattr(self, "role", None) or "decide"),
        )

    async def _classify_systemone(
        self,
        prompt: str,
        system_prompt: Optional[str],
        schema: Optional[dict],
        **kwargs: Any,
    ) -> Optional[dict]:
        self._resolve_effective_transport()
        decision_questions = kwargs.get("decision_questions")
        if isinstance(decision_questions, list):
            decision_questions = list_to_decision_questions(decision_questions)
        elif not decision_questions:
            if not schema or str(schema.get("type", "")).lower() == "array":
                return None
            decision_questions = schema_to_decision_questions(schema, base_prompt=prompt)

        if not decision_questions:
            return None

        state = kwargs.get("state")
        if state is None:
            sys_text = self._format_system_prompt_text(system_prompt)
            state = f"System Context:\n{sys_text}\n\nTask:\n{prompt}" if sys_text else prompt

        decision_resp = await self.decide(
            state=state,
            questions=decision_questions,
            timeout=float(kwargs.get("timeout", 20.0) or 20.0),
            task_name=str(kwargs.get("task_name") or "classify_json"),
        )
        result = parse_decision_response_to_dict(
            decision_resp,
            schema=schema,
            default_confidence_threshold=self.confidence_threshold,
            primary_keys=kwargs.get("primary_keys"),
        )
        min_conf = kwargs.get("min_confidence", self.confidence_threshold)
        if (
            kwargs.get("reject_low_confidence", False)
            and min_conf
            and float(result.get("_confidence", 1.0)) < float(min_conf)
        ):
            logger.info(
                "[%s] Decision confidence %.2f below required %.2f — escalating to fallback chain",
                self.model,
                float(result.get("_confidence", 0.0)),
                float(min_conf),
            )
            return None
        return result

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[dict]:
        if self.model_spec.dialect == "systemone":
            return await self._classify_systemone(prompt, system_prompt, schema, **kwargs)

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
