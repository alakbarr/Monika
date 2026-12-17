# ==============================================================================
# File: security/ssrf_guard.py
# Monika Defensive Shield: Server-Side Request Forgery (SSRF) Guard
# ==============================================================================

"""
SSRF Protection Firewall & DNS Resolver Guard.

Prevents unauthorized requests from Monika's scrapers, RSS feeds,
webhook dispatchers, and web readers to:
1. Internal loopback (127.0.0.1, localhost, ::1)
2. Cloud Instance Metadata Services (169.254.169.254, metadata.google.internal)
3. Private Corporate & Home Subnets (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16)
4. Non-HTTP protocols (file://, gopher://, dict://, ftp://)
5. Dangerous Ports (SSH 22, Telnet 23, SMTP 25, Redis 6379, Postgres 5432)
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import ipaddress
import logging
import socket
from typing import Any, Optional, Set
from urllib.parse import urlparse

from aiohttp.abc import AbstractResolver, ResolveResult

from monika.core.primitives.bounded_lru_cache import BoundedLRUCache
from monika.core.security._url_ip_rules import (
    ALLOWED_DEFAULT_PORTS,
    BLOCKED_HOSTNAMES,
    BLOCKED_NETWORKS,
    SAFE_SCHEMES,
    canonicalize_ip_or_host,
    is_ip_private_or_reserved,
)

logger = logging.getLogger("monika.core.security.ssrf_guard")
_QUIET_DNS_FAILURE: ContextVar[bool] = ContextVar("ssrf_quiet_dns_failure", default=False)


@contextmanager
def quiet_dns_warnings() -> Iterator[None]:
    """Downgrade fail-closed DNS resolution failures to DEBUG for browser subresources."""
    token = _QUIET_DNS_FAILURE.set(True)
    try:
        yield
    finally:
        _QUIET_DNS_FAILURE.reset(token)


class SSRFViolationError(PermissionError):
    """Raised when an outbound URL violates SSRF safety rules."""

    pass


def _is_blocked_hostname(hostname: str) -> bool:
    clean = hostname.strip().rstrip(".").lower()
    if clean in BLOCKED_HOSTNAMES or clean.endswith(".localhost"):
        return True
    return False


def _validate_url_base(url: str, allowed_ports: set[int] | None = None) -> tuple[str, str, int, bool]:
    """Validate scheme, host, port, and literal IP without performing DNS resolution."""
    if not url or not isinstance(url, str):
        raise SSRFViolationError("Empty or invalid URL provided")

    cleaned_url = url.strip()
    parsed = urlparse(cleaned_url)

    if parsed.scheme.lower() not in SAFE_SCHEMES:
        raise SSRFViolationError(f"Unsupported or dangerous URI scheme '{parsed.scheme}'. Only HTTP/HTTPS allowed.")

    raw_hostname = (parsed.hostname or "").strip().rstrip(".").lower()
    if not raw_hostname:
        raise SSRFViolationError(f"Missing hostname in URL: {url}")

    hostname = canonicalize_ip_or_host(raw_hostname)

    if _is_blocked_hostname(hostname) or _is_blocked_hostname(raw_hostname):
        raise SSRFViolationError(f"Access to blocked internal host '{raw_hostname}' is denied.")

    if parsed.port is not None:
        port = parsed.port
        if port <= 0 or port > 65535:
            raise SSRFViolationError(f"Access to invalid port {port} is denied by SSRF policy.")
    else:
        port = 443 if parsed.scheme.lower() == "https" else 80

    valid_ports = allowed_ports or ALLOWED_DEFAULT_PORTS
    if port not in valid_ports:
        raise SSRFViolationError(f"Access to non-standard port {port} is denied by SSRF policy.")

    try:
        ipaddress.ip_address(hostname)
        if is_ip_private_or_reserved(hostname):
            raise SSRFViolationError(f"Access to private/reserved IP {hostname} is blocked.")
        return cleaned_url, hostname, port, True
    except ValueError:
        return cleaned_url, hostname, port, False


def resolve_allowed_ports(settings: dict[str, Any] | None = None) -> set[int]:
    """Resolve SSRF allowed ports from `security.ssrf_allowed_ports` or fail-closed defaults."""
    if isinstance(settings, dict):
        sec_cfg = settings.get("security")
        if isinstance(sec_cfg, dict) and isinstance(sec_cfg.get("ssrf_allowed_ports"), list):
            ports = {int(p) for p in sec_cfg["ssrf_allowed_ports"] if isinstance(p, int) and 1 <= p <= 65535}
            if ports:
                return ports
    return set(ALLOWED_DEFAULT_PORTS)


def validate_url_syntax(
    url: str,
    allowed_ports: set[int] | None = None,
    *,
    settings: dict[str, Any] | None = None,
) -> tuple[str, str, int, bool]:
    """Validate URL scheme, blocked hostnames, port, and literal IPs without DNS lookup."""
    eff_ports = allowed_ports if allowed_ports is not None else (resolve_allowed_ports(settings) if settings else None)
    return _validate_url_base(url, allowed_ports=eff_ports)


def _verify_resolved_addrs(hostname: str, resolved_addrs: list[Any], port: int = 0) -> list[ResolveResult]:
    if not resolved_addrs:
        raise SSRFViolationError(f"DNS resolution returned no addresses for host '{hostname}'. SSRF blocked.")
    validated: list[ResolveResult] = []
    for family, _socktype, proto, _canonname, sockaddr in resolved_addrs:
        resolved_ip = str(sockaddr[0])
        if is_ip_private_or_reserved(resolved_ip):
            raise SSRFViolationError(
                f"Domain '{hostname}' resolved to private/reserved IP {resolved_ip}. SSRF blocked."
            )
        validated.append(
            ResolveResult(
                hostname=hostname,
                host=resolved_ip,
                port=port,
                family=family,
                proto=proto,
                flags=socket.AI_NUMERICHOST,
            )
        )
    return validated


def resolve_and_validate_ips(hostname: str, port: int = 0, family: int = socket.AF_UNSPEC) -> list[ResolveResult]:
    """Resolve hostname synchronously and return pinned public IP ResolveResults or fail closed."""
    clean = canonicalize_ip_or_host(hostname)
    if not clean or _is_blocked_hostname(clean) or _is_blocked_hostname(hostname):
        raise SSRFViolationError(f"Access to blocked internal host '{hostname}' is denied.")
    try:
        ip_obj = ipaddress.ip_address(clean)
        if is_ip_private_or_reserved(clean):
            raise SSRFViolationError(f"Access to private/reserved IP {clean} is blocked.")
        addr_family = socket.AF_INET6 if isinstance(ip_obj, ipaddress.IPv6Address) else socket.AF_INET
        return [
            ResolveResult(
                hostname=hostname,
                host=str(ip_obj),
                port=port,
                family=addr_family,
                proto=socket.IPPROTO_TCP,
                flags=socket.AI_NUMERICHOST,
            )
        ]
    except ValueError as exc:
        logger.debug("Host %r is not a literal IP address; using DNS validation: %s", clean, exc)

    try:
        resolved_addrs = socket.getaddrinfo(clean, port, family=family, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise SSRFViolationError(
            f"DNS resolution failed for host '{hostname}': access denied by fail-closed SSRF policy."
        ) from e
    return _verify_resolved_addrs(hostname, resolved_addrs, port=port)


async def async_resolve_and_validate_ips(
    hostname: str, port: int = 0, family: int = socket.AF_UNSPEC
) -> list[ResolveResult]:
    """Resolve hostname asynchronously in a worker thread and return pinned public IP ResolveResults."""
    return await asyncio.to_thread(resolve_and_validate_ips, hostname, port, family)


class SSRFPinningResolver(AbstractResolver):
    """aiohttp DNS resolver pinning connections directly to SSRF-validated public IPs."""

    def __init__(self, cache_ttl_seconds: float = 60.0, maxsize: int = 256) -> None:
        self._dns_cache: BoundedLRUCache[tuple[str, int, int], list[ResolveResult]] = BoundedLRUCache(
            maxsize=maxsize,
            default_ttl_seconds=cache_ttl_seconds,
        )

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_UNSPEC
    ) -> list[ResolveResult]:
        cache_key = (host.strip().rstrip(".").lower(), int(port), int(family))
        cached = self._dns_cache.get(cache_key)
        if cached is not None:
            return list(cached)
        # Fail-closed errors (including SSRFViolationError) propagate and are NEVER cached.
        results = await async_resolve_and_validate_ips(host, port=port, family=int(family))
        if results:
            self._dns_cache.put(cache_key, list(results))
        return results

    async def close(self) -> None:
        return None


def validate_request_url(
    url: str,
    allowed_ports: set[int] | None = None,
    *,
    settings: dict[str, Any] | None = None,
) -> str:
    """
    Validates that a URL is safe for outbound requests.
    Resolves domain DNS and blocks private/metadata destinations.
    Enforces Fail-Closed security: unresolvable domains or non-standard IPs are rejected.
    Returns cleaned canonical URL, or raises SSRFViolationError.
    """
    eff_ports = allowed_ports if allowed_ports is not None else (resolve_allowed_ports(settings) if settings else None)
    cleaned_url, hostname, port, is_literal_ip = _validate_url_base(url, allowed_ports=eff_ports)
    if is_literal_ip:
        return cleaned_url

    try:
        resolved_addrs = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
        _verify_resolved_addrs(hostname, resolved_addrs, port=port)
    except socket.gaierror as e:
        if _QUIET_DNS_FAILURE.get():
            logger.debug(f"[SSRFGuard] Subresource DNS resolution failed for host '{hostname}': {e}")
        else:
            logger.warning(f"[SSRFGuard] DNS resolution failed for host '{hostname}': {e}")
        raise SSRFViolationError(
            f"DNS resolution failed for host '{hostname}': access denied by fail-closed SSRF policy."
        ) from e

    return cleaned_url


async def async_validate_request_url(url: str, allowed_ports: set[int] | None = None) -> str:
    """Async counterpart to validate_request_url that offloads DNS resolution to a worker thread."""
    cleaned_url, hostname, port, is_literal_ip = _validate_url_base(url, allowed_ports=allowed_ports)
    if is_literal_ip:
        return cleaned_url

    try:
        resolved_addrs = await asyncio.to_thread(socket.getaddrinfo, hostname, port, proto=socket.IPPROTO_TCP)
        _verify_resolved_addrs(hostname, resolved_addrs, port=port)
    except socket.gaierror as e:
        if _QUIET_DNS_FAILURE.get():
            logger.debug(f"[SSRFGuard] Subresource DNS resolution failed for host '{hostname}': {e}")
        else:
            logger.warning(f"[SSRFGuard] DNS resolution failed for host '{hostname}': {e}")
        raise SSRFViolationError(
            f"DNS resolution failed for host '{hostname}': access denied by fail-closed SSRF policy."
        ) from e

    return cleaned_url


def is_url_safe(url: str) -> bool:
    """Safe boolean checker that does not raise exceptions."""
    try:
        validate_request_url(url)
        return True
    except SSRFViolationError, Exception:
        return False
