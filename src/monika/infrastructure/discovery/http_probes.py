# ==============================================================================
# File: infrastructure/discovery/http_probes.py
# ==============================================================================

"""
SSRF-hardened HTTP catalog probes for Direct Providers, Routers, and Local Servers.

Implements:
  - `probe_openrouter_models`: Decimal `1e6` scaling, `-1` negative credit-pool guard, isolated NaN handling
  - `probe_google_gemini_models`: `x-goog-api-key` header (no URL leakage) + embedding/thinking detection
  - `probe_anthropic_models`: `x-api-key` + `anthropic-version` header introspection
  - `probe_openai_compat_models`: shared `/v1/models` probe for OpenAI, DeepSeek, Groq, Z.ai, 9Router, custom
  - `probe_ollama_models`: native `/api/tags` probe with offline/local tolerance
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import logging
from typing import Optional

from monika.core.models.resolver import resolve_effective_base_url
from monika.core.models.schema import ProviderSpec, normalize_rate_per_1m
from monika.core.security.log_redactor import redact_sensitive_text
from monika.domain.ports.model_discovery_port import DiscoveredModelRecord, ProviderDiscoveryResult
from monika.infrastructure.discovery.base import (
    HttpFetcher,
    now_utc_iso,
    resolve_credential,
    resolve_probe_endpoint,
    safe_http_get_json,
)

logger = logging.getLogger("TradingAgent.Discovery.HTTP")


def _clamp_int(raw: object, default: int, *, minimum: int, maximum: int) -> int:
    if isinstance(raw, bool) or raw is None:
        return default
    if isinstance(raw, (int, float, str)):
        try:
            val = int(float(raw))
        except ValueError, OverflowError:
            return default
        if val <= 0:
            return default
        return max(minimum, min(maximum, val))
    return default


def _decimal_per_token_to_1m(raw: object) -> tuple[bool, float]:
    """Convert per-token USD price string/number (e.g. '3e-7', '-1') into (is_negative_sentinel, usd_per_1m)."""
    if raw is None or isinstance(raw, bool):
        return False, 0.0
    text = str(raw).strip()
    if not text:
        return False, 0.0
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"Unparseable token rate {raw!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite token rate {raw!r}")
    if dec < Decimal("0"):
        return True, 0.0
    return False, normalize_rate_per_1m(dec * Decimal("1000000"))


def _offline_or_error(provider_id: str, status: int, error: Optional[str]) -> ProviderDiscoveryResult:
    safe_err = redact_sensitive_text(error or f"HTTP {status}")
    kind = "offline" if status == 0 else "error"
    return ProviderDiscoveryResult(
        provider_id=provider_id,
        status=kind,
        models=(),
        fetched_at=now_utc_iso(),
        error=safe_err,
    )


async def probe_openrouter_models(
    provider: ProviderSpec,
    *,
    fetcher: HttpFetcher = safe_http_get_json,
    timeout: float = 15.0,
) -> ProviderDiscoveryResult:
    """Probe OpenRouter `/api/v1/models` with exact Decimal pricing & per-row isolation."""
    endpoint = resolve_probe_endpoint(provider, "/models")
    if not endpoint:
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="skipped", fetched_at=now_utc_iso(), error="missing_endpoint"
        )

    headers: dict[str, str] = {
        "HTTP-Referer": "https://monika.local",
        "X-Title": "Monika MT5 Trading Agent",
    }
    api_key = resolve_credential(provider.api_key_env, provider.fallback_api_key_envs)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    resp = await fetcher(endpoint, headers, provider.allow_local_endpoint, timeout)
    if resp.error or not isinstance(resp.payload, dict):
        return _offline_or_error(provider.id, resp.status, resp.error or "invalid_payload")

    raw_list = resp.payload.get("data")
    if not isinstance(raw_list, list):
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="error", fetched_at=now_utc_iso(), error="missing_data_list"
        )

    entries: list[DiscoveredModelRecord] = []
    for row in raw_list:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("id") or "").strip()
        if not mid:
            continue
        raw_pricing = row.get("pricing")
        pricing_raw: dict[str, object] = raw_pricing if isinstance(raw_pricing, dict) else {}
        price_ok = True
        try:
            neg_in, in_rate = _decimal_per_token_to_1m(pricing_raw.get("prompt"))
            neg_out, out_rate = _decimal_per_token_to_1m(pricing_raw.get("completion"))
            _, cache_rate = _decimal_per_token_to_1m(pricing_raw.get("input_cache_read"))
        except Exception as price_exc:
            logger.warning("Isolated OpenRouter pricing error for '%s': %s", mid, redact_sensitive_text(str(price_exc)))
            neg_in, neg_out, in_rate, out_rate, cache_rate = False, False, 0.0, 0.0, 0.0
            price_ok = False

        mid_low = mid.lower()
        explicit_free_tag = mid_low.endswith(":free") or mid_low == "openrouter/free"
        has_pricing_fields = "prompt" in pricing_raw or "completion" in pricing_raw
        zero_zero = (
            price_ok and has_pricing_fields and (not neg_in) and (not neg_out) and in_rate == 0.0 and out_rate == 0.0
        )
        is_free = bool(explicit_free_tag or zero_zero)

        raw_arch = row.get("architecture")
        arch: dict[str, object] = raw_arch if isinstance(raw_arch, dict) else {}
        raw_mods = arch.get("input_modalities")
        modalities = {str(x).lower() for x in (raw_mods if isinstance(raw_mods, list) else []) if isinstance(x, str)}
        params = {str(x).lower() for x in (row.get("supported_parameters") or []) if isinstance(x, str)}
        raw_top = row.get("top_provider")
        top_prov: dict[str, object] = raw_top if isinstance(raw_top, dict) else {}

        ctx_win = _clamp_int(
            row.get("context_length"), provider.default_context_window, minimum=1024, maximum=10_000_000
        )
        max_out = _clamp_int(
            top_prov.get("max_completion_tokens"),
            min(ctx_win, provider.default_max_output_tokens),
            minimum=64,
            maximum=2_000_000,
        )
        supports_reasoning = bool({"reasoning", "include_reasoning"} & params)
        entries.append(
            DiscoveredModelRecord(
                id=mid,
                provider=provider.id,
                wire_model=mid,
                display_name=str(row.get("name") or mid),
                context_window=ctx_win,
                max_output_tokens=max_out,
                supports_tool_calling="tools" in params or not params,
                supports_structured_output=bool({"structured_outputs", "response_format"} & params) or not params,
                supports_json_mode="response_format" in params or not params,
                supports_vision="image" in modalities,
                supports_audio="audio" in modalities,
                supports_caching=cache_rate > 0.0,
                supports_reasoning=supports_reasoning,
                reasoning_style="effort" if supports_reasoning else "none",
                default_effort="medium" if supports_reasoning else "none",
                is_free=is_free,
                free_tier_eligible=is_free,
                billing_mode="free" if is_free else "per_token",
                input_per_1m=in_rate,
                output_per_1m=out_rate,
                cached_read_per_1m=cache_rate,
                source_kind="openrouter_api",
            )
        )

    return ProviderDiscoveryResult(
        provider_id=provider.id,
        status="ok",
        models=tuple(entries),
        fetched_at=now_utc_iso(),
        sources_used=("openrouter_api",),
    )


async def probe_google_gemini_models(
    provider: ProviderSpec,
    *,
    fetcher: HttpFetcher = safe_http_get_json,
    timeout: float = 15.0,
) -> ProviderDiscoveryResult:
    """Probe Gemini `/v1beta/models` authenticated strictly via `x-goog-api-key` header."""
    api_key = resolve_credential(provider.api_key_env, provider.fallback_api_key_envs)
    if not api_key:
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="skipped", fetched_at=now_utc_iso(), error="missing_api_key"
        )

    endpoint = resolve_probe_endpoint(provider, "/models") or "https://generativelanguage.googleapis.com/v1beta/models"
    resp = await fetcher(endpoint, {"x-goog-api-key": api_key}, provider.allow_local_endpoint, timeout)
    if resp.error or not isinstance(resp.payload, dict):
        return _offline_or_error(provider.id, resp.status, resp.error or "invalid_payload")

    raw_models = resp.payload.get("models")
    if not isinstance(raw_models, list):
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="error", fetched_at=now_utc_iso(), error="missing_models_list"
        )

    entries: list[DiscoveredModelRecord] = []
    for row in raw_models:
        if not isinstance(row, dict):
            continue
        raw_name = str(row.get("name") or "").strip()
        if not raw_name:
            continue
        wire = raw_name.removeprefix("models/")
        methods = {str(m) for m in (row.get("supportedGenerationMethods") or []) if isinstance(m, str)}
        is_embed = "embedContent" in methods and "generateContent" not in methods
        if not ("generateContent" in methods or "embedContent" in methods):
            continue

        ctx_win = _clamp_int(row.get("inputTokenLimit"), 1_048_576, minimum=1024, maximum=10_000_000)
        max_out = _clamp_int(row.get("outputTokenLimit"), 8192 if not is_embed else 64, minimum=64, maximum=2_000_000)
        thinking = bool(row.get("thinking")) or wire.lower().startswith(("gemini-2.5-", "gemini-3", "gemini-4"))
        entries.append(
            DiscoveredModelRecord(
                id=wire,
                provider=provider.id,
                wire_model=wire,
                display_name=str(row.get("displayName") or wire),
                context_window=ctx_win,
                max_output_tokens=max_out,
                supports_tool_calling=not is_embed,
                supports_structured_output=not is_embed,
                supports_json_mode=not is_embed,
                supports_streaming=not is_embed,
                supports_vision=not is_embed,
                supports_audio="flash" in wire.lower() or "pro" in wire.lower(),
                supports_caching=not is_embed,
                supports_reasoning=thinking and not is_embed,
                reasoning_style="budget" if (thinking and not is_embed) else "none",
                default_effort="medium" if (thinking and not is_embed) else "none",
                free_tier_eligible="flash" in wire.lower() or is_embed,
                source_kind="google_gemini_api",
            )
        )

    return ProviderDiscoveryResult(
        provider_id=provider.id,
        status="ok",
        models=tuple(entries),
        fetched_at=now_utc_iso(),
        sources_used=("google_gemini_api",),
    )


async def probe_anthropic_models(
    provider: ProviderSpec,
    *,
    fetcher: HttpFetcher = safe_http_get_json,
    timeout: float = 15.0,
) -> ProviderDiscoveryResult:
    """Probe Anthropic `/v1/models` with `x-api-key` and `anthropic-version` headers."""
    api_key = resolve_credential(provider.api_key_env, provider.fallback_api_key_envs)
    if not api_key:
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="skipped", fetched_at=now_utc_iso(), error="missing_api_key"
        )

    base = resolve_effective_base_url(provider) or "https://api.anthropic.com"
    default_ep = base.rstrip("/") + ("/models" if base.rstrip("/").endswith("/v1") else "/v1/models")
    endpoint = provider.discovery.models_endpoint or default_ep
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}

    resp = await fetcher(endpoint, headers, provider.allow_local_endpoint, timeout)
    if resp.error or not isinstance(resp.payload, dict):
        return _offline_or_error(provider.id, resp.status, resp.error or "invalid_payload")

    raw_data = resp.payload.get("data")
    if not isinstance(raw_data, list):
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="error", fetched_at=now_utc_iso(), error="missing_data_list"
        )

    entries: list[DiscoveredModelRecord] = []
    for row in raw_data:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("id") or "").strip()
        if not mid:
            continue
        low = mid.lower()
        thinking = "3-7" in low or "-4" in low or "4." in low
        entries.append(
            DiscoveredModelRecord(
                id=mid,
                provider=provider.id,
                wire_model=mid,
                display_name=str(row.get("display_name") or mid),
                context_window=_clamp_int(row.get("context_length"), 200000, minimum=1024, maximum=10_000_000),
                max_output_tokens=_clamp_int(row.get("max_tokens"), 16384, minimum=64, maximum=2_000_000),
                supports_vision=True,
                supports_caching=True,
                supports_reasoning=thinking,
                reasoning_style="budget" if thinking else "none",
                default_effort="medium" if thinking else "none",
                source_kind="anthropic_api",
            )
        )

    return ProviderDiscoveryResult(
        provider_id=provider.id,
        status="ok",
        models=tuple(entries),
        fetched_at=now_utc_iso(),
        sources_used=("anthropic_api",),
    )


async def probe_openai_compat_models(
    provider: ProviderSpec,
    *,
    fetcher: HttpFetcher = safe_http_get_json,
    timeout: float = 15.0,
) -> ProviderDiscoveryResult:
    """Shared probe for OpenAI, DeepSeek, Groq, Z.ai, 9Router, vLLM, LM Studio & custom gateways."""
    api_key = resolve_credential(provider.api_key_env, provider.fallback_api_key_envs)
    if provider.auth_mode == "api_key" and provider.kind != "local" and not api_key:
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="skipped", fetched_at=now_utc_iso(), error="missing_api_key"
        )

    endpoint = resolve_probe_endpoint(provider, "/models")
    if not endpoint:
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="skipped", fetched_at=now_utc_iso(), error="missing_endpoint"
        )

    headers = dict(provider.default_headers)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    resp = await fetcher(endpoint, headers, provider.allow_local_endpoint, timeout)
    if resp.error:
        return _offline_or_error(provider.id, resp.status, resp.error)

    raw_rows: object
    if isinstance(resp.payload, dict):
        raw_rows = resp.payload.get("data")
    elif isinstance(resp.payload, list):
        raw_rows = resp.payload
    else:
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="error", fetched_at=now_utc_iso(), error="invalid_payload"
        )

    if not isinstance(raw_rows, list):
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="error", fetched_at=now_utc_iso(), error="missing_data_list"
        )

    is_local = provider.kind == "local"
    entries: list[DiscoveredModelRecord] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("id") or "").strip()
        if not mid:
            continue
        canonical_id = (
            mid if provider.id in ("openai", "deepseek", "groq", "zai", "ninerouter") else f"{provider.id}/{mid}"
        )
        low = mid.lower()
        is_embed = "embed" in low
        is_reason = any(tok in low for tok in ("reasoner", "r1", "o1", "o3", "o4", "gpt-5"))
        ctx_win = _clamp_int(
            row.get("context_window") or row.get("context_length"),
            provider.default_context_window,
            minimum=1024,
            maximum=10_000_000,
        )
        max_out = _clamp_int(
            row.get("max_output_tokens") or row.get("max_completion_tokens"),
            min(ctx_win, provider.default_max_output_tokens),
            minimum=64,
            maximum=2_000_000,
        )
        entries.append(
            DiscoveredModelRecord(
                id=canonical_id,
                provider=provider.id,
                wire_model=mid,
                display_name=str(row.get("name") or mid),
                context_window=ctx_win,
                max_output_tokens=max_out,
                supports_tool_calling=not is_embed,
                supports_structured_output=not is_embed,
                supports_json_mode=not is_embed,
                supports_streaming=not is_embed,
                supports_vision="vision" in low or "gpt-4o" in low or "gpt-5" in low,
                supports_reasoning=is_reason,
                reasoning_style="effort" if is_reason else "none",
                default_effort="medium" if is_reason else "none",
                is_free=is_local or low.endswith(":free"),
                billing_mode="local" if is_local else ("free" if low.endswith(":free") else "per_token"),
                source_kind="openai_compat_api",
            )
        )

    return ProviderDiscoveryResult(
        provider_id=provider.id,
        status="ok",
        models=tuple(entries),
        fetched_at=now_utc_iso(),
        sources_used=("openai_compat_api",),
    )


async def probe_ollama_models(
    provider: ProviderSpec,
    *,
    fetcher: HttpFetcher = safe_http_get_json,
    timeout: float = 10.0,
) -> ProviderDiscoveryResult:
    """Probe local/LAN Ollama daemon `/api/tags` cleanly (offline-safe)."""
    endpoint = provider.discovery.models_endpoint
    if not endpoint:
        base = (resolve_effective_base_url(provider) or "http://127.0.0.1:11434").rstrip("/")
        root = base[:-3] if base.endswith("/v1") else base
        endpoint = f"{root}/api/tags"

    resp = await fetcher(endpoint, {}, provider.allow_local_endpoint, timeout)
    if resp.error or not isinstance(resp.payload, dict):
        return _offline_or_error(provider.id, resp.status, resp.error or "invalid_payload")

    raw_models = resp.payload.get("models")
    if not isinstance(raw_models, list):
        return ProviderDiscoveryResult(
            provider_id=provider.id, status="error", fetched_at=now_utc_iso(), error="missing_models_list"
        )

    entries: list[DiscoveredModelRecord] = []
    for row in raw_models:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or row.get("model") or "").strip()
        if not name:
            continue
        raw_details = row.get("details")
        details: dict[str, object] = raw_details if isinstance(raw_details, dict) else {}
        raw_fams = details.get("families")
        families = {str(f).lower() for f in (raw_fams if isinstance(raw_fams, list) else []) if isinstance(f, str)}
        low = name.lower()
        entries.append(
            DiscoveredModelRecord(
                id=name,
                provider=provider.id,
                wire_model=name,
                display_name=name,
                context_window=provider.default_context_window,
                max_output_tokens=provider.default_max_output_tokens,
                supports_vision=bool({"clip", "mllama", "vision"} & families) or ("vl" in low or "vision" in low),
                supports_reasoning="r1" in low or "qwq" in low,
                reasoning_style="toggle" if ("r1" in low or "qwq" in low) else "none",
                is_free=True,
                free_tier_eligible=True,
                billing_mode="local",
                source_kind="ollama_tags",
            )
        )

    return ProviderDiscoveryResult(
        provider_id=provider.id,
        status="ok",
        models=tuple(entries),
        fetched_at=now_utc_iso(),
        sources_used=("ollama_tags",),
    )


__all__ = [
    "probe_anthropic_models",
    "probe_google_gemini_models",
    "probe_ollama_models",
    "probe_openai_compat_models",
    "probe_openrouter_models",
]
