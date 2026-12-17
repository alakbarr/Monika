"""Provider call preparation, Retry-After extraction, and budget configuration."""

from dataclasses import dataclass
import logging
import math
import re
import sys
import time
from typing import Any, Optional

from monika.core.config.role_profiles import get_role_capability_profile, resolve_canonical_task_role
from monika.infrastructure.llm.adaptive_thinking import (
    PerSymbolAdaptiveThinkingAllocator,
    QuantizedThinkingAllocator,
    clamp_thinking_budget_to_answer_room,
)
from monika.infrastructure.providers.capabilities import (
    budget_to_thinking_level,
    resolve_effective_max_tokens,
)

_FACADE_MODULE = "monika.infrastructure.providers.base_provider"
logger = logging.getLogger("TradingAgent.LLMClient")


def _facade_attr(name: str, default: Any) -> Any:
    mod = sys.modules.get(_FACADE_MODULE)
    return getattr(mod, name, default) if mod is not None else default


@dataclass(frozen=True, slots=True)
class PreparedCall:
    """Immutable per-turn provider call configuration resolved before dispatch."""

    provider_name: str
    model_name: str
    task_role: str
    domain_profile: str
    thinking_budget: int
    thinking_enabled: bool
    temperature: float
    max_tokens: int
    cache_breakpoint_budget: int = 4
    preserve_tool_prefix: bool = True
    allowed_tool_categories: tuple[str, ...] = ("CORE",)
    allow_broker_write: bool = False
    allow_filesystem_write: bool = False
    allow_cua: bool = False
    max_turns: int = 15
    max_turn_cost_usd: float = 0.35


def prepare_provider_call(
    provider_name: str,
    model_name: str,
    task_role: str = "default",
    requested_budget: Optional[int] = None,
    temperature: float = 0.0,
    max_tokens: int = 4096,
    cache_breakpoint_budget: int = 4,
    settings: Optional[dict] = None,
    max_tokens_includes_thinking: bool = False,
) -> PreparedCall:
    """Build an immutable PreparedCall aligning RoleCapabilityProfile and headroom-safe thinking budget."""
    canonical_role = resolve_canonical_task_role(task_role, warn=False)
    profile = get_role_capability_profile(canonical_role)
    if (
        profile.default_thinking_budget <= 0
        or canonical_role.lower() in PerSymbolAdaptiveThinkingAllocator.ZERO_THINKING_ROLES
    ):
        quantized_budget = 0
    else:
        raw_budget = profile.default_thinking_budget if requested_budget is None else max(0, int(requested_budget))
        quantized_budget = 0 if raw_budget <= 0 else QuantizedThinkingAllocator.quantize(raw_budget)

    min_answer_reserve = (
        2048
        if profile.domain_profile in ("coding", "research", "cua")
        or any(h in profile.role_name for h in ("stage", "specialist", "judge", "adjudicat"))
        else 1024
    )
    resolve_max_fn = _facade_attr("resolve_effective_max_tokens", resolve_effective_max_tokens)
    eff_max_tokens = resolve_max_fn(
        model_name=model_name,
        provider_name=provider_name,
        requested_max_tokens=max_tokens,
        thinking_budget=quantized_budget,
        thinking_level=budget_to_thinking_level(quantized_budget),
        settings=settings,
        min_answer_headroom=min_answer_reserve,
        max_tokens_includes_thinking=max_tokens_includes_thinking,
    )
    if quantized_budget > 0:
        quantized_budget = clamp_thinking_budget_to_answer_room(
            quantized_budget,
            max_tokens=eff_max_tokens,
            min_answer_tokens=min_answer_reserve,
        )

    thinking_enabled = quantized_budget > 0
    clamped_bp = max(0, min(4, int(cache_breakpoint_budget)))
    eff_temp = 1.0 if (thinking_enabled and provider_name.lower() == "anthropic") else float(temperature)
    return PreparedCall(
        provider_name=provider_name,
        model_name=model_name,
        task_role=profile.role_name,
        domain_profile=profile.domain_profile,
        thinking_budget=quantized_budget,
        thinking_enabled=thinking_enabled,
        temperature=eff_temp,
        max_tokens=eff_max_tokens,
        cache_breakpoint_budget=clamped_bp,
        preserve_tool_prefix=True,
        allowed_tool_categories=profile.allowed_tool_categories,
        allow_broker_write=False,
        allow_filesystem_write=profile.allow_filesystem_write,
        allow_cua=profile.allow_cua,
        max_turns=profile.max_turns,
        max_turn_cost_usd=profile.max_turn_cost_usd,
    )


