"""OpenRouter reasoning/provider routing injection and rate-limit error classification."""

import logging
import re
import time
from typing import Any, NoReturn, Optional

from monika.core.security.log_redactor import mask_credential
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter import get_all_keys, is_free_tier_model
from monika.infrastructure.providers.base_provider import resolve_provider_runtime_config
from monika.infrastructure.providers.capabilities import (
    DEFAULT_CAPABILITIES,
    EFFORT_TO_MAX_TOKENS_FLOOR,
    get_model_capabilities,
    is_max_tokens_headroom_resolved,
    map_effort_for_model,
    resolve_effective_max_tokens,
)

logger = logging.getLogger("TradingAgent.OpenRouterProvider")


def apply_provider_routing(provider: Any, kwargs: dict) -> None:
    """Inject OpenRouter provider routing configuration for latency, session affinity, and safety."""
    or_cfg = resolve_provider_runtime_config(provider.settings, "openrouter")
    require_params = bool(or_cfg.get("require_parameters", False))
    sort_pref = str(or_cfg.get("sort", "latency"))
    provider_order = or_cfg.get("order")

    sticky_routing = bool(or_cfg.get("sticky_routing", True))
    if (
        sticky_routing
        and not getattr(provider, "is_free", False)
        and (not provider_order or not isinstance(provider_order, list))
    ):
        model_lower = (provider.model or "").lower()
        if "deepseek" in model_lower:
            provider_order = ["DeepSeek", "Together", "Fireworks", "DeepInfra"]
        elif "anthropic" in model_lower or "claude" in model_lower:
            provider_order = ["Anthropic"]
        elif "gemini" in model_lower or "google" in model_lower:
            provider_order = ["Google", "Google AI Studio"]
        elif "glm" in model_lower or "z-ai" in model_lower:
            provider_order = ["Zhipu", "DeepInfra", "Together"]
        elif "minimax" in model_lower:
            provider_order = ["MiniMax", "Together"]
        elif "qwen" in model_lower:
            provider_order = ["Together", "Fireworks", "DeepInfra", "Novita"]
        elif "meta-llama" in model_lower or "llama" in model_lower:
            provider_order = ["Together", "Fireworks", "DeepInfra"]

    extra = kwargs.setdefault("extra_body", {})
    if isinstance(extra, dict) and "provider" not in extra:
        prov_dict: dict[str, Any] = {
            "sort": sort_pref,
            "require_parameters": require_params,
            "data_collection": "deny",
            "allow_fallbacks": True,
        }
        if provider_order and isinstance(provider_order, list):
            prov_dict["order"] = provider_order
        extra["provider"] = prov_dict

    session_id = (
        kwargs.pop("session_id", None)
        or getattr(provider, "session_id", None)
        or getattr(provider, "_session_affinity_id", None)
    )
    if not session_id:
        affinity = provider._get_session_affinity_headers()
        session_id = affinity.get("X-Session-ID", "tradeagent_live_session")
    headers = kwargs.setdefault("extra_headers", {})
    if isinstance(headers, dict):
        if "X-Session-ID" not in headers:
            headers["X-Session-ID"] = str(session_id)
        if "x-session-id" not in headers:
            headers["x-session-id"] = str(session_id)
        if "HTTP-Referer" not in headers:
            headers["HTTP-Referer"] = "https://github.com/alakbarr/Monika"
        if "X-Title" not in headers:
            headers["X-Title"] = "Monika Trading Agent"


_HYBRID_FREE_REASONING_HINTS: tuple[str, ...] = (
    "qwen3",
    "deepseek-r1",
    "nemotron",
    "step-",
    "stepfun",
    "glm-4.5",
    "glm-5",
    "kimi",
    "minimax",
    "thinking",
    "reason",
)


def _should_disable_reasoning_explicitly(model_name: str) -> bool:
    """Return True for auto-routed or hybrid-thinking free OpenRouter models that default reasoning ON."""
    clean = str(model_name or "").strip().lower()
    if clean == "openrouter/free":
        return True
    return ":free" in clean and any(hint in clean for hint in _HYBRID_FREE_REASONING_HINTS)


