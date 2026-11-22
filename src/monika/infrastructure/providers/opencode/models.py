"""OpenCode Go / Zen model specs, aliases, URL normalization, parameter clamping, and cost telemetry."""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Any, Optional

from monika.core.analytics.pricing import cost_usd, is_paid_model

DEFAULT_OPENCODE_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_OPENCODE_GO_ROOT = "https://opencode.ai/inference/go"
DEFAULT_OPENCODE_ZEN_ROOT = "https://opencode.ai/inference/zen"


def make_opencode_session_id() -> str:
    ts_hex = f"{int(time.time() * 1000) & 0xFFFFFFFFFFFF:012x}"
    return f"ses_{ts_hex}{secrets.token_hex(7)}"


def make_opencode_request_id() -> str:
    return f"msg_{secrets.token_hex(12)}"


def normalize_opencode_root(raw_url: str, plan: str) -> str:
    """Strip dialect-specific suffixes to obtain the OpenCode root URL."""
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
    reasoning_style: str = "effort"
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


def clamp_tool_choice(spec: OpenCodeModelSpec, tool_choice: Any, has_tools: bool) -> Any:
    """Clamp tool_choice against model spec supported modes."""
    if not has_tools or tool_choice is None or not spec.supported_tool_choices:
        return None
    supported = spec.supported_tool_choices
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


def clamp_reasoning_effort(
    spec: OpenCodeModelSpec,
    default_thinking_level: Optional[str],
    thinking_level: Optional[str],
) -> Optional[str]:
    """Clamp requested reasoning effort to the nearest mode supported by spec."""
    lvl = str(thinking_level or default_thinking_level or "none").strip().lower()
    if lvl in ("", "none", "off", "disabled") or not spec.supports_reasoning or not spec.reasoning_efforts:
        return None
    allowed = spec.reasoning_efforts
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


def compute_cost_telemetry(
    model: str,
    plan: str,
    spec_is_free: bool,
    usage_obj: Any,
) -> tuple[bool, float, str]:
    """Compute (is_paid, exact_cost, cost_source) from usage metadata and pricing catalog."""
    paid = is_paid_model(model, provider="opencode", plan=plan)
    if not paid:
        return False, 0.0, ("opencode_free" if spec_is_free else "opencode_go_sub")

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
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")
    if raw_cost is not None:
        try:
            return True, float(raw_cost), "opencode_zen_reported"
        except TypeError, ValueError:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")
    est = float(
        cost_usd(model, input_tokens=in_tok, output_tokens=out_tok, cached_tokens=cache_read, provider="opencode")
    )
    return True, est, "opencode_zen_estimate"


__all__ = [
    "DEFAULT_OPENCODE_BASE_URL",
    "DEFAULT_OPENCODE_GO_ROOT",
    "DEFAULT_OPENCODE_ZEN_ROOT",
    "OpenCodeModelSpec",
    "_OPENCODE_MODEL_ALIASES",
    "_OPENCODE_MODEL_SPECS",
    "clamp_reasoning_effort",
    "clamp_tool_choice",
    "compute_cost_telemetry",
    "make_opencode_request_id",
    "make_opencode_session_id",
    "normalize_opencode_root",
    "resolve_opencode_model",
]
