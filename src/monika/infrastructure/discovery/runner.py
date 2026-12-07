# ==============================================================================
# File: infrastructure/discovery/runner.py
# ==============================================================================

"""
Discovery Dispatcher & Single-Model Connectivity Smoke Probe Runner.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from monika.core.models.resolver import ResolvedModelRoute, resolve_effective_base_url
from monika.core.models.schema import ProviderSpec
from monika.core.security.log_redactor import redact_sensitive_text
from monika.domain.ports.model_discovery_port import ModelProbeResult, ProviderDiscoveryResult
from monika.infrastructure.auth import antigravity_bridge as _antigravity_bridge
from monika.infrastructure.discovery.base import (
    HttpFetcher,
    HttpRequester,
    now_utc_iso,
    resolve_credential,
    safe_http_get_json,
    safe_http_request_json,
)
from monika.infrastructure.discovery.harness_probes import (
    AcpLister,
    CliRunner,
    probe_antigravity_models,
    probe_opencode_models,
)
from monika.infrastructure.discovery.http_probes import (
    probe_anthropic_models,
    probe_google_gemini_models,
    probe_ollama_models,
    probe_openai_compat_models,
    probe_openrouter_models,
)

logger = logging.getLogger("TradingAgent.Discovery.Runner")


async def run_provider_discovery(
    provider: ProviderSpec,
    *,
    include_cli: bool = True,
    timeout: float = 15.0,
    fetcher: HttpFetcher = safe_http_get_json,
    cli_runner: Optional[CliRunner] = None,
    acp_lister: Optional[AcpLister] = None,
) -> ProviderDiscoveryResult:
    """Dispatch live model discovery for `provider` using the appropriate protocol probe."""
    if not provider.discovery.enabled:
        return ProviderDiscoveryResult(
            provider_id=provider.id,
            status="skipped",
            models=(),
            fetched_at=now_utc_iso(),
            error="discovery_disabled",
        )

    if provider.id == "openrouter":
        return await probe_openrouter_models(provider, fetcher=fetcher, timeout=timeout)
    if provider.protocol == "google_gemini" or provider.id == "gemini":
        return await probe_google_gemini_models(provider, fetcher=fetcher, timeout=timeout)
    if provider.protocol == "anthropic_messages" or provider.id == "anthropic":
        return await probe_anthropic_models(provider, fetcher=fetcher, timeout=timeout)
    if provider.id == "ollama" or provider.api_style == "ollama":
        return await probe_ollama_models(provider, fetcher=fetcher, timeout=timeout)
    if provider.protocol == "opencode_harness" or provider.id in ("opencode", "opencode_go"):
        return await probe_opencode_models(
            provider,
            fetcher=fetcher,
            cli_runner=cli_runner,
            acp_lister=acp_lister,
            include_cli=include_cli,
            timeout=timeout,
        )
    if provider.protocol == "antigravity_acp" or provider.id == "antigravity":
        return await probe_antigravity_models(provider, fetcher=fetcher, timeout=timeout)
    return await probe_openai_compat_models(provider, fetcher=fetcher, timeout=timeout)


def _build_smoke_request(
    route: ResolvedModelRoute,
    api_key: Optional[str],
) -> tuple[str, str, dict[str, str], Optional[dict[str, object]]]:
    base = (route.base_url or resolve_effective_base_url(route.provider_spec, route.model_spec) or "").rstrip("/")
    headers = dict(route.extra_headers)
    proto = route.protocol
    wire = route.wire_model

    if proto == "google_gemini":
        eff_base = base or "https://generativelanguage.googleapis.com/v1beta"
        if not eff_base.endswith("/models"):
            url = f"{eff_base}/models/{wire}:generateContent"
        else:
            url = f"{eff_base}/{wire}:generateContent"
        if api_key:
            headers["x-goog-api-key"] = api_key
        body: dict[str, object] = {
            "contents": [{"role": "user", "parts": [{"text": "ping"}]}],
            "generationConfig": {"maxOutputTokens": 1},
        }
        return "POST", url, headers, body

    if proto == "anthropic_messages":
        eff_base = base or "https://api.anthropic.com"
        url = f"{eff_base}/messages" if eff_base.endswith("/v1") else f"{eff_base}/v1/messages"
        if api_key:
            headers["x-api-key"] = api_key
        headers.setdefault("anthropic-version", "2023-06-01")
        body = {
            "model": wire,
            "max_tokens": 1,
            "messages": [{"role": "user", "content": "ping"}],
        }
        return "POST", url, headers, body

    if proto == "antigravity_acp":
        eff_base = base or "http://127.0.0.1:8877/v1"
        token = api_key or _antigravity_bridge.get_antigravity_bridge_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        suffix = (
            f"?profile={route.antigravity_profile_id}" if route.antigravity_profile_id not in (None, "default") else ""
        )
        return "GET", f"{eff_base}/models{suffix}", headers, None

    if proto in ("opencode_harness", "codex_acp", "claude_agent") and not base:
        return "GET", "https://opencode.ai/console/api/v1/models", headers, None

    eff_base = base or "https://api.openai.com/v1"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    is_embedding = route.model_spec is not None and route.model_spec.capabilities.model_class == "embedding"
    if is_embedding:
        return "POST", f"{eff_base}/embeddings", headers, {"model": wire, "input": "ping"}

    if proto == "openai_responses":
        return "POST", f"{eff_base}/responses", headers, {"model": wire, "input": "ping", "max_output_tokens": 16}

    if route.base_provider_id == "ollama":
        root = eff_base[:-3] if eff_base.endswith("/v1") else eff_base
        return "GET", f"{root}/api/tags", headers, None

    return (
        "POST",
        f"{eff_base}/chat/completions",
        headers,
        {"model": wire, "max_tokens": 1, "messages": [{"role": "user", "content": "ping"}]},
    )


async def smoke_probe_model(
    route: ResolvedModelRoute,
    *,
    requester: HttpRequester = safe_http_request_json,
    timeout: float = 15.0,
) -> ModelProbeResult:
    """Run a fail-closed, SSRF-safe non-trading smoke test against a resolved model route."""
    if not route.enabled:
        return ModelProbeResult(
            ok=False,
            provider_id=route.provider_id,
            model_id=route.canonical_model_id,
            wire_model=route.wire_model,
            error="provider_or_model_disabled",
        )

    pspec = route.provider_spec
    allow_local = pspec.allow_local_endpoint if pspec is not None else False
    api_key = resolve_credential(route.api_key_env, route.fallback_api_key_envs)
    requires_key = pspec is not None and pspec.auth_mode == "api_key" and pspec.kind not in ("local", "harness")
    if requires_key and not api_key:
        return ModelProbeResult(
            ok=False,
            provider_id=route.provider_id,
            model_id=route.canonical_model_id,
            wire_model=route.wire_model,
            error=f"missing_api_key:{route.api_key_env or route.base_provider_id}",
        )

    method, url, headers, body = _build_smoke_request(route, api_key)
    t0 = time.monotonic()
    resp = await requester(method, url, headers, body, allow_local, timeout)
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    ok = 200 <= resp.status < 300 and not resp.error
    safe_err = redact_sensitive_text(resp.error) if resp.error else (None if ok else f"HTTP {resp.status}")
    return ModelProbeResult(
        ok=ok,
        provider_id=route.provider_id,
        model_id=route.canonical_model_id,
        wire_model=route.wire_model,
        latency_ms=elapsed_ms,
        status_code=resp.status or None,
        error=safe_err,
    )


__all__ = ["run_provider_discovery", "smoke_probe_model"]
