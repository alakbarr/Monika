# ==============================================================================
# File: infrastructure/providers/opencode_provider.py
# ==============================================================================

"""OpenCode Go / Zen Multi-Dialect Provider Client for Monika Trading Agent.

Supports all 4 upstream wire dialects used by OpenCode Go & Zen:
- ``chat-completions``: ``<root>/openai/v1/chat/completions`` (DeepSeek, GLM, Kimi, Hy, MiMo, MiniMax Flash, LongCat, Step, Beam, Iceman)
- ``responses``: ``<root>/openai/v1/responses`` (Grok 4.7, Muse Spark, GPT-5.6/6 Luna)
- ``messages``: ``<root>/anthropic/v1/messages`` (Claude Haiku 5.5, MiniMax M3, Qwen 3.7/3.8)
- ``generate-content``: ``<root>/google/v1beta/models/{model}:streamGenerateContent?alt=sse`` (Gemini 4 Argon)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any, Optional

from monika.core.analytics.pricing import cost_usd, is_paid_model
from monika.core.primitives.prompt_primitives import _flatten_system_prompt
from monika.core.security.credential_vault import vault
from monika.infrastructure.llm.constrained_sampling import can_use_strict_schema
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamConfig,
    StreamResult,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
    streaming_request,
)
from monika.infrastructure.providers.base_provider import (
    BaseLLMClient,
    MockBlock,
    MockResponse,
    extract_and_parse_json,
)
from monika.infrastructure.providers.gemini_protocol import (
    GEMINI_THINKING_LEVEL_MAP,
    _check_gemini_block,
    _gemini_stream_parser,
    _sanitize_schema_for_gemini,
)
from monika.infrastructure.providers.openai_protocol import make_openai_strict_schema
from monika.infrastructure.providers.openai_provider import validate_provider_base_url
from monika.infrastructure.providers.responses_protocol import (
    build_responses_payload,
    execute_responses_request,
    stream_result_to_mock_response,
)
from monika.infrastructure.providers.schema_normalizer import ToolSchemaNormalizer

logger = logging.getLogger("TradingAgent.Providers.OpenCode")

DEFAULT_OPENCODE_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_OPENCODE_GO_ROOT = "https://opencode.ai/inference/go"
DEFAULT_OPENCODE_ZEN_ROOT = "https://opencode.ai/inference/zen"


def _make_opencode_session_id() -> str:
    ts_hex = f"{int(time.time() * 1000) & 0xFFFFFFFFFFFF:012x}"
    rand_hex = secrets.token_hex(7)
    return f"ses_{ts_hex}{rand_hex}"


def _make_opencode_request_id() -> str:
    return f"msg_{secrets.token_hex(12)}"


def _normalize_opencode_root(raw_url: str, plan: str) -> str:
    url = (raw_url or "").strip().rstrip("/")
    if not url:
        return DEFAULT_OPENCODE_ZEN_ROOT if plan == "zen" else DEFAULT_OPENCODE_GO_ROOT
    for suffix in (
        "/openai/v1/chat/completions",
        "/openai/v1/responses",
        "/openai/v1",
        "/anthropic/v1/messages",
        "/anthropic/v1",
        "/anthropic",
        "/google/v1beta",
        "/v1beta",
        "/v1",
    ):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    return url.rstrip("/")


@dataclass(frozen=True)
class OpenCodeModelSpec:
    """Wire protocol and capability constraints for an OpenCode model."""

    dialect: str
    supports_temperature: bool = True
    supports_top_p: bool = True
    supports_structured_output: bool = True
    supported_tool_choices: tuple[str, ...] = ("auto",)
    supports_reasoning: bool = True
    reasoning_style: str = "effort"  # "effort", "toggle", "none"
    reasoning_efforts: tuple[str, ...] = ("low", "medium", "high")
    reasoning_field: str = ""
    max_output_tokens: int = 131072
    context_window: int = 1000000
    is_free: bool = False


_OPENCODE_MODEL_ALIASES: dict[str, str] = {
    "gemini-4-argon-contributor": "gemini-4-argon",
    "claude-haiku-5.5": "claude-haiku-5-5",
    "muse-spark-1.3": "muse-spark-1.3-contributor",
    "muse-spark-1.2": "muse-spark-1.2-contributor",
}

_OPENCODE_MODEL_SPECS: dict[str, OpenCodeModelSpec] = {
    "deepseek-v4.1-flash": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_efforts=("low", "high", "max"),
        reasoning_field="reasoning_content",
        max_output_tokens=384000,
    ),
    "deepseek-v4-pro": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_efforts=("high", "max"),
        reasoning_field="reasoning_content",
        max_output_tokens=384000,
    ),
    "glm-5.2": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto",),
        reasoning_efforts=("high", "max"),
        reasoning_field="reasoning_content",
    ),
    "glm-5.3": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto",),
        reasoning_efforts=("low", "high", "max"),
        reasoning_field="reasoning_content",
    ),
    "glm-5.3-flash": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto",),
        reasoning_efforts=("low", "high", "max"),
        reasoning_field="reasoning_content",
    ),
    "grok-4.7": OpenCodeModelSpec(
        dialect="responses",
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_efforts=("low", "medium", "high", "xhigh"),
        max_output_tokens=500000,
        context_window=500000,
    ),
    "muse-spark-1.2-contributor": OpenCodeModelSpec(
        dialect="responses",
        supported_tool_choices=(),
        reasoning_efforts=("minimal", "low", "medium", "high", "xhigh"),
        context_window=1048576,
    ),
    "muse-spark-1.3-contributor": OpenCodeModelSpec(
        dialect="responses",
        supported_tool_choices=(),
        reasoning_efforts=("minimal", "low", "medium", "high", "xhigh"),
        context_window=1048576,
    ),
    "gpt-5.6-luna": OpenCodeModelSpec(
        dialect="responses",
        supports_temperature=False,
        supports_top_p=False,
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_efforts=("none", "low", "medium", "high", "xhigh", "max"),
        max_output_tokens=128000,
        context_window=1050000,
    ),
    "gpt-6-luna": OpenCodeModelSpec(
        dialect="responses",
        supports_temperature=False,
        supports_top_p=False,
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_efforts=("none", "low", "medium", "high", "xhigh", "max"),
        max_output_tokens=128000,
        context_window=1050000,
    ),
    "claude-haiku-5-5": OpenCodeModelSpec(
        dialect="messages",
        supports_temperature=False,
        supports_top_p=False,
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_style="toggle",
        reasoning_efforts=("low", "medium", "high", "xhigh", "max"),
        max_output_tokens=128000,
    ),
    "hy3": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_efforts=("none", "low", "high"),
        max_output_tokens=128000,
        context_window=256000,
    ),
    "hy4-preview": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_efforts=("none", "high"),
        max_output_tokens=64000,
        context_window=1024000,
    ),
    "hy4": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_efforts=("none", "high"),
        max_output_tokens=65536,
        context_window=1048576,
    ),
    "kimi-k2.7-code": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_temperature=False,
        supports_top_p=False,
        supported_tool_choices=("auto", "none"),
        reasoning_style="none",
        reasoning_efforts=(),
        reasoning_field="reasoning_content",
        max_output_tokens=262144,
        context_window=262144,
    ),
    "kimi-k3": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_temperature=False,
        supports_top_p=False,
        supported_tool_choices=("auto", "none", "required"),
        reasoning_efforts=("max",),
        reasoning_field="reasoning_content",
        context_window=1048576,
    ),
    "kimi-k3.1-pro": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_temperature=False,
        supports_top_p=False,
        supported_tool_choices=("auto", "none", "required"),
        reasoning_efforts=("low", "high", "max"),
        reasoning_field="reasoning_content",
        context_window=1048576,
    ),
    "mimo-v2.6-flash": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=("auto",),
        reasoning_style="none",
        reasoning_efforts=(),
        reasoning_field="reasoning_content",
        context_window=1048576,
    ),
    "mimo-v2.6-pro": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=("auto",),
        reasoning_style="none",
        reasoning_efforts=(),
        reasoning_field="reasoning_content",
        context_window=1048576,
    ),
    "minimax-m3": OpenCodeModelSpec(
        dialect="messages",
        supports_structured_output=False,
        supported_tool_choices=("auto",),
        reasoning_style="toggle",
        reasoning_efforts=(),
    ),
    "minimax-m3.1-flash": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=("auto",),
        reasoning_efforts=("low", "medium", "high", "xhigh", "max"),
        reasoning_field="reasoning_content",
        max_output_tokens=512000,
    ),
    "longcat-2.0": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_style="toggle",
        reasoning_efforts=(),
        reasoning_field="reasoning_content",
    ),
    "longcat-2.5-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_temperature=False,
        supports_top_p=True,
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_style="toggle",
        reasoning_efforts=(),
        reasoning_field="reasoning_content",
        max_output_tokens=262144,
        is_free=True,
    ),
    "step-5-preview": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=(),
        reasoning_efforts=("low", "medium", "high"),
        reasoning_field="reasoning_content",
        max_output_tokens=65536,
    ),
    "beam-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_efforts=("low", "medium", "high", "xhigh", "max"),
        reasoning_field="reasoning_content",
        context_window=1048576,
        is_free=True,
    ),
    "iceman-contributor-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_style="none",
        reasoning_efforts=(),
        context_window=262144,
        is_free=True,
    ),
    "qwen3.8-max": OpenCodeModelSpec(
        dialect="messages",
        supported_tool_choices=("auto", "none", "tool"),
        reasoning_style="toggle",
        reasoning_efforts=("low", "medium", "xhigh"),
    ),
    "qwen3.8-flash": OpenCodeModelSpec(
        dialect="messages",
        supported_tool_choices=("auto", "none", "tool"),
        reasoning_style="toggle",
        reasoning_efforts=("low", "medium", "xhigh"),
    ),
    "qwen3.7-plus": OpenCodeModelSpec(
        dialect="messages",
        supports_structured_output=False,
        supported_tool_choices=("auto", "none", "tool"),
        reasoning_style="toggle",
        reasoning_efforts=(),
        max_output_tokens=65536,
    ),
    "gemini-4-argon": OpenCodeModelSpec(
        dialect="generate-content",
        supports_temperature=False,
        supports_top_p=False,
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_efforts=("low", "medium", "high"),
        max_output_tokens=65536,
        context_window=1048576,
    ),
}


def resolve_opencode_model(model: str) -> tuple[str, OpenCodeModelSpec]:
    """Strip prefixes, apply aliases, and return ``(wire_model, spec)``."""
    clean = str(model or "").strip()
    for prefix in ("opencode:", "opencode/", "opencode_go:", "opencode_go/", "oc:", "oc/"):
        if clean.lower().startswith(prefix):
            clean = clean[len(prefix) :]
            break
    wire_model = _OPENCODE_MODEL_ALIASES.get(clean, clean)
    spec = _OPENCODE_MODEL_SPECS.get(wire_model)
    if spec is None:
        low = wire_model.lower()
        if low.startswith("gemini-"):
            spec = OpenCodeModelSpec(dialect="generate-content")
        elif low.startswith("claude-"):
            spec = OpenCodeModelSpec(dialect="messages", reasoning_style="toggle")
        elif low.startswith(("gpt-", "grok-", "muse-")):
            spec = OpenCodeModelSpec(dialect="responses")
        else:
            spec = OpenCodeModelSpec(dialect="chat-completions")
    return wire_model, spec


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
        self.session_id = str(kwargs.get("session_id") or _make_opencode_session_id())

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
        self.base_root = validate_provider_base_url(_normalize_opencode_root(resolved_base, self.plan))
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
            "x-opencode-request": _make_opencode_request_id(),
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
                    pass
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
                    pass

    def _clamp_tool_choice(self, tool_choice: Any, has_tools: bool) -> Any:
        if not has_tools or tool_choice is None:
            return None
        supported = self.model_spec.supported_tool_choices
        if not supported:
            return None
        if isinstance(tool_choice, dict):
            if "tool" in supported:
                return tool_choice
            if "required" in supported:
                return "required"
            return "auto" if "auto" in supported else None
        tc_str = str(tool_choice).strip().lower()
        if tc_str in supported:
            return tc_str
        if tc_str == "required" and "auto" in supported:
            return "auto"
        return "auto" if "auto" in supported else None

    def _clamp_reasoning_effort(self, thinking_level: Optional[str]) -> Optional[str]:
        lvl = str(thinking_level or self.thinking_level or "none").strip().lower()
        if lvl in ("", "none", "off", "disabled"):
            return None
        if not self.model_spec.supports_reasoning:
            return None
        allowed = self.model_spec.reasoning_efforts
        if not allowed:
            return None
        if lvl in allowed:
            return lvl
        fallback_order = {
            "minimal": ("low", "medium"),
            "low": ("medium", "high"),
            "medium": ("low", "high"),
            "high": ("xhigh", "max", "medium"),
            "xhigh": ("high", "max"),
            "max": ("xhigh", "high"),
        }
        for cand in fallback_order.get(lvl, ()):
            if cand in allowed:
                return cand
        return allowed[-1]

    def _compute_cost_telemetry(self, usage_obj: Any) -> tuple[bool, float, str]:
        paid = is_paid_model(self.model, provider="opencode", plan=self.plan)
        if not paid:
            source = "opencode_free" if self.model_spec.is_free else "opencode_go_sub"
            return False, 0.0, source

        raw_cost = None
        billing_source = ""
        if isinstance(usage_obj, dict):
            raw_cost = usage_obj.get("cost")
            billing_source = str(usage_obj.get("billing_source") or "")
            in_tok = int(usage_obj.get("input_tokens") or usage_obj.get("prompt_tokens") or 0)
            out_tok = int(usage_obj.get("output_tokens") or usage_obj.get("completion_tokens") or 0)
            cache_read = int(usage_obj.get("cache_read_input_tokens") or 0)
        else:
            raw_cost = getattr(usage_obj, "cost", None)
            billing_source = str(getattr(usage_obj, "billing_source", "") or "")
            in_tok = int(getattr(usage_obj, "input_tokens", 0) or 0)
            out_tok = int(getattr(usage_obj, "output_tokens", 0) or 0)
            cache_read = int(getattr(usage_obj, "cache_read_input_tokens", 0) or 0)

        if billing_source == "balance" and raw_cost is not None:
            try:
                return True, float(raw_cost), "opencode_zen_balance"
            except TypeError, ValueError:
                pass
        if raw_cost is not None:
            try:
                return True, float(raw_cost), "opencode_zen_reported"
            except TypeError, ValueError:
                pass
        return (
            True,
            float(
                cost_usd(
                    self.model,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cached_tokens=cache_read,
                    provider="opencode",
                )
            ),
            "opencode_zen_estimate",
        )

    def _touch_watchdog(self) -> None:
        watchdog = getattr(self, "_active_watchdog", None)
        if watchdog is not None and hasattr(watchdog, "advance_generation"):
            try:
                watchdog.advance_generation(1)
            except Exception:
                pass

    def _effective_max_tokens(self, max_tokens: Optional[int]) -> int:
        if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0:
            return min(max_tokens, self.model_spec.max_output_tokens)
        return self.max_tokens

    @staticmethod
    def _parse_json_dict(raw: Any) -> dict[str, Any]:
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        return {}

    def _messages_to_openai_wire(self, messages: list[Any], system_prompt: Any) -> list[dict[str, Any]]:
        wire_messages: list[dict[str, Any]] = []
        sys_text = self._format_system_prompt_text(system_prompt)
        if sys_text:
            wire_messages.append({"role": "system", "content": sys_text})

        for msg in messages:
            if not isinstance(msg, dict):
                wire_messages.append({"role": "user", "content": str(msg)})
                continue
            role = str(msg.get("role", "user")).lower()
            if role == "tool":
                wire_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(msg.get("tool_call_id") or ""),
                        "content": str(msg.get("content", "")),
                    }
                )
                continue
            content = msg.get("content", "")
            if msg.get("tool_calls"):
                copied = {k: v for k, v in msg.items() if k not in ("reasoning", "reasoning_signature")}
                if isinstance(content, list):
                    text_parts = [
                        str(blk.get("text", ""))
                        for blk in content
                        if isinstance(blk, dict) and blk.get("type") == "text"
                    ]
                    copied["content"] = "\n".join(p for p in text_parts if p) or None
                wire_messages.append(copied)
            elif isinstance(content, list):
                text_parts: list[str] = []
                tool_calls_out: list[dict[str, Any]] = []
                tool_results_out: list[dict[str, Any]] = []
                for blk in content:
                    if not isinstance(blk, dict):
                        text_parts.append(str(blk))
                        continue
                    btype = blk.get("type")
                    if btype == "text":
                        text_parts.append(str(blk.get("text", "")))
                    elif btype == "tool_use":
                        tool_calls_out.append(
                            {
                                "id": str(blk.get("id", f"call_{secrets.token_hex(4)}")),
                                "type": "function",
                                "function": {
                                    "name": str(blk.get("name", "")),
                                    "arguments": json.dumps(blk.get("input", {})),
                                },
                            }
                        )
                    elif btype == "tool_result":
                        rc = blk.get("content", "")
                        if isinstance(rc, list):
                            rc = "\n".join(str(x.get("text", x)) if isinstance(x, dict) else str(x) for x in rc)
                        tool_results_out.append(
                            {
                                "role": "tool",
                                "tool_call_id": str(blk.get("tool_use_id", "")),
                                "content": str(rc),
                            }
                        )
                if text_parts or tool_calls_out:
                    item: dict[str, Any] = {"role": role, "content": "\n".join(p for p in text_parts if p) or None}
                    if tool_calls_out:
                        item["tool_calls"] = tool_calls_out
                    wire_messages.append(item)
                if tool_results_out:
                    wire_messages.extend(tool_results_out)
            else:
                copied = dict(msg)
                copied.pop("reasoning", None)
                copied.pop("reasoning_signature", None)
                wire_messages.append(copied)
        return wire_messages

    def _messages_to_anthropic_wire(self, messages: list[Any]) -> list[dict[str, Any]]:
        wire_messages: list[dict[str, Any]] = []
        for msg in messages:
            if not isinstance(msg, dict):
                wire_messages.append({"role": "user", "content": str(msg)})
                continue
            role = str(msg.get("role", "user")).lower()
            if role == "system":
                continue
            if role == "tool":
                tr_block = {
                    "type": "tool_result",
                    "tool_use_id": str(msg.get("tool_call_id") or ""),
                    "content": str(msg.get("content", "")),
                }
                if (
                    wire_messages
                    and wire_messages[-1].get("role") == "user"
                    and isinstance(wire_messages[-1].get("content"), list)
                ):
                    wire_messages[-1]["content"].append(tr_block)
                else:
                    wire_messages.append({"role": "user", "content": [tr_block]})
                continue
            content = msg.get("content", "")
            if msg.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if isinstance(content, list):
                    for blk in content:
                        if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
                            blocks.append({"type": "text", "text": str(blk["text"])})
                elif content:
                    blocks.append({"type": "text", "text": str(content)})
                for tc in msg["tool_calls"]:
                    fn = tc.get("function", {}) if isinstance(tc, dict) else {}
                    fn_name = str(fn.get("name", ""))
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": str(tc.get("id") or f"call_{secrets.token_hex(4)}"),
                            "name": fn_name,
                            "input": self._parse_json_dict(fn.get("arguments", {})),
                        }
                    )
                wire_messages.append({"role": "assistant", "content": blocks})
            elif isinstance(content, list):
                cleaned: list[dict[str, Any]] = []
                for blk in content:
                    if isinstance(blk, dict):
                        b = dict(blk)
                        if b.get("type") == "thinking":
                            if not b.get("signature"):
                                continue
                        cleaned.append(b)
                    else:
                        cleaned.append({"type": "text", "text": str(blk)})
                if cleaned:
                    wire_messages.append({"role": role, "content": cleaned})
            else:
                wire_messages.append({"role": role, "content": str(content)})
        return wire_messages

    def _messages_to_gemini_wire(self, messages: list[Any]) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        tool_names_by_id: dict[str, str] = {}
        for msg in messages:
            if not isinstance(msg, dict):
                contents.append({"role": "user", "parts": [{"text": str(msg)}]})
                continue
            raw_role = str(msg.get("role", "user")).lower()
            if raw_role == "system":
                continue
            if raw_role == "tool":
                call_id = str(msg.get("tool_call_id") or "")
                fn_name = str(msg.get("name") or tool_names_by_id.get(call_id) or call_id or "tool")
                part = {"functionResponse": {"name": fn_name, "response": {"result": str(msg.get("content", ""))}}}
                if contents and contents[-1].get("role") == "user":
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
                continue

            role = "model" if raw_role in ("assistant", "model") else "user"
            content = msg.get("content", "")
            parts: list[dict[str, Any]] = []
            if isinstance(content, list):
                for blk in content:
                    if not isinstance(blk, dict):
                        parts.append({"text": str(blk)})
                        continue
                    btype = blk.get("type")
                    if btype == "text" and blk.get("text"):
                        parts.append({"text": str(blk["text"])})
                    elif btype == "tool_use":
                        tname = str(blk.get("name", ""))
                        tid = str(blk.get("id", ""))
                        if tid and tname:
                            tool_names_by_id[tid] = tname
                        parts.append({"functionCall": {"name": tname, "args": blk.get("input", {})}})
                    elif btype == "tool_result":
                        tid = str(blk.get("tool_use_id", ""))
                        tname = str(blk.get("name") or tool_names_by_id.get(tid) or tid or "tool")
                        rc = blk.get("content", "")
                        if isinstance(rc, list):
                            rc = "\n".join(str(x.get("text", x)) if isinstance(x, dict) else str(x) for x in rc)
                        parts.append({"functionResponse": {"name": tname, "response": {"result": str(rc)}}})
            elif content:
                parts.append({"text": str(content)})

            for tc in msg.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function", {})
                tname = str(fn.get("name", ""))
                tid = str(tc.get("id", ""))
                if tid and tname:
                    tool_names_by_id[tid] = tname
                parts.append({"functionCall": {"name": tname, "args": self._parse_json_dict(fn.get("arguments", {}))}})

            if parts:
                contents.append({"role": role, "parts": parts})
        return contents

    async def _dispatch_chat_completions(
        self,
        *,
        messages: list[Any],
        system_prompt: Any = None,
        tools: Optional[list[Any]] = None,
        tool_choice: Any = None,
        response_format: Optional[dict[str, Any]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        thinking_level: Optional[str] = None,
        on_delta: Optional[Any] = None,
        task_name: str = "opencode_chat",
    ) -> MockResponse:
        client = self._get_openai_client()
        if client is None:
            raise APIStatusError(status=401, message="OPENCODE_API_KEY is missing.", url=f"{self.base_root}/openai/v1")

        wire_messages = self._messages_to_openai_wire(messages, system_prompt)
        eff_max_tokens = self._effective_max_tokens(max_tokens)
        eff_thinking = thinking_level if thinking_level is not None else self.thinking_level

        req_kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": wire_messages,
            "max_tokens": eff_max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
            "extra_headers": self._default_headers(),
        }
        if self.model_spec.supports_temperature and temperature is not None:
            req_kwargs["temperature"] = float(temperature)
        elif self.model_spec.supports_temperature and getattr(self, "default_temperature", None) is not None:
            req_kwargs["temperature"] = float(self.default_temperature)

        if tools:
            req_kwargs["tools"] = ToolSchemaNormalizer.to_openai(tools)
            clamped_tc = self._clamp_tool_choice(tool_choice, True)
            if clamped_tc is not None:
                req_kwargs["tool_choice"] = clamped_tc

        if response_format and self.model_spec.supports_structured_output:
            req_kwargs["response_format"] = response_format

        effort = self._clamp_reasoning_effort(eff_thinking)
        if effort and self.model_spec.reasoning_style == "effort":
            req_kwargs["reasoning_effort"] = effort
        elif self.model_spec.reasoning_style == "toggle" and str(eff_thinking).lower() not in (
            "",
            "none",
            "off",
            "disabled",
        ):
            req_kwargs["extra_body"] = {"thinking": {"type": "enabled"}}

        stream_cfg = self._build_stream_config()
        start_ts = time.monotonic()
        last_event_time = start_ts
        is_first_chunk = True
        chunks_received = 0
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_acc: dict[int, dict[str, str]] = {}
        finish_reason = "stop"
        in_tok = 0
        out_tok = 0
        cache_read = 0
        raw_cost = None
        billing_source = ""

        stream = await asyncio.wait_for(
            client.chat.completions.create(**req_kwargs), timeout=stream_cfg.first_chunk_timeout
        )
        stream_iter = stream.__aiter__()
        try:
            while True:
                effective_timeout = stream_cfg.first_chunk_timeout if is_first_chunk else stream_cfg.idle_timeout
                try:
                    chunk = await asyncio.wait_for(stream_iter.__anext__(), timeout=effective_timeout)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    now = time.monotonic()
                    timeout_type = "first chunk" if is_first_chunk else "idle"
                    raise StreamTimeoutError(
                        f"OpenCode streaming {timeout_type} timeout ({effective_timeout:.0f}s) "
                        f"for {self.model} after {chunks_received} chunks",
                        idle_seconds=now - last_event_time,
                        chunks_received=chunks_received,
                    )

                now = time.monotonic()
                if (now - start_ts) > stream_cfg.safety_timeout:
                    raise StreamSafetyTimeoutError(
                        f"OpenCode stream safety timeout {stream_cfg.safety_timeout:.0f}s exceeded for {self.model}",
                        idle_seconds=now - last_event_time,
                        chunks_received=chunks_received,
                    )

                last_event_time = now
                chunks_received += 1
                is_first_chunk = False
                self._touch_watchdog()
                usage = getattr(chunk, "usage", None)
                if usage is not None:
                    in_tok = int(getattr(usage, "prompt_tokens", 0) or getattr(usage, "input_tokens", 0) or in_tok)
                    out_tok = int(
                        getattr(usage, "completion_tokens", 0) or getattr(usage, "output_tokens", 0) or out_tok
                    )
                    details = getattr(usage, "prompt_tokens_details", None)
                    if details is not None:
                        cache_read = int(getattr(details, "cached_tokens", 0) or cache_read)
                    u_extra = getattr(usage, "model_extra", None) or {}
                    c_extra = getattr(chunk, "model_extra", None) or {}
                    raw_cost = getattr(usage, "cost", None)
                    if raw_cost is None:
                        raw_cost = u_extra.get("cost", c_extra.get("cost", raw_cost))
                    b_src = (
                        getattr(usage, "billing_source", None)
                        or u_extra.get("billing_source")
                        or c_extra.get("billing_source")
                    )
                    if b_src:
                        billing_source = str(b_src)

                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                ch0 = choices[0]
                if getattr(ch0, "finish_reason", None):
                    finish_reason = str(ch0.finish_reason)
                delta = getattr(ch0, "delta", None)
                if delta is None:
                    continue
                c_delta = getattr(delta, "content", None)
                if c_delta:
                    text_parts.append(str(c_delta))
                    if on_delta is not None:
                        on_delta(str(c_delta))
                r_delta = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                if r_delta:
                    reasoning_parts.append(str(r_delta))
                tc_deltas = getattr(delta, "tool_calls", None) or []
                for tc in tc_deltas:
                    idx = int(getattr(tc, "index", 0) or 0)
                    slot = tool_acc.setdefault(idx, {"id": "", "name": "", "args": ""})
                    if getattr(tc, "id", None):
                        slot["id"] = str(tc.id)
                    fn = getattr(tc, "function", None)
                    if fn is not None:
                        if getattr(fn, "name", None):
                            slot["name"] += str(fn.name)
                        if getattr(fn, "arguments", None):
                            slot["args"] += str(fn.arguments)
        finally:
            import inspect

            for closer in (
                getattr(getattr(stream, "response", None), "aclose", None),
                getattr(stream, "aclose", None),
                getattr(stream, "close", None),
            ):
                if callable(closer):
                    try:
                        res = closer()
                        if inspect.isawaitable(res):
                            await res
                        break
                    except Exception:
                        pass

        blocks: list[MockBlock] = []
        full_reasoning = "".join(reasoning_parts)
        if full_reasoning:
            blocks.append(MockBlock(type="thinking", thinking=full_reasoning, text=full_reasoning))
        full_text = "".join(text_parts)
        if full_text:
            blocks.append(MockBlock(type="text", text=full_text))
        for idx in sorted(tool_acc.keys()):
            slot = tool_acc[idx]
            try:
                parsed_args = json.loads(slot["args"]) if slot["args"].strip() else {}
            except Exception:
                parsed_args = {}
            blocks.append(
                MockBlock(
                    type="tool_use",
                    id=slot["id"] or f"call_{idx}",
                    name=slot["name"],
                    input=parsed_args if isinstance(parsed_args, dict) else {},
                )
            )
        if any(b.type == "tool_use" for b in blocks) and finish_reason in ("stop", ""):
            finish_reason = "tool_calls"

        stop_reason = (
            "tool_use" if finish_reason == "tool_calls" else ("max_tokens" if finish_reason == "length" else "end_turn")
        )
        paid, cost_val, cost_src = self._compute_cost_telemetry(
            {
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "cache_read_input_tokens": cache_read,
                "cost": raw_cost,
                "billing_source": billing_source,
            }
        )
        latency_ms = int((time.monotonic() - start_ts) * 1000)
        await self._save_token_usage(
            model_name=self.model,
            task_name=task_name,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cache_read,
            execution_time_ms=latency_ms,
            exact_cost=cost_val,
            cost_source=cost_src,
            is_paid=paid,
        )
        resp = MockResponse(
            content=blocks,
            stop_reason=stop_reason,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cache_read,
        )
        resp.is_paid = paid
        return resp

    async def _dispatch_responses(
        self,
        *,
        messages: list[Any],
        system_prompt: Any = None,
        tools: Optional[list[Any]] = None,
        tool_choice: Any = None,
        response_format: Optional[dict[str, Any]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        thinking_level: Optional[str] = None,
        on_delta: Optional[Any] = None,
        task_name: str = "opencode_responses",
    ) -> MockResponse:
        if not self.api_key:
            raise APIStatusError(
                status=401, message="OPENCODE_API_KEY is missing.", url=f"{self.base_root}/openai/v1/responses"
            )
        start_ts = time.monotonic()
        clamped_tc = self._clamp_tool_choice(tool_choice, bool(tools))
        eff_max_tokens = self._effective_max_tokens(max_tokens)
        eff_thinking = thinking_level if thinking_level is not None else self.thinking_level
        effort = self._clamp_reasoning_effort(eff_thinking) or "none"
        payload = build_responses_payload(
            model=self.model,
            messages=messages,
            system_prompt=self._format_system_prompt_text(system_prompt) or None,
            tools=tools,
            tool_choice=clamped_tc,
            thinking_level=effort,
            prompt_cache_key=self.session_id,
            response_format=response_format if self.model_spec.supports_structured_output else None,
            temperature=(
                temperature
                if self.model_spec.supports_temperature and temperature is not None
                else (self.default_temperature if self.model_spec.supports_temperature else None)
            ),
            max_output_tokens=eff_max_tokens,
            is_codex_backend=False,
        )
        headers = {
            **self._default_headers(),
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        }
        url = f"{self.base_root}/openai/v1/responses"
        stream_res, stream_state = await execute_responses_request(
            url=url,
            headers=headers,
            payload=payload,
            stream_config=self._build_stream_config(),
            model_name=self.model,
            touch_callback=self._touch_watchdog,
            on_delta=on_delta,
        )
        usage_dict = stream_res.usage or {}
        paid, cost_val, cost_src = self._compute_cost_telemetry(usage_dict)
        resp = stream_result_to_mock_response(stream_res, stream_state=stream_state)
        resp.is_paid = paid
        latency_ms = int((time.monotonic() - start_ts) * 1000)
        await self._save_token_usage(
            model_name=self.model,
            task_name=task_name,
            input_tokens=resp.input_tokens,
            output_tokens=resp.output_tokens,
            cached_tokens=resp.cached_tokens,
            thinking_tokens=resp.thinking_tokens,
            execution_time_ms=latency_ms,
            exact_cost=cost_val,
            cost_source=cost_src,
            is_paid=paid,
        )
        return resp

    async def _dispatch_messages(
        self,
        *,
        messages: list[Any],
        system_prompt: Any = None,
        tools: Optional[list[Any]] = None,
        tool_choice: Any = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        thinking_level: Optional[str] = None,
        on_delta: Optional[Any] = None,
        task_name: str = "opencode_messages",
    ) -> MockResponse:
        client = self._get_anthropic_client()
        if client is None:
            raise APIStatusError(
                status=401, message="OPENCODE_API_KEY is missing.", url=f"{self.base_root}/anthropic/v1/messages"
            )

        wire_messages = self._messages_to_anthropic_wire(messages)
        eff_max_tokens = self._effective_max_tokens(max_tokens)
        eff_thinking = thinking_level if thinking_level is not None else self.thinking_level

        req_kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": wire_messages,
            "max_tokens": eff_max_tokens,
            "extra_headers": self._default_headers(),
        }
        formatted_sys = self._format_anthropic_system_payload(system_prompt)
        if formatted_sys:
            req_kwargs["system"] = formatted_sys
        effort = self._clamp_reasoning_effort(eff_thinking)
        if effort and self.model_spec.supports_reasoning:
            budget = {"low": 2048, "medium": 4096, "high": 10000, "xhigh": 16000, "max": 32000}.get(effort, 4096)
            req_kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget}
            req_kwargs["max_tokens"] = min(max(eff_max_tokens, budget + 1024), self.model_spec.max_output_tokens)
        elif self.model_spec.supports_temperature and temperature is not None:
            req_kwargs["temperature"] = float(temperature)
        elif self.model_spec.supports_temperature and getattr(self, "default_temperature", None) is not None:
            req_kwargs["temperature"] = float(self.default_temperature)
        if tools:
            req_kwargs["tools"] = ToolSchemaNormalizer.to_anthropic(tools)
            clamped_tc = self._clamp_tool_choice(tool_choice, True)
            if clamped_tc in ("auto", "none"):
                req_kwargs["tool_choice"] = {"type": clamped_tc}
            elif clamped_tc == "required":
                req_kwargs["tool_choice"] = {"type": "any"}
            elif isinstance(clamped_tc, dict):
                req_kwargs["tool_choice"] = clamped_tc

        stream_cfg = self._build_stream_config()
        start_ts = time.monotonic()
        last_event_time = start_ts
        is_first_chunk = True
        chunks_received = 0
        blocks: list[MockBlock] = []
        reasoning_parts: list[str] = []
        in_tok = 0
        out_tok = 0
        cache_read = 0
        raw_cost = None
        billing_source = ""
        stop_reason = "end_turn"

        async with asyncio.timeout(stream_cfg.safety_timeout):
            async with client.messages.stream(**req_kwargs) as stream:
                stream_iter = stream.__aiter__()
                while True:
                    effective_timeout = stream_cfg.first_chunk_timeout if is_first_chunk else stream_cfg.idle_timeout
                    try:
                        event = await asyncio.wait_for(stream_iter.__anext__(), timeout=effective_timeout)
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError:
                        now = time.monotonic()
                        timeout_type = "first chunk" if is_first_chunk else "idle"
                        raise StreamTimeoutError(
                            f"OpenCode Anthropic streaming {timeout_type} timeout ({effective_timeout:.0f}s) "
                            f"for {self.model} after {chunks_received} events",
                            idle_seconds=now - last_event_time,
                            chunks_received=chunks_received,
                        )

                    now = time.monotonic()
                    if (now - start_ts) > stream_cfg.safety_timeout:
                        raise StreamSafetyTimeoutError(
                            f"OpenCode Anthropic stream safety timeout {stream_cfg.safety_timeout:.0f}s exceeded for {self.model}",
                            idle_seconds=now - last_event_time,
                            chunks_received=chunks_received,
                        )
                    last_event_time = now
                    chunks_received += 1
                    is_first_chunk = False
                    self._touch_watchdog()
                    etype = getattr(event, "type", "")
                    if etype == "content_block_delta":
                        delta = getattr(event, "delta", None)
                        dtype = getattr(delta, "type", "") if delta is not None else ""
                        if dtype == "text_delta":
                            txt = str(getattr(delta, "text", ""))
                            if txt and on_delta is not None:
                                on_delta(txt)
                        elif dtype == "thinking_delta":
                            thk = str(getattr(delta, "thinking", ""))
                            if thk:
                                reasoning_parts.append(thk)
                final_msg = await asyncio.wait_for(stream.get_final_message(), timeout=stream_cfg.idle_timeout)
                stop_reason = str(getattr(final_msg, "stop_reason", None) or "end_turn")
                has_thinking_blk = False
                for blk in getattr(final_msg, "content", []) or []:
                    btype = getattr(blk, "type", "")
                    if btype == "thinking":
                        thk_txt = str(getattr(blk, "thinking", "") or "")
                        if thk_txt:
                            has_thinking_blk = True
                            blocks.append(
                                MockBlock(
                                    type="thinking",
                                    thinking=thk_txt,
                                    text=thk_txt,
                                    signature=str(getattr(blk, "signature", "") or ""),
                                )
                            )
                    elif btype == "text":
                        blocks.append(MockBlock(type="text", text=str(getattr(blk, "text", ""))))
                    elif btype == "tool_use":
                        blocks.append(
                            MockBlock(
                                type="tool_use",
                                id=str(getattr(blk, "id", "")),
                                name=str(getattr(blk, "name", "")),
                                input=dict(getattr(blk, "input", {}) or {}),
                            )
                        )
                if not has_thinking_blk and reasoning_parts:
                    full_thk = "".join(reasoning_parts)
                    blocks.insert(0, MockBlock(type="thinking", thinking=full_thk, text=full_thk))
                usage = getattr(final_msg, "usage", None)
                if usage is not None:
                    in_tok = int(getattr(usage, "input_tokens", 0) or 0)
                    out_tok = int(getattr(usage, "output_tokens", 0) or 0)
                    cache_read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
                    raw_cost = getattr(usage, "cost", None)
                    billing_source = str(getattr(usage, "billing_source", "") or "")

        paid, cost_val, cost_src = self._compute_cost_telemetry(
            {
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "cache_read_input_tokens": cache_read,
                "cost": raw_cost,
                "billing_source": billing_source,
            }
        )
        latency_ms = int((time.monotonic() - start_ts) * 1000)
        await self._save_token_usage(
            model_name=self.model,
            task_name=task_name,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cache_read,
            execution_time_ms=latency_ms,
            exact_cost=cost_val,
            cost_source=cost_src,
            is_paid=paid,
            input_is_uncached=True,
        )
        resp = MockResponse(
            content=blocks,
            stop_reason=stop_reason,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cache_read,
        )
        resp.is_paid = paid
        return resp

    async def _dispatch_generate_content(
        self,
        *,
        messages: list[Any],
        system_prompt: Any = None,
        tools: Optional[list[Any]] = None,
        tool_choice: Any = None,
        response_format: Optional[dict[str, Any]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        thinking_level: Optional[str] = None,
        on_delta: Optional[Any] = None,
        task_name: str = "opencode_gemini",
    ) -> MockResponse:
        if not self.api_key:
            raise APIStatusError(
                status=401,
                message="OPENCODE_API_KEY is missing.",
                url=f"{self.base_root}/google/v1beta/models/{self.model}:streamGenerateContent",
            )

        contents = self._messages_to_gemini_wire(messages)
        eff_max_tokens = self._effective_max_tokens(max_tokens)
        eff_thinking = thinking_level if thinking_level is not None else self.thinking_level

        gen_config: dict[str, Any] = {"maxOutputTokens": eff_max_tokens}
        if self.model_spec.supports_temperature and temperature is not None:
            gen_config["temperature"] = float(temperature)
        elif self.model_spec.supports_temperature and getattr(self, "default_temperature", None) is not None:
            gen_config["temperature"] = float(self.default_temperature)
        effort = self._clamp_reasoning_effort(eff_thinking)
        if effort:
            gen_config["thinkingConfig"] = {"thinkingLevel": GEMINI_THINKING_LEVEL_MAP.get(effort, "MEDIUM")}
        if response_format and self.model_spec.supports_structured_output:
            gen_config["responseMimeType"] = "application/json"
            schema = response_format.get("json_schema", {}).get("schema") if isinstance(response_format, dict) else None
            if isinstance(schema, dict):
                gen_config["responseSchema"] = _sanitize_schema_for_gemini(schema)

        payload: dict[str, Any] = {"contents": contents, "generationConfig": gen_config}
        sys_text = self._format_system_prompt_text(system_prompt)
        if sys_text:
            payload["systemInstruction"] = {"parts": [{"text": sys_text}]}
        if tools:
            payload["tools"] = ToolSchemaNormalizer.to_gemini(tools)
            clamped_tc = self._clamp_tool_choice(tool_choice, True)
            if clamped_tc in ("auto", "none", "required"):
                mode_map = {"auto": "AUTO", "none": "NONE", "required": "ANY"}
                payload["toolConfig"] = {"functionCallingConfig": {"mode": mode_map[clamped_tc]}}

        url = f"{self.base_root}/google/v1beta/models/{self.model}:streamGenerateContent?alt=sse"
        headers = {
            **self._default_headers(),
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }

        last_block_err: Optional[str] = None

        def _parse(chunk: dict, result: StreamResult) -> bool:
            nonlocal last_block_err
            block_err = _check_gemini_block(chunk)
            if block_err and block_err != "empty_candidates":
                last_block_err = block_err
            prev_len = len(result.text)
            done = _gemini_stream_parser(chunk, result)
            self._touch_watchdog()
            if on_delta is not None and len(result.text) > prev_len:
                on_delta(result.text[prev_len:])
            return done

        start_ts = time.monotonic()
        res = await streaming_request(
            url=url,
            headers=headers,
            payload=payload,
            parser=_parse,
            config=self._build_stream_config(),
            model_name=self.model,
            touch_callback=self._touch_watchdog,
        )
        if last_block_err and not res.text and not res.tool_calls:
            raise APIStatusError(status=400, message=f"Gemini stream blocked: {last_block_err}", url=url)

        blocks: list[MockBlock] = []
        if res.text:
            blocks.append(MockBlock(type="text", text=res.text))
        for idx, tc in enumerate(res.tool_calls):
            blocks.append(
                MockBlock(
                    type="tool_use",
                    id=f"call_{idx}_{secrets.token_hex(4)}",
                    name=str(tc.get("name", "")),
                    input=dict(tc.get("args", {}) or {}),
                )
            )
        usage_meta = res.usage or {}
        in_tok = int(usage_meta.get("promptTokenCount", 0) or 0)
        out_tok = int(usage_meta.get("candidatesTokenCount", 0) or 0)
        cache_read = int(usage_meta.get("cachedContentTokenCount", 0) or 0)
        paid, cost_val, cost_src = self._compute_cost_telemetry(
            {
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "cache_read_input_tokens": cache_read,
                "cost": usage_meta.get("cost"),
                "billing_source": usage_meta.get("billing_source", ""),
            }
        )
        latency_ms = int((time.monotonic() - start_ts) * 1000)
        await self._save_token_usage(
            model_name=self.model,
            task_name=task_name,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cache_read,
            execution_time_ms=latency_ms,
            exact_cost=cost_val,
            cost_source=cost_src,
            is_paid=paid,
        )
        stop_reason = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
        resp = MockResponse(
            content=blocks,
            stop_reason=stop_reason,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cache_read,
        )
        resp.is_paid = paid
        return resp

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
        if dialect == "responses":
            return await self._dispatch_responses(
                messages=messages,
                system_prompt=system_prompt,
                tools=tools,
                tool_choice=tool_choice,
                response_format=response_format,
                temperature=temperature,
                max_tokens=max_tokens,
                thinking_level=thinking_level,
                on_delta=on_delta,
                task_name=task_name,
            )
        if dialect == "messages":
            return await self._dispatch_messages(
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
        if dialect == "generate-content":
            return await self._dispatch_generate_content(
                messages=messages,
                system_prompt=system_prompt,
                tools=tools,
                tool_choice=tool_choice,
                response_format=response_format,
                temperature=temperature,
                max_tokens=max_tokens,
                thinking_level=thinking_level,
                on_delta=on_delta,
                task_name=task_name,
            )
        return await self._dispatch_chat_completions(
            messages=messages,
            system_prompt=system_prompt,
            tools=tools,
            tool_choice=tool_choice,
            response_format=response_format,
            temperature=temperature,
            max_tokens=max_tokens,
            thinking_level=thinking_level,
            on_delta=on_delta,
            task_name=task_name,
        )

    @staticmethod
    def _format_system_prompt_text(system_prompt: Any) -> str:
        """Flatten strings, (static, dynamic) tuples, or dict blocks cleanly without JSON-dumping tuples."""
        return _flatten_system_prompt(system_prompt).strip()

    @staticmethod
    def _format_anthropic_system_payload(system_prompt: Any) -> Any:
        """Preserve Anthropic ephemeral cache blocks for 2-tuple/list prompts, else flatten cleanly."""
        if not system_prompt:
            return None
        if isinstance(system_prompt, list) and all(isinstance(b, dict) for b in system_prompt):
            return system_prompt
        if isinstance(system_prompt, tuple):
            blocks: list[dict[str, Any]] = []
            for idx, part in enumerate(system_prompt):
                txt = _flatten_system_prompt(part).strip()
                if not txt:
                    continue
                blk: dict[str, Any] = {"type": "text", "text": txt}
                if idx == 0:
                    blk["cache_control"] = {"type": "ephemeral"}
                blocks.append(blk)
            return blocks or None
        return _flatten_system_prompt(system_prompt).strip() or None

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
        sys_text = self._format_system_prompt_text(system_prompt)
        schema_hint = f"\nReturn ONLY valid JSON matching schema '{schema_name}':\n{json.dumps(json_schema)}"
        eff_sys = f"{sys_text}\n{schema_hint}".strip() if sys_text else schema_hint.strip()

        if self.model_spec.supports_structured_output and self.model_spec.dialect in (
            "chat-completions",
            "responses",
            "generate-content",
        ):
            is_openai_dialect = self.model_spec.dialect in ("chat-completions", "responses")
            strict_ok = is_openai_dialect and can_use_strict_schema(json_schema)
            final_schema = make_openai_strict_schema(json_schema) if is_openai_dialect else json_schema
            response_format = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": strict_ok, "schema": final_schema},
            }
            try:
                resp = await self._generate_raw(
                    messages=[{"role": "user", "content": user_message}],
                    system_prompt=system_prompt,
                    response_format=response_format,
                    temperature=temperature,
                    task_name=task_name,
                    **kwargs,
                )
            except APIStatusError as exc:
                if exc.status not in (400, 422):
                    raise
                logger.warning(
                    "[OpenCode:%s] Structured response_format rejected (%s); falling back to prompt-only JSON.",
                    self.model,
                    exc.status,
                )
                resp = await self._generate_raw(
                    messages=[{"role": "user", "content": user_message}],
                    system_prompt=eff_sys,
                    temperature=temperature,
                    task_name=task_name,
                    **kwargs,
                )
        else:
            resp = await self._generate_raw(
                messages=[{"role": "user", "content": user_message}],
                system_prompt=eff_sys,
                temperature=temperature,
                task_name=task_name,
                **kwargs,
            )

        text = self._extract_text_from_response(resp)
        parsed = extract_and_parse_json(text)
        if isinstance(parsed, dict) and parsed:
            return parsed, resp.usage

        # Deterministic 1-shot micro-repair when model emitted malformed JSON or empty object
        repair_prompt = (
            f"Original request:\n{user_message}\n\n"
            f"Previous invalid output:\n{(text or '<empty>')[:1200]}\n\n"
            f"Validation error: output was not a valid non-empty JSON object matching schema '{schema_name}'.\n"
            f"Schema:\n{json.dumps(json_schema)}\n\n"
            "Return ONLY a syntactically valid raw JSON object (no markdown fences or commentary)."
        )
        repair_resp = await self._generate_raw(
            messages=[{"role": "user", "content": repair_prompt}],
            system_prompt=sys_text or None,
            temperature=0.0,
            task_name=f"{task_name}_repair",
            **kwargs,
        )
        repaired_text = self._extract_text_from_response(repair_resp)
        repaired = extract_and_parse_json(repaired_text) or {}
        return (repaired if isinstance(repaired, dict) else {}), repair_resp.usage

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
