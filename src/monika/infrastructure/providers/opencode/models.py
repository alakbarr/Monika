"""OpenCode v2 Console / Go / Free model specs, aliases, URL normalization, parameter clamping, and cost telemetry."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import secrets
import time
from typing import Any, Optional

from monika.core.analytics.pricing import cost_usd, is_paid_model
from monika.core.models.resolver import resolve_model_entry, resolve_wire_model
from monika.core.models.schema import ModelSpec
from monika.core.models.store import ModelCatalogStore

DEFAULT_OPENCODE_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_OPENCODE_GO_ROOT = "https://opencode.ai/inference/go"
DEFAULT_OPENCODE_ZEN_ROOT = "https://opencode.ai/inference"

logger = logging.getLogger(__name__)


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


def model_spec_to_opencode_spec(spec: ModelSpec) -> OpenCodeModelSpec:
    """Convert a UDMC ModelSpec into a wire-level OpenCodeModelSpec."""
    return OpenCodeModelSpec(
        dialect=spec.capabilities.wire_dialect or "chat-completions",
        supports_temperature=spec.capabilities.supports_temperature,
        supports_top_p=spec.capabilities.supports_top_p,
        supports_structured_output=spec.capabilities.supports_structured_output,
        supported_tool_choices=spec.capabilities.supported_tool_choices,
        supports_reasoning=spec.reasoning.supported,
        reasoning_style=spec.reasoning.style,
        reasoning_efforts=spec.reasoning.supported_efforts,
        reasoning_field=spec.reasoning.reasoning_field,
        max_output_tokens=spec.capabilities.max_output_tokens,
        context_window=spec.capabilities.context_window,
        is_free=spec.pricing.is_free,
        zdr=spec.capabilities.zdr,
        deprecated=(spec.status == "deprecated"),
    )


def _iter_opencode_models() -> list[ModelSpec]:
    snap = ModelCatalogStore.get_instance().get_snapshot()
    return [
        spec
        for spec in snap.document.models.values()
        if spec.provider in ("opencode", "opencode_go")
        or "opencode" in spec.provider_wire_models
        or "opencode_go" in spec.provider_wire_models
    ]


def get_opencode_model_specs() -> dict[str, OpenCodeModelSpec]:
    """Return dynamic mapping of OpenCode wire model ID -> OpenCodeModelSpec from UDMC."""
    specs: dict[str, OpenCodeModelSpec] = {}
    for mspec in _iter_opencode_models():
        if mspec.id.endswith("-opencode") and mspec.wire_model != mspec.id:
            continue
        raw_key = (
            mspec.provider_wire_models.get("opencode")
            or mspec.provider_wire_models.get("opencode_go")
            or mspec.wire_model
            or mspec.id
        )
        for prefix in ("opencode/", "opencode_go/", "opencode-go/", "oc/"):
            if raw_key.lower().startswith(prefix):
                raw_key = raw_key[len(prefix) :]
                break
        specs[raw_key] = model_spec_to_opencode_spec(mspec)
    return specs


def get_opencode_free_model_ids() -> frozenset[str]:
    """Return live free-tier OpenCode model IDs from UDMC."""
    return frozenset(mid for mid, sp in get_opencode_model_specs().items() if sp.is_free)


def _infer_opencode_fallback_spec(wire_model: str) -> OpenCodeModelSpec:
    low = wire_model.lower()
    if low.startswith("jev-") or low.endswith("-decision"):
        return OpenCodeModelSpec(
            dialect="systemone",
            supports_temperature=False,
            supports_top_p=False,
            supported_tool_choices=(),
            supports_reasoning=False,
            reasoning_style="none",
            reasoning_efforts=(),
            max_output_tokens=4096,
            is_free=low.endswith("-free"),
            zdr=True,
        )
    if low.startswith("gemini-"):
        return OpenCodeModelSpec(dialect="generate-content")
    if low.startswith("claude-"):
        return OpenCodeModelSpec(dialect="messages", reasoning_style="toggle")
    if low.startswith(("gpt-", "grok-", "muse-")):
        return OpenCodeModelSpec(dialect="responses")
    if low.endswith("-free"):
        return OpenCodeModelSpec(dialect="chat-completions", is_free=True, zdr=False)
    return OpenCodeModelSpec(dialect="chat-completions")


def resolve_opencode_model(model: str, *, plan: str = "go") -> tuple[str, OpenCodeModelSpec]:
    """Strip prefixes, apply plan-aware catalog aliases, and return ``(wire_model, spec)``."""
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
    provider_hint = "opencode" if plan_norm in ("zen", "console", "free") else "opencode_go"
    snap = ModelCatalogStore.get_instance().get_snapshot()

    wire_model = resolve_wire_model(provider_hint, clean, snap) or clean
    if "/" in wire_model and not wire_model.startswith(("opencode/", "opencode_go/")):
        # Catalog entries for OpenCode never wrap wire_model with unrelated upstream prefixes
        wire_model = clean

    mspec: Optional[ModelSpec] = snap.document.models.get(f"opencode/{wire_model}")
    if mspec is None:
        _, cand = resolve_model_entry(wire_model, snap, provider_hint=provider_hint)
        if cand is not None and (
            cand.provider in ("opencode", "opencode_go")
            or "opencode" in cand.provider_wire_models
            or "opencode_go" in cand.provider_wire_models
        ):
            mspec = cand

    if mspec is not None:
        return wire_model, model_spec_to_opencode_spec(mspec)
    return wire_model, _infer_opencode_fallback_spec(wire_model)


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
        except (TypeError, ValueError) as exc:
            logger.debug("Ignoring invalid OpenCode balance delta %r: %s", raw_cost, exc)
    if raw_cost is not None:
        try:
            return True, float(raw_cost), "opencode_zen_reported"
        except (TypeError, ValueError) as exc:
            logger.debug("Ignoring invalid OpenCode reported cost %r: %s", raw_cost, exc)
    est = float(
        cost_usd(model, input_tokens=in_tok, output_tokens=out_tok, cached_tokens=cache_read, provider="opencode")
    )
    return True, est, "opencode_zen_estimate"


__all__ = [
    "DEFAULT_OPENCODE_BASE_URL",
    "DEFAULT_OPENCODE_GO_ROOT",
    "DEFAULT_OPENCODE_ZEN_ROOT",
    "OpenCodeModelSpec",
    "clamp_reasoning_effort",
    "clamp_tool_choice",
    "compute_cost_telemetry",
    "extract_opencode_usage_metadata",
    "get_opencode_free_model_ids",
    "get_opencode_model_specs",
    "make_opencode_request_id",
    "make_opencode_session_id",
    "model_spec_to_opencode_spec",
    "normalize_opencode_root",
    "resolve_opencode_model",
]
