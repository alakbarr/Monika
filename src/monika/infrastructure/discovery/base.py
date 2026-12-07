# ==============================================================================
# File: infrastructure/discovery/base.py
# ==============================================================================

"""
SSRF-hardened async HTTP transport, credential lookup, and shared discovery helpers.

Every upstream network request in `infrastructure/discovery` passes:
  1. `validate_provider_url_syntax(..., allow_local_endpoint=...)`
  2. `async_validate_request_url(...)` + `SSRFPinningResolver` for non-local targets
  3. `allow_redirects=False`, `trust_env=False`, `asyncio.timeout(...)`, size cap
  4. `redact_sensitive_text(...)` on all returned error strings
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import ipaddress
import json
import os
from typing import Optional
from urllib.parse import urlsplit

import aiohttp

from monika.core.models.resolver import resolve_effective_base_url
from monika.core.models.schema import ProviderSpec, validate_provider_url_syntax
from monika.core.security.credential_vault import vault
from monika.core.security.log_redactor import redact_sensitive_text
from monika.core.security.ssrf_guard import (
    SSRFPinningResolver,
    SSRFViolationError,
    async_validate_request_url,
    canonicalize_ip_or_host,
)

MAX_DISCOVERY_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MiB hard cap


@dataclass(frozen=True)
class ProbeHttpResponse:
    """Bounded result from a discovery or smoke-probe HTTP request."""

    status: int
    payload: object
    error: Optional[str] = None


HttpFetcher = Callable[[str, dict[str, str], bool, float], Awaitable[ProbeHttpResponse]]
HttpRequester = Callable[
    [str, str, dict[str, str], Optional[dict[str, object]], bool, float], Awaitable[ProbeHttpResponse]
]


def now_utc_iso() -> str:
    """Return current timezone-aware UTC ISO-8601 timestamp."""
    return datetime.now(timezone.utc).isoformat()


def resolve_credential(env_name: Optional[str], fallback_envs: Sequence[str] = ()) -> Optional[str]:
    """Resolve first non-empty secret from encrypted vault or environment variables."""
    candidates: list[str] = []
    if env_name and env_name.strip():
        candidates.append(env_name.strip())
    for fb in fallback_envs:
        if fb and fb.strip() and fb.strip() not in candidates:
            candidates.append(fb.strip())

    for key in candidates:
        val = vault.get_secret(key) or os.environ.get(key)
        if val and val.strip():
            return val.strip()
    return None


def _is_declared_local_target(url: str) -> bool:
    raw_host = (urlsplit(url).hostname or "").strip().lower().rstrip(".")
    if not raw_host:
        return False
    canon = canonicalize_ip_or_host(raw_host)
    try:
        ip_obj = ipaddress.ip_address(canon)
        inner = ip_obj.ipv4_mapped if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped else ip_obj
        return bool(inner.is_loopback or inner.is_private)
    except ValueError:
        return (
            raw_host in {"localhost", "ip6-localhost"}
            or "." not in raw_host
            or raw_host.endswith((".localhost", ".local", ".lan", ".internal"))
        )


def resolve_probe_endpoint(provider: ProviderSpec, suffix: str) -> Optional[str]:
    """Return configured discovery endpoint or derive one cleanly from provider base_url."""
    if provider.discovery.models_endpoint:
        return provider.discovery.models_endpoint
    eff_base = resolve_effective_base_url(provider)
    if not eff_base:
        return None
    clean_base = eff_base.rstrip("/")
    clean_suffix = suffix if suffix.startswith("/") else f"/{suffix}"
    return f"{clean_base}{clean_suffix}"


async def safe_http_request_json(
    method: str,
    url: str,
    headers: Optional[Mapping[str, str]] = None,
    json_body: Optional[dict[str, object]] = None,
    allow_local_endpoint: bool = False,
    timeout: float = 15.0,
    max_bytes: int = MAX_DISCOVERY_RESPONSE_BYTES,
) -> ProbeHttpResponse:
    """Execute an SSRF-validated, timeout-bounded, redirect-blocking HTTP JSON request."""
    try:
        clean_url = validate_provider_url_syntax(url, allow_local_endpoint=allow_local_endpoint)
        is_local_target = allow_local_endpoint and _is_declared_local_target(clean_url)
        if not is_local_target:
            await async_validate_request_url(clean_url)
            connector: aiohttp.BaseConnector = aiohttp.TCPConnector(
                resolver=SSRFPinningResolver(cache_ttl_seconds=60.0, maxsize=64)
            )
        else:
            connector = aiohttp.TCPConnector()
    except (SSRFViolationError, ValueError) as exc:
        return ProbeHttpResponse(status=0, payload=None, error=redact_sensitive_text(str(exc)))

    req_headers = {"Accept": "application/json", **dict(headers or {})}
    try:
        async with aiohttp.ClientSession(connector=connector, trust_env=False) as session:
            async with asyncio.timeout(max(0.5, float(timeout))):
                async with session.request(
                    method.upper(),
                    clean_url,
                    headers=req_headers,
                    json=json_body,
                    allow_redirects=False,
                ) as resp:
                    if 300 <= resp.status < 400:
                        return ProbeHttpResponse(
                            status=resp.status,
                            payload=None,
                            error=f"HTTP redirect ({resp.status}) rejected for SSRF safety",
                        )
                    raw_bytes = await resp.content.read(max_bytes + 1)
                    if len(raw_bytes) > max_bytes:
                        return ProbeHttpResponse(
                            status=resp.status,
                            payload=None,
                            error=f"Response exceeded {max_bytes} byte safety ceiling",
                        )
                    decoded = raw_bytes.decode("utf-8", errors="replace").strip()
                    if not decoded:
                        return ProbeHttpResponse(status=resp.status, payload={})
                    try:
                        parsed: object = json.loads(decoded)
                    except json.JSONDecodeError:
                        parsed = {"_raw_text": decoded[:512]}
                    err_msg = None if 200 <= resp.status < 300 else f"HTTP {resp.status}"
                    return ProbeHttpResponse(status=resp.status, payload=parsed, error=err_msg)
    except asyncio.CancelledError:
        raise
    except (asyncio.TimeoutError, aiohttp.ClientError, OSError, ValueError) as exc:
        msg = redact_sensitive_text(str(exc) or exc.__class__.__name__)
        return ProbeHttpResponse(status=0, payload=None, error=msg)


async def safe_http_get_json(
    url: str,
    headers: Optional[dict[str, str]] = None,
    allow_local_endpoint: bool = False,
    timeout: float = 15.0,
) -> ProbeHttpResponse:
    """Convenience SSRF-safe GET JSON wrapper used as default `HttpFetcher`."""
    return await safe_http_request_json(
        "GET",
        url,
        headers=headers,
        json_body=None,
        allow_local_endpoint=allow_local_endpoint,
        timeout=timeout,
    )


__all__ = [
    "HttpFetcher",
    "HttpRequester",
    "MAX_DISCOVERY_RESPONSE_BYTES",
    "ProbeHttpResponse",
    "now_utc_iso",
    "resolve_credential",
    "resolve_probe_endpoint",
    "safe_http_get_json",
    "safe_http_request_json",
]