def apply_reasoning_params(
    provider: Any,
    kwargs: dict,
    *,
    thinking_level_override: Optional[str] = None,
    thinking_budget_override: Optional[int] = None,
) -> None:
    """Configure OpenRouter reasoning payload and adaptive max_tokens headroom."""
    eff_level = thinking_level_override if thinking_level_override is not None else provider.thinking_level
    eff_budget = (
        thinking_budget_override if thinking_budget_override is not None else getattr(provider, "thinking_budget", None)
    )
    if eff_level and str(eff_level).lower() not in ("none", "off"):
        lvl = str(eff_level).lower()
        effort = map_effort_for_model(lvl, model_name=provider.model, provider_name="openrouter") or "medium"
        extra = kwargs.setdefault("extra_body", {})
        if isinstance(extra, dict):
            extra["reasoning"] = {"effort": effort}

        or_cfg = resolve_provider_runtime_config(provider.settings, "openrouter")
        caps = get_model_capabilities(provider.model)
        explicit_floor_cfg = or_cfg.get("enforce_thinking_floor")
        base_model = str(provider.model).split(":", 1)[0] if ":" in str(provider.model) else str(provider.model)
        base_caps = get_model_capabilities(base_model) if base_model != provider.model else caps
        has_native_thinking_profile = bool(
            (caps is not DEFAULT_CAPABILITIES and caps.supports_native_thinking)
            or (base_caps is not DEFAULT_CAPABILITIES and base_caps.supports_native_thinking)
        )
        should_enforce_floor = (
            bool(explicit_floor_cfg)
            if explicit_floor_cfg is not None
            else (not getattr(provider, "is_free", False) or has_native_thinking_profile)
        )
        min_floor = EFFORT_TO_MAX_TOKENS_FLOOR.get(lvl, 2048)
        current_max = kwargs.get("max_tokens")
        if not current_max:
            kwargs["max_tokens"] = min_floor
        else:
            already_resolved = is_max_tokens_headroom_resolved()
            effective_tokens = resolve_effective_max_tokens(
                model_name=provider.model,
                provider_name="openrouter",
                requested_max_tokens=current_max,
                thinking_budget=eff_budget,
                thinking_level=eff_level,
                settings=provider.settings,
                max_tokens_includes_thinking=already_resolved,
            )
            if getattr(provider, "is_free", False) and not should_enforce_floor:
                resolved_max = int(current_max)
            else:
                resolved_max = effective_tokens if already_resolved else max(current_max, min_floor, effective_tokens)
            if getattr(provider, "is_free", False):
                model_safe_cap = (
                    caps.max_output_tokens if caps is not DEFAULT_CAPABILITIES and caps.max_output_tokens else 32768
                )
                kwargs["max_tokens"] = min(resolved_max, model_safe_cap)
            else:
                kwargs["max_tokens"] = resolved_max
    else:
        extra = kwargs.get("extra_body")
        if _should_disable_reasoning_explicitly(getattr(provider, "model", "")):
            if not isinstance(extra, dict):
                extra = {}
                kwargs["extra_body"] = extra
            extra["reasoning"] = {"enabled": False}
        elif isinstance(extra, dict) and "reasoning" in extra:
            extra.pop("reasoning", None)

    apply_provider_routing(provider, kwargs)