_GOOGLE_RETRY_DELAY_RE = re.compile(
    r'"retrydelay"\s*:\s*"(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s)?"',
    re.IGNORECASE,
)


def extract_retry_after(error_or_headers: Any) -> Optional[float]:
    """
    Extract upstream Retry-After delay (in seconds) from HTTP headers or exception payloads.
    Honors provider-requested rate-limit backoff intervals instead of synthetic guesses.
    """
    if error_or_headers is None:
        return None

    direct_ra = getattr(error_or_headers, "retry_after", None)
    if (
        isinstance(direct_ra, (int, float))
        and not isinstance(direct_ra, bool)
        and math.isfinite(direct_ra)
        and direct_ra > 0
    ):
        return float(direct_ra)

    headers = getattr(error_or_headers, "headers", None)
    if headers is None and isinstance(error_or_headers, dict):
        if "headers" in error_or_headers and isinstance(error_or_headers["headers"], dict):
            headers = error_or_headers["headers"]
        else:
            headers = error_or_headers
    elif headers is not None and hasattr(headers, "get"):
        pass
    elif hasattr(error_or_headers, "response") and hasattr(error_or_headers.response, "headers"):
        headers = error_or_headers.response.headers

    if headers:
        for key in ("retry-after", "Retry-After", "RETRY-AFTER"):
            val = headers.get(key)
            if val is not None:
                try:
                    return float(val)
                except (ValueError, TypeError) as exc:
                    logger.debug("Ignoring invalid Retry-After header %r: %s", val, exc)
        for key in ("retry-after-ms", "Retry-After-Ms", "x-retry-after-ms"):
            val = headers.get(key)
            if val is not None:
                try:
                    return float(val) / 1000.0
                except (ValueError, TypeError) as exc:
                    logger.debug("Ignoring invalid %s header %r: %s", key, val, exc)

    if isinstance(error_or_headers, dict):
        resets_in = error_or_headers.get("resets_in_seconds")
        if isinstance(resets_in, (int, float)) and resets_in > 0:
            return float(resets_in)
        resets_at = error_or_headers.get("resets_at")
        if isinstance(resets_at, (int, float)) and resets_at > 0:
            return max(1.0, float(resets_at) - time.time())

    raw_body = getattr(error_or_headers, "body", None)
    if isinstance(raw_body, dict):
        body_candidates = [raw_body]
        nested_err = raw_body.get("error")
        if isinstance(nested_err, dict):
            body_candidates.append(nested_err)
        for body_dict in body_candidates:
            for key in ("retry_after", "retryAfter", "resets_in_seconds"):
                val = body_dict.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val > 0:
                    return float(val)
            ra_at = body_dict.get("resets_at")
            if isinstance(ra_at, (int, float)) and not isinstance(ra_at, bool) and math.isfinite(ra_at) and ra_at > 0:
                return max(1.0, float(ra_at) - time.time())
    body_str = str(raw_body) if raw_body is not None else ""
    combined = f"{error_or_headers} {body_str}" if body_str else str(error_or_headers)

    m_google = _GOOGLE_RETRY_DELAY_RE.search(combined)
    if m_google and (m_google.group(1) is not None or m_google.group(2) is not None):
        mins = float(m_google.group(1)) if m_google.group(1) is not None else 0.0
        secs = float(m_google.group(2)) if m_google.group(2) is not None else 0.0
        total = mins * 60.0 + secs
        if math.isfinite(total) and total > 0:
            return total

    msg = combined.lower()
    m_resets_in = re.search(r"resets_in_seconds[\"']?\s*[:=]\s*(\d+(?:\.\d+)?)", msg)
    if m_resets_in:
        return max(1.0, float(m_resets_in.group(1)))

    m_resets_at = re.search(r"resets_at[\"']?\s*[:=]\s*(\d+(?:\.\d+)?)", msg)
    if m_resets_at:
        return max(1.0, float(m_resets_at.group(1)) - time.time())

    m_sec = re.search(r"retry\s*(?:after|in)?\s*[:=]?\s*(\d+(?:\.\d+)?)\s*s(?:ec|econds)?\b", msg)
    if m_sec:
        return float(m_sec.group(1))

    m_ms = re.search(r"retry\s*(?:after|in)?\s*[:=]?\s*(\d+(?:\.\d+)?)\s*ms\b", msg)
    if m_ms:
        return float(m_ms.group(1)) / 1000.0

    return None


__all__ = ["PreparedCall", "extract_retry_after", "prepare_provider_call"]
