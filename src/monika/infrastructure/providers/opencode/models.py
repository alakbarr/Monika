"""OpenCode v2 Console / Go / Free model specs, aliases, URL normalization, parameter clamping, and cost telemetry."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import secrets
import time
from typing import Any, Optional

from monika.core.analytics.pricing import cost_usd, is_paid_model

DEFAULT_OPENCODE_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_OPENCODE_GO_ROOT = "https://opencode.ai/inference/go"
DEFAULT_OPENCODE_ZEN_ROOT = "https://opencode.ai/inference"

_CONSOLE_UNALIAS_MODELS: frozenset[str] = frozenset({"muse-spark-1.2", "muse-spark-1.3"})


def make_opencode_session_id() -> str:
    ts_hex = f"{int(time.time() * 1000) & 0xFFFFFFFFFFFF:012x}"
    return f"ses_{ts_hex}{secrets.token_hex(7)}"


def make_opencode_request_id() -> str:
    return f"msg_{secrets.token_hex(12)}"


def normalize_opencode_root(raw_url: str, plan: str) -> str:
    """Strip dialect-specific suffixes to obtain the OpenCode root URL."""
    url = (raw_url or "").strip().rstrip("/")
    plan_norm = str(plan or "").strip().lower()
    if not url:
        return DEFAULT_OPENCODE_ZEN_ROOT if plan_norm in ("zen", "console", "free") else DEFAULT_OPENCODE_GO_ROOT
    for suffix in (
        "/openai/v1/chat/completions",
        "/openai/v1/responses",
        "/openai/v1/decisions",
        "/openai/v1/embeddings",
        "/openai/v1",
        "/anthropic/v1/messages",
        "/anthropic/v1",
        "/anthropic",
        "/google/v1beta",
        "/systemone/v1/systemone",
        "/systemone/v1",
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
    zdr: bool = True
    deprecated: bool = False


_OPENCODE_MODEL_ALIASES: dict[str, str] = {
    "gemini-4-argon-contributor": "gemini-4-argon",
    "claude-haiku-5.5": "claude-haiku-5-5",
    "muse-spark-1.3": "muse-spark-1.3-contributor",
    "muse-spark-1.2": "muse-spark-1.2-contributor",
}

_OPENCODE_MODEL_SPECS: dict[str, OpenCodeModelSpec] = {
    # ── OpenCode Free Tier Chat Models (v2 ACP keyless; ZDR prioritized first) ──
    "deepseek-v4.1-flash-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_efforts=("low", "high", "max"),
        reasoning_field="reasoning_content",
        max_output_tokens=32000,
        context_window=200000,
        is_free=True,
        zdr=True,
    ),
    "hy4-flash-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_efforts=("none", "high"),
        max_output_tokens=65536,
        context_window=1048576,
        is_free=True,
        zdr=True,
    ),
    "beam-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_efforts=("low", "medium", "high", "xhigh", "max"),
        reasoning_field="reasoning_content",
        max_output_tokens=131072,
        context_window=1048576,
        is_free=True,
        zdr=False,
    ),
    "big-pickle": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto",),
        reasoning_efforts=("low", "high", "max"),
        reasoning_field="reasoning_content",
        max_output_tokens=32000,
        context_window=200000,
        is_free=True,
        zdr=False,
    ),
    "flint-40b-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto",),
        reasoning_efforts=("low", "medium", "high", "xhigh", "max"),
        reasoning_field="reasoning_content",
        max_output_tokens=65536,
        context_window=262144,
        is_free=True,
        zdr=False,
    ),
    "iceman-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_style="none",
        reasoning_efforts=(),
        max_output_tokens=131072,
        context_window=262144,
        is_free=True,
        zdr=False,
    ),
    "mimo-v2.6-flash-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=("auto",),
        reasoning_style="none",
        reasoning_efforts=(),
        reasoning_field="reasoning_content",
        max_output_tokens=32000,
        context_window=200000,
        is_free=True,
        zdr=False,
    ),
    "nemotron-3.5-lightning-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto",),
        reasoning_efforts=("low", "medium", "high"),
        reasoning_field="reasoning_content",
        max_output_tokens=262144,
        context_window=262144,
        is_free=True,
        zdr=False,
    ),
    "nemotron-3.5-super-vl-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=("auto",),
        reasoning_efforts=("none", "minimal", "low", "medium", "high", "xhigh"),
        reasoning_field="reasoning_content",
        max_output_tokens=131072,
        context_window=1048576,
        is_free=True,
        zdr=False,
    ),
    "seaglass-alpha-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto",),
        reasoning_efforts=("minimal", "low", "medium", "high", "xhigh", "max"),
        reasoning_field="reasoning_content",
        max_output_tokens=131072,
        context_window=1048576,
        is_free=True,
        zdr=False,
    ),
    "tidepool-alpha-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=("auto",),
        reasoning_efforts=("low", "high", "max"),
        reasoning_field="reasoning_content",
        max_output_tokens=32000,
        context_window=200000,
        is_free=True,
        zdr=False,
    ),
    "hungerg-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_efforts=("low", "medium", "high"),
        max_output_tokens=65536,
        context_window=1000000,
        is_free=True,
        zdr=True,
    ),
    "iceman-contributor-free": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_style="none",
        reasoning_efforts=(),
        context_window=262144,
        is_free=True,
        zdr=False,
    ),
    # ── OpenCode System One Decision Models (jev-1.13-free is keyless direct HTTP) ──
    "jev-1.13-free": OpenCodeModelSpec(
        dialect="systemone",
        supports_temperature=False,
        supports_top_p=False,
        supports_structured_output=True,
        supported_tool_choices=(),
        supports_reasoning=False,
        reasoning_style="none",
        reasoning_efforts=(),
        max_output_tokens=4096,
        context_window=64000,
        is_free=True,
        zdr=True,
    ),
    "jev-1.14": OpenCodeModelSpec(
        dialect="systemone",
        supports_temperature=False,
        supports_top_p=False,
        supports_structured_output=True,
        supported_tool_choices=(),
        supports_reasoning=False,
        reasoning_style="none",
        reasoning_efforts=(),
        max_output_tokens=4096,
        context_window=64000,
    ),
    "gemini-decision-1": OpenCodeModelSpec(
        dialect="systemone",
        supports_temperature=False,
        supports_top_p=False,
        supports_structured_output=True,
        supported_tool_choices=(),
        supports_reasoning=False,
        reasoning_style="none",
        reasoning_efforts=(),
        max_output_tokens=4096,
        context_window=128000,
    ),
    "gpt-6-luna-decision": OpenCodeModelSpec(
        dialect="systemone",
        supports_temperature=False,
        supports_top_p=False,
        supports_structured_output=True,
        supported_tool_choices=(),
        supports_reasoning=False,
        reasoning_style="none",
        reasoning_efforts=(),
        max_output_tokens=4096,
        context_window=128000,
    ),
    # ── OpenCode Go & Console Models ──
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
        deprecated=True,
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
    "muse-spark-1.2": OpenCodeModelSpec(
        dialect="responses",
        supported_tool_choices=(),
        reasoning_efforts=("minimal", "low", "medium", "high", "xhigh"),
        context_window=1048576,
    ),
    "muse-spark-1.3": OpenCodeModelSpec(
        dialect="responses",
        supported_tool_choices=(),
        reasoning_efforts=("minimal", "low", "medium", "high", "xhigh"),
        context_window=1048576,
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
        supports_temperature=True,
        supports_top_p=True,
        supported_tool_choices=("auto", "none", "required", "tool"),
        reasoning_efforts=("none", "low", "medium", "high", "xhigh", "max"),
        max_output_tokens=128000,
        context_window=1050000,
    ),
    "gpt-6-luna": OpenCodeModelSpec(
        dialect="responses",
        supports_temperature=True,
        supports_top_p=True,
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
        max_output_tokens=65536,
        context_window=1048576,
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
        max_output_tokens=1048576,
        context_window=1048576,
    ),
    "kimi-k3.1-pro": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_temperature=False,
        supports_top_p=False,
        supported_tool_choices=("auto", "none", "required"),
        reasoning_efforts=("low", "high", "max"),
        reasoning_field="reasoning_content",
        max_output_tokens=1048576,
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
        deprecated=True,
    ),
    "longcat-2.5": OpenCodeModelSpec(
        dialect="chat-completions",
        supports_temperature=False,
        supports_top_p=True,
        supports_structured_output=False,
        supported_tool_choices=(),
        reasoning_style="toggle",
        reasoning_efforts=(),
        reasoning_field="reasoning_content",
        max_output_tokens=262144,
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
        zdr=False,
        deprecated=True,
    ),
    "step-5-preview": OpenCodeModelSpec(
        dialect="chat-completions",
        supported_tool_choices=(),
        reasoning_efforts=("low", "medium", "high"),
        reasoning_field="reasoning_content",
        max_output_tokens=65536,
    ),
    "qwen4-max": OpenCodeModelSpec(
        dialect="messages",
        supported_tool_choices=("auto", "none", "tool"),
        reasoning_style="toggle",
        reasoning_efforts=("low", "medium", "high", "xhigh"),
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

OPENCODE_FREE_MODEL_IDS: frozenset[str] = frozenset(
    model_id for model_id, spec in _OPENCODE_MODEL_SPECS.items() if spec.is_free
)


def resolve_opencode_model(model: str, *, plan: str = "go") -> tuple[str, OpenCodeModelSpec]:
    """Strip prefixes, apply plan-aware aliases, and return ``(wire_model, spec)``."""
    clean = str(model or "").strip()
    for prefix in (
        "opencode:",
        "opencode/",
        "opencode_go:",
        "opencode_go/",
        "opencode-go:",
        "opencode-go/",
        "oc:",
        "oc/",
    ):
        if clean.lower().startswith(prefix):
            clean = clean[len(prefix) :]
            break

    plan_norm = str(plan or "go").strip().lower()
    if plan_norm in ("zen", "console", "free") and clean in _CONSOLE_UNALIAS_MODELS:
        wire_model = clean
    else:
        wire_model = _OPENCODE_MODEL_ALIASES.get(clean, clean)

    spec = _OPENCODE_MODEL_SPECS.get(wire_model)
    if spec is None:
        low = wire_model.lower()
        if low.startswith("jev-") or low.endswith("-decision"):
            is_free_dec = low.endswith("-free")
            spec = OpenCodeModelSpec(
                dialect="systemone",
                supports_temperature=False,
                supports_top_p=False,
                supported_tool_choices=(),
                supports_reasoning=False,
                reasoning_style="none",
                reasoning_efforts=(),
                max_output_tokens=4096,
                is_free=is_free_dec,
                zdr=True,
            )
        elif low.startswith("gemini-"):
            spec = OpenCodeModelSpec(dialect="generate-content")
        elif low.startswith("claude-"):
            spec = OpenCodeModelSpec(dialect="messages", reasoning_style="toggle")
        elif low.startswith(("gpt-", "grok-", "muse-")):
            spec = OpenCodeModelSpec(dialect="responses")
        elif low.endswith("-free"):
            spec = OpenCodeModelSpec(dialect="chat-completions", is_free=True, zdr=False)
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


def extract_opencode_usage_metadata(usage_obj: Any, extra_obj: Any = None) -> dict[str, Any]:
    """Extract OpenCode v2 nested ``usage.opencode`` billing, allowance, and token breakdowns."""
    oc_meta: dict[str, Any] = {}
    raw_cost: Any = None
    top_billing = ""

    if isinstance(usage_obj, dict):
        raw_cost = usage_obj.get("cost")
        top_billing = str(usage_obj.get("billing_source") or "")
        nested = usage_obj.get("opencode")
        if isinstance(nested, dict):
            oc_meta = nested
    elif usage_obj is not None:
        u_extra = getattr(usage_obj, "model_extra", None)
        u_extra_dict = u_extra if isinstance(u_extra, dict) else {}
        raw_cost = getattr(usage_obj, "cost", None)
        if raw_cost is None:
            raw_cost = u_extra_dict.get("cost")
        top_billing = str(getattr(usage_obj, "billing_source", None) or u_extra_dict.get("billing_source") or "")
        nested = getattr(usage_obj, "opencode", None)
        if not isinstance(nested, dict):
            nested = u_extra_dict.get("opencode")
        if isinstance(nested, dict):
            oc_meta = nested

    if isinstance(extra_obj, dict):
        if raw_cost is None:
            raw_cost = extra_obj.get("cost")
        if not top_billing and extra_obj.get("billing_source"):
            top_billing = str(extra_obj["billing_source"])
        if not oc_meta and isinstance(extra_obj.get("opencode"), dict):
            oc_meta = extra_obj["opencode"]

    billing_source = str(oc_meta.get("billing_source") or top_billing or "").strip().lower()
    raw_oc_tokens = oc_meta.get("tokens")
    oc_tokens: dict[str, Any] = raw_oc_tokens if isinstance(raw_oc_tokens, dict) else {}
    reasoning_tokens = int(oc_tokens.get("reasoning") or 0)
    cache_read_tokens = int(oc_tokens.get("cache_read") or 0)
    cache_creation_tokens = int(oc_tokens.get("cache_write_5m") or 0) + int(oc_tokens.get("cache_write_1h") or 0)
    allowance = oc_meta.get("allowance")

    return {
        "billing_source": billing_source,
        "raw_cost": raw_cost,
        "allowance": allowance,
        "reasoning_tokens": reasoning_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_creation_tokens": cache_creation_tokens,
        "opencode": oc_meta,
    }


def compute_cost_telemetry(
    model: str,
    plan: str,
    spec_is_free: bool,
    usage_obj: Any,
) -> tuple[bool, float, str]:
    """Compute (is_paid, exact_cost, cost_source) from OpenCode v2 nested usage metadata and pricing catalog."""
    meta = extract_opencode_usage_metadata(usage_obj)
    billing_source = meta["billing_source"]
    raw_cost = meta["raw_cost"]

    if billing_source == "free":
        return False, 0.0, "opencode_free"
    if billing_source in ("go", "go-plus"):
        return False, 0.0, "opencode_go_sub"

    paid = is_paid_model(model, provider="opencode", plan=plan)
    if not paid:
        return False, 0.0, ("opencode_free" if spec_is_free else "opencode_go_sub")

    if isinstance(usage_obj, dict):
        in_tok = int(usage_obj.get("input_tokens") or usage_obj.get("prompt_tokens") or 0)
        out_tok = int(usage_obj.get("output_tokens") or usage_obj.get("completion_tokens") or 0)
        cache_read = int(usage_obj.get("cache_read_input_tokens") or meta["cache_read_tokens"] or 0)
    else:
        in_tok = int(getattr(usage_obj, "input_tokens", 0) or 0)
        out_tok = int(getattr(usage_obj, "output_tokens", 0) or 0)
        cache_read = int(getattr(usage_obj, "cache_read_input_tokens", 0) or meta["cache_read_tokens"] or 0)

    if billing_source == "balance" and raw_cost is not None:
        try:
            return True, float(raw_cost), "opencode_zen_balance"
        except TypeError, ValueError:
            logging.getLogger("monika.suppressed").debug("suppressed")
    if raw_cost is not None:
        try:
            return True, float(raw_cost), "opencode_zen_reported"
        except TypeError, ValueError:
            logging.getLogger("monika.suppressed").debug("suppressed")
    est = float(
        cost_usd(model, input_tokens=in_tok, output_tokens=out_tok, cached_tokens=cache_read, provider="opencode")
    )
    return True, est, "opencode_zen_estimate"


__all__ = [
    "DEFAULT_OPENCODE_BASE_URL",
    "DEFAULT_OPENCODE_GO_ROOT",
    "DEFAULT_OPENCODE_ZEN_ROOT",
    "OPENCODE_FREE_MODEL_IDS",
    "OpenCodeModelSpec",
    "_OPENCODE_MODEL_ALIASES",
    "_OPENCODE_MODEL_SPECS",
    "clamp_reasoning_effort",
    "clamp_tool_choice",
    "compute_cost_telemetry",
    "extract_opencode_usage_metadata",
    "make_opencode_request_id",
    "make_opencode_session_id",
    "normalize_opencode_root",
    "resolve_opencode_model",
]