def handle_rate_limit_error(
    provider_cls: Any,
    api_key: str,
    error: Exception,
    method_name: str,
    model: Optional[str] = None,
) -> bool:
    """Classify OpenRouter rate-limit/upstream errors and assign per-model/key cooldowns."""
    err_str = str(error).lower()
    is_upstream = any(
        tok in err_str
        for tok in (
            "upstream",
            "temporarily rate-limited",
            "shared_pool",
            "provider returned error",
            "temporarily overloaded",
            "502",
            "503",
            "529",
            "bad gateway",
            "service unavailable",
            "no available model provider",
        )
    )
    is_rpd = not is_upstream and any(
        k in err_str
        for k in (
            "daily limit",
            "requests per day",
            "daily quota",
            "free tier daily limit",
            "daily request limit",
            "exceeded your daily",
            "day limit reached",
        )
    )
    is_402 = "402" in err_str or "insufficient credits" in err_str or "credit" in err_str

    model_tag = f"model: {model}, " if model else ""
    key_tag = f"key: {mask_credential(api_key)}" if api_key else "key: unknown"

    if is_rpd:
        cooldown_sec = 86400.0
        if model:
            provider_cls._model_key_cooldowns[(api_key, model)] = time.time() + cooldown_sec
        else:
            provider_cls._key_cooldowns[api_key] = time.time() + cooldown_sec
        logger.error(f"[OpenRouter] Daily quota (RPD) exhausted in {method_name} ({model_tag}{key_tag}). Cooldown 24h.")
        return True
    if is_402:
        cooldown_sec = 3600.0
        if model:
            provider_cls._model_key_cooldowns[(api_key, model)] = time.time() + cooldown_sec
        else:
            provider_cls._key_cooldowns[api_key] = time.time() + cooldown_sec
        logger.warning(f"[OpenRouter] Insufficient credits (402) in {method_name} ({model_tag}{key_tag}). Cooldown 1h.")
        return is_free_tier_model(model or "")
    if is_upstream:
        cooldown_sec = 60.0
        all_known_keys = get_all_keys()
        if api_key and api_key not in all_known_keys:
            all_known_keys.append(api_key)
        if not all_known_keys:
            all_known_keys = [api_key] if api_key else []

        if model:
            for k in all_known_keys:
                if k:
                    provider_cls._model_key_cooldowns[(k, model)] = time.time() + cooldown_sec
        else:
            for k in all_known_keys:
                if k:
                    provider_cls._key_cooldowns[k] = time.time() + cooldown_sec

        logger.warning(
            f"[OpenRouter] Upstream provider temporarily congested/unavailable in {method_name} "
            f"({model_tag}{key_tag}). Model cooldown {cooldown_sec:.0f}s. Fail-fast to fallback."
        )
        return False

    cooldown_sec = 65.0
    m = re.search(r"try again in ([\d\.]+)s", err_str) or re.search(r"retry after (\d+)", err_str)
    if m:
        try:
            cooldown_sec = float(m.group(1)) + 5.0
        except ValueError, TypeError:
            cooldown_sec = 65.0
    if model:
        provider_cls._model_key_cooldowns[(api_key, model)] = time.time() + cooldown_sec
    else:
        provider_cls._key_cooldowns[api_key] = time.time() + cooldown_sec
    logger.warning(
        f"[OpenRouter] Rate limit hit in {method_name} ({model_tag}{key_tag}). Cooldown {cooldown_sec:.0f}s."
    )
    return True


def is_transient_or_upstream_error(err_str: str) -> bool:
    return any(
        tok in err_str
        for tok in (
            "429",
            "rate limit",
            "502",
            "503",
            "529",
            "bad gateway",
            "service unavailable",
            "provider returned error",
        )
    )


def raise_from_openrouter_error(exc: Exception, err_str: str) -> NoReturn:
    """Raise typed RateLimitError / APIStatusError so FallbackClientWrapper failover engages."""
    if isinstance(exc, (RateLimitError, APIStatusError)):
        raise exc
    if "429" in err_str or "rate limit" in err_str:
        raise RateLimitError(str(exc), status=429) from exc
    if "402" in err_str or "insufficient credits" in err_str:
        raise APIStatusError(402, str(exc), status_name="Payment Required") from exc
    if "502" in err_str or "bad gateway" in err_str:
        raise APIStatusError(502, str(exc), status_name="Bad Gateway") from exc
    if "529" in err_str:
        raise APIStatusError(529, str(exc), status_name="Site Overloaded") from exc
    raise APIStatusError(503, str(exc), status_name="Service Unavailable") from exc


__all__ = [
    "apply_provider_routing",
    "apply_reasoning_params",
    "handle_rate_limit_error",
    "is_transient_or_upstream_error",
    "raise_from_openrouter_error",
]
