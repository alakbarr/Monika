"""Scoped Local Dev-Server URL Policy & Browser Session Telemetry Buffers."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional
from urllib.parse import urlparse

from monika.core.security._url_ip_rules import canonicalize_ip_or_host
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import SSRFViolationError, async_validate_request_url

_MAX_TELEMETRY_ITEMS = 50
_BASE_BLOCKED_LOOPBACK_PORTS: frozenset[int] = frozenset(
    {22, 23, 25, 5672, 6379, 8000, 8877, 18811, 18812, 18813, *range(5432, 5500)}
)
SCOPED_LOOPBACK_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})

TELEMETRY_HOST_SUFFIXES: frozenset[str] = frozenset(
    {
        "googlesyndication.com",
        "doubleclick.net",
        "googletagmanager.com",
        "google-analytics.com",
        "amazon-adsystem.com",
        "taboola.com",
        "outbrain.com",
        "criteo.com",
        "pubmatic.com",
        "adnxs.com",
        "rubiconproject.com",
        "openx.net",
        "casalemedia.com",
        "quantserve.com",
        "scorecardresearch.com",
        "moatads.com",
        "hotjar.com",
        "clarity.ms",
        "facebook.net",
        "omtrdc.net",
        "demdex.net",
        "adobedtm.com",
        "sentry.io",
        "newrelic.com",
        "nr-data.net",
        "datadoghq.com",
        "optimizely.com",
        "chartbeat.com",
        "teads.tv",
        "smartadserver.com",
        "yieldmo.com",
        "bidswitch.net",
        "adsrvr.org",
    }
)

ARIA_DISCOVERY_JS = """
() => {
  const candidates = Array.from(
    document.querySelectorAll(
      'a[href], button, input, select, textarea, [role="button"], [role="link"], [role="textbox"], [tabindex]'
    )
  );
  const out = [];
  for (const el of candidates) {
    if (out.length >= 100) break;
    const rect = typeof el.getBoundingClientRect === 'function' ? el.getBoundingClientRect() : null;
    if (rect && rect.width === 0 && rect.height === 0) continue;
    const idx = out.length + 1;
    const ref = 'e' + idx;
    try { el.setAttribute('data-monika-aria-ref', ref); } catch (e) {}
    const label = (
      el.getAttribute('aria-label')
      || el.innerText
      || el.value
      || el.getAttribute('placeholder')
      || el.getAttribute('name')
      || ''
    ).trim().slice(0, 120);
    out.push({
      tag: (el.tagName || '').toLowerCase(),
      role: el.getAttribute('role') || (el.tagName || '').toLowerCase(),
      label: label,
      name: el.getAttribute('name') || '',
      id: el.id || '',
      placeholder: el.getAttribute('placeholder') || '',
      href: el.getAttribute('href') || '',
      selector: "[data-monika-aria-ref='" + ref + "']",
    });
  }
  return out;
}
"""


def get_permanent_blocked_loopback_ports() -> frozenset[int]:
    """Return non-overridable denylisted internal ports (Dashboard, Gateway, DB, Redis, MT5)."""
    blocked = set(_BASE_BLOCKED_LOOPBACK_PORTS)
    for env_key in ("DASHBOARD_PORT", "MT5_GATEWAY_PORT"):
        raw = str(os.environ.get(env_key, "") or "").strip()
        if raw.isdigit():
            blocked.add(int(raw))
    return frozenset(blocked)


def validate_scoped_dev_port(port: int) -> int:
    """Validate an ephemeral loopback dev-server port outside privileged & denylisted ports."""
    if isinstance(port, bool) or not isinstance(port, int) or port < 1024 or port > 65535:
        raise ValueError(f"Scoped dev server port must be in [1024, 65535]: {port!r}")
    if port in get_permanent_blocked_loopback_ports():
        raise ValueError(f"Port {port} is permanently denylisted (Dashboard/Gateway/DB/MT5).")
    return port


def is_scoped_loopback_allowed(
    host: str,
    port: int,
    allowed_loopback_ports: Optional[Iterable[int]],
) -> bool:
    """Return True strictly when `(host, port)` targets an explicitly allowed ephemeral dev server."""
    if not allowed_loopback_ports:
        return False
    clean_host = (host or "").strip().strip("[]").rstrip(".").lower()
    canon_host = canonicalize_ip_or_host(clean_host)
    if canon_host not in SCOPED_LOOPBACK_HOSTS:
        return False
    if port in get_permanent_blocked_loopback_ports():
        return False
    return int(port) in set(allowed_loopback_ports)


async def validate_browser_navigation_url(
    url: str,
    *,
    allowed_schemes: frozenset[str],
    allowed_loopback_ports: Optional[Iterable[int]],
    error_cls: type[Exception],
    async_validator: Optional[Callable[[str], Awaitable[str]]] = None,
) -> str:
    """Validate browser target URL enforcing HTTP(S), public SSRF checks, and scoped loopback rules."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise error_cls("Empty browser navigation URL rejected.")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in allowed_schemes:
        raise error_cls(f"Unsupported browser URI scheme '{scheme}'. Only public http/https URLs are permitted.")
    host = (parsed.hostname or "").strip().rstrip(".")
    try:
        port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise error_cls(f"Invalid port in browser URL: {exc}") from exc
    if is_scoped_loopback_allowed(host, port, allowed_loopback_ports):
        return cleaned
    validator = async_validator if async_validator is not None else async_validate_request_url
    try:
        return await validator(cleaned)
    except SSRFViolationError as exc:
        raise error_cls(str(exc)) from exc


async def is_route_request_allowed(
    req_url: str,
    *,
    allowed_schemes: frozenset[str],
    allowed_loopback_ports: Optional[Iterable[int]],
    async_validator: Callable[[str], Awaitable[str]],
) -> bool:
    """Return True when a Playwright route URL satisfies scheme, scoped-loopback, and SSRF checks."""
    parsed = urlparse(req_url)
    scheme = parsed.scheme.lower()
    if scheme not in allowed_schemes:
        return False
    host = (parsed.hostname or "").strip().rstrip(".")
    try:
        port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    except ValueError:
        return False
    if is_scoped_loopback_allowed(host, port, allowed_loopback_ports):
        return True
    try:
        await async_validator(req_url)
        return True
    except SSRFViolationError:
        return False


@dataclass
class SessionTelemetryBuffer:
    """Bounded per-session browser diagnostics collector for autonomous QA."""

    console_errors: List[str] = field(default_factory=list)
    page_errors: List[str] = field(default_factory=list)
    failed_requests: List[Dict[str, Any]] = field(default_factory=list)
    last_screenshot_path: Optional[str] = None

    def _append_bounded(self, bucket: List[Any], item: Any) -> None:
        bucket.append(item)
        if len(bucket) > _MAX_TELEMETRY_ITEMS:
            del bucket[: len(bucket) - _MAX_TELEMETRY_ITEMS]

    def record_console_error(self, text: str) -> None:
        safe = PromptInjectionScanner.sanitize_or_block(str(text or "")[:400], source="browser_console")
        self._append_bounded(self.console_errors, safe)

    def record_page_error(self, text: str) -> None:
        safe = PromptInjectionScanner.sanitize_or_block(str(text or "")[:400], source="browser_page_error")
        self._append_bounded(self.page_errors, safe)

    def record_failed_request(self, *, url: str, method: str = "GET", detail: str = "") -> None:
        self._append_bounded(
            self.failed_requests,
            {
                "url": str(url or "")[:300],
                "method": str(method or "GET")[:16],
                "detail": str(detail or "")[:200],
            },
        )


def attach_page_telemetry_listeners(page: Any, buf: SessionTelemetryBuffer) -> None:
    """Attach non-blocking console, pageerror, and failed-request listeners when Playwright Page supports `.on`."""
    on_fn = getattr(page, "on", None)
    if not callable(on_fn):
        return

    def _on_console(msg: Any) -> None:
        msg_type = str(getattr(msg, "type", "") or "").lower()
        if msg_type == "error":
            raw_txt = msg.text() if callable(getattr(msg, "text", None)) else getattr(msg, "text", str(msg))
            buf.record_console_error(str(raw_txt))

    def _on_page_error(err: Any) -> None:
        buf.record_page_error(str(err))

    def _on_request_failed(req: Any) -> None:
        failure = getattr(req, "failure", None)
        buf.record_failed_request(
            url=str(getattr(req, "url", "") or ""),
            method=str(getattr(req, "method", "GET") or "GET"),
            detail=str(failure or "request_failed"),
        )

    def _on_response(resp: Any) -> None:
        status = getattr(resp, "status", 0)
        if isinstance(status, int) and status >= 400:
            req = getattr(resp, "request", None)
            buf.record_failed_request(
                url=str(getattr(resp, "url", "") or ""),
                method=str(getattr(req, "method", "GET") or "GET") if req is not None else "GET",
                detail=f"http_{status}",
            )

    on_fn("console", _on_console)
    on_fn("pageerror", _on_page_error)
    on_fn("requestfailed", _on_request_failed)
    on_fn("response", _on_response)


__all__ = [
    "ARIA_DISCOVERY_JS",
    "SCOPED_LOOPBACK_HOSTS",
    "SessionTelemetryBuffer",
    "TELEMETRY_HOST_SUFFIXES",
    "attach_page_telemetry_listeners",
    "get_permanent_blocked_loopback_ports",
    "is_route_request_allowed",
    "is_scoped_loopback_allowed",
    "validate_browser_navigation_url",
    "validate_scoped_dev_port",
]
