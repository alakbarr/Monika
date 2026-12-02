# ==============================================================================
# File: infrastructure/network/http_client_factory.py
# Monika Unified Connection-Pooled HTTP Client Factory
# ==============================================================================

"""
High-Performance, Connection-Pooled Asynchronous HTTP Client Factory.

Prevents socket leaks, TLS handshake thrashing, and descriptor exhaustion
by managing long-lived pooled aiohttp.ClientSession instances with:
- Standard API pool (`get_session`) for LLM & broker HTTPS endpoints.
- Zero-Trust public ingestion pool (`get_public_session` / `fetch_public_url`)
  using `SSRFPinningResolver`, `ttl_dns_cache=0`, `trust_env=False`, hop-by-hop
  redirect validation, and strict streaming body size caps.
- Loopback-only local service pool (`get_local_session` / `assert_loopback_url`)
  for local TimesFM / Antigravity / Ollama bridges without proxy leakage.
- Automatic recycling on event loop renewal and graceful shutdown hooks.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import logging
import socket
from typing import Optional
import urllib.parse

import aiohttp

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.core.primitives.bounded_lru_cache import BoundedLRUCache
from monika.core.security.ssrf_guard import (
    SSRFPinningResolver,
    SSRFViolationError,
    async_resolve_and_validate_ips,
    async_validate_request_url,
    canonicalize_ip_or_host,
    validate_url_syntax,
)
from monika.infrastructure.network._conditional_http import ConditionalHeaderCache

logger = logging.getLogger("TradingAgent.Infrastructure.Network")

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_PERMANENT_REDIRECT_STATUSES = frozenset({301, 308})
_REDIRECT_EVICT_STATUSES = frozenset({400, 404, 410})
_DEFAULT_MAX_PUBLIC_BYTES = 2 * 1024 * 1024
_ORIGINAL_ASYNC_VALIDATE_REQUEST_URL = async_validate_request_url


def assert_loopback_url(url: str, *, allowed_ports: set[int] | None = None) -> str:
    """Validate that a local service URL targets loopback strictly over HTTP(S)."""
    if not url or not isinstance(url, str):
        raise SSRFViolationError("Empty or invalid local URL provided.")
    cleaned = url.strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https"):
        raise SSRFViolationError(f"Local service URL must use http/https, got '{parsed.scheme}'.")
    if parsed.username or parsed.password:
        raise SSRFViolationError("Local service URL must not embed credentials.")
    raw_host = (parsed.hostname or "").strip().rstrip(".").lower()
    if not raw_host:
        raise SSRFViolationError("Local service URL is missing a hostname.")

    canon = canonicalize_ip_or_host(raw_host)
    if canon != "localhost":
        try:
            ip_obj = ipaddress.ip_address(canon)
        except ValueError as exc:
            raise SSRFViolationError(f"Local service host '{raw_host}' is not a loopback address.") from exc
        if not ip_obj.is_loopback:
            raise SSRFViolationError(f"Local service host '{raw_host}' is not loopback.")

    if parsed.port is not None:
        port = parsed.port
        if port <= 0 or port > 65535:
            raise SSRFViolationError(f"Invalid loopback port: {port}")
    else:
        port = 443 if parsed.scheme.lower() == "https" else 80

    if allowed_ports is not None and port not in allowed_ports:
        raise SSRFViolationError(f"Port {port} not in allowed loopback ports: {sorted(allowed_ports)}")
    return cleaned


class HttpClientFactory(metaclass=ContainerSingletonMeta):
    """Singleton connection-pooled aiohttp session factory across API, public-SSRF, and loopback pools."""

    _singleton_key = "singleton:http_client_factory"

    def __init__(
        self,
        total_limit: int = 100,
        per_host_limit: int = 10,
        dns_cache_ttl: int = 300,
        keepalive_timeout: float = 60.0,
    ):
        self._total_limit = total_limit
        self._per_host_limit = per_host_limit
        self._dns_cache_ttl = dns_cache_ttl
        self._keepalive_timeout = keepalive_timeout

        self._session: Optional[aiohttp.ClientSession] = None
        self._connector: Optional[aiohttp.TCPConnector] = None
        self._public_session: Optional[aiohttp.ClientSession] = None
        self._public_connector: Optional[aiohttp.TCPConnector] = None
        self._public_resolver: Optional[SSRFPinningResolver] = None
        self._local_session: Optional[aiohttp.ClientSession] = None
        self._local_connector: Optional[aiohttp.TCPConnector] = None
        self._conditional_cache = ConditionalHeaderCache(maxsize=256, ttl_seconds=86400.0)
        self._permanent_redirects: BoundedLRUCache[str, str] = BoundedLRUCache(
            maxsize=256,
            default_ttl_seconds=3600.0,
        )

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._async_lock: Optional[asyncio.Lock] = None
        self._lock_loop: Optional[asyncio.AbstractEventLoop] = None

    @classmethod
    def get_instance(cls) -> HttpClientFactory:
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)

    def _get_lock(self, current_loop: asyncio.AbstractEventLoop) -> asyncio.Lock:
        if self._async_lock is None or self._lock_loop != current_loop:
            self._async_lock = asyncio.Lock()
            self._lock_loop = current_loop
        return self._async_lock

    async def _close_pool_pair(
        self,
        session_attr: str,
        connector_attr: str,
    ) -> None:
        sess = getattr(self, session_attr, None)
        conn = getattr(self, connector_attr, None)
        if sess is not None and not getattr(sess, "closed", False):
            try:
                await sess.close()
            except Exception as e:
                logger.warning(f"[HttpClientFactory] Error closing {session_attr}: {e}")
        setattr(self, session_attr, None)
        if conn is not None and not getattr(conn, "closed", False):
            try:
                await conn.close()
            except Exception as e:
                logger.warning(f"[HttpClientFactory] Error closing {connector_attr}: {e}")
        setattr(self, connector_attr, None)

    async def _recycle_all_if_loop_changed(self, current_loop: asyncio.AbstractEventLoop) -> None:
        if self._loop is not None and self._loop != current_loop:
            await self._close_pool_pair("_session", "_connector")
            await self._close_pool_pair("_public_session", "_public_connector")
            await self._close_pool_pair("_local_session", "_local_connector")

    async def get_session(self) -> aiohttp.ClientSession:
        """
        Retrieves or initializes the active pooled aiohttp ClientSession for trusted API calls.
        Ensures the session matches the currently running event loop.
        """
        current_loop = asyncio.get_running_loop()

        if self._session is not None and not getattr(self._session, "closed", False) and self._loop == current_loop:
            return self._session

        async with self._get_lock(current_loop):
            if self._session is not None and not getattr(self._session, "closed", False) and self._loop == current_loop:
                return self._session

            await self._recycle_all_if_loop_changed(current_loop)
            await self._close_pool_pair("_session", "_connector")

            self._loop = current_loop
            self._connector = aiohttp.TCPConnector(
                limit=self._total_limit,
                limit_per_host=self._per_host_limit,
                ttl_dns_cache=self._dns_cache_ttl,
                keepalive_timeout=self._keepalive_timeout,
            )
            default_timeout = aiohttp.ClientTimeout(total=30.0, connect=10.0)
            self._session = aiohttp.ClientSession(
                connector=self._connector,
                timeout=default_timeout,
            )
            logger.debug(
                f"[HttpClientFactory] Initialized shared connection pool (limit={self._total_limit}, "
                f"per_host={self._per_host_limit}, dns_ttl={self._dns_cache_ttl}s)"
            )
            return self._session

    async def get_public_session(self) -> aiohttp.ClientSession:
        """
        Retrieves or initializes the SSRF-pinned aiohttp ClientSession for untrusted external ingestion.
        Enforces `SSRFPinningResolver`, `ttl_dns_cache=0`, and `trust_env=False`.
        """
        current_loop = asyncio.get_running_loop()

        if (
            self._public_session is not None
            and not getattr(self._public_session, "closed", False)
            and self._loop == current_loop
        ):
            return self._public_session

        async with self._get_lock(current_loop):
            if (
                self._public_session is not None
                and not getattr(self._public_session, "closed", False)
                and self._loop == current_loop
            ):
                return self._public_session

            await self._recycle_all_if_loop_changed(current_loop)
            await self._close_pool_pair("_public_session", "_public_connector")

            self._loop = current_loop
            self._public_resolver = SSRFPinningResolver(cache_ttl_seconds=60.0, maxsize=256)
            self._public_connector = aiohttp.TCPConnector(
                limit=self._total_limit,
                limit_per_host=self._per_host_limit,
                ttl_dns_cache=0,
                keepalive_timeout=self._keepalive_timeout,
                resolver=self._public_resolver,
            )
            default_timeout = aiohttp.ClientTimeout(total=30.0, connect=10.0)
            self._public_session = aiohttp.ClientSession(
                connector=self._public_connector,
                timeout=default_timeout,
                trust_env=False,
                cookie_jar=aiohttp.DummyCookieJar(),
            )
            logger.debug("[HttpClientFactory] Initialized SSRF-pinned public ingestion pool.")
            return self._public_session

    async def get_local_session(self) -> aiohttp.ClientSession:
        """
        Retrieves or initializes a proxy-free aiohttp ClientSession for verified loopback sidecars/bridges.
        """
        current_loop = asyncio.get_running_loop()

        if (
            self._local_session is not None
            and not getattr(self._local_session, "closed", False)
            and self._loop == current_loop
        ):
            return self._local_session

        async with self._get_lock(current_loop):
            if (
                self._local_session is not None
                and not getattr(self._local_session, "closed", False)
                and self._loop == current_loop
            ):
                return self._local_session

            await self._recycle_all_if_loop_changed(current_loop)
            await self._close_pool_pair("_local_session", "_local_connector")

            self._loop = current_loop
            self._local_connector = aiohttp.TCPConnector(
                limit=max(10, self._per_host_limit * 2),
                limit_per_host=self._per_host_limit,
                ttl_dns_cache=0,
                keepalive_timeout=self._keepalive_timeout,
            )
            default_timeout = aiohttp.ClientTimeout(total=30.0, connect=5.0)
            self._local_session = aiohttp.ClientSession(
                connector=self._local_connector,
                timeout=default_timeout,
                trust_env=False,
            )
            logger.debug("[HttpClientFactory] Initialized loopback-only connection pool.")
            return self._local_session

    async def _validate_public_hop(self, url: str, *, allowed_ports: set[int] | None = None) -> str:
        """Validate URL syntax/IP/DNS once per hop, warming SSRFPinningResolver's 60s cache when active."""
        if async_validate_request_url is not _ORIGINAL_ASYNC_VALIDATE_REQUEST_URL:
            return await async_validate_request_url(url, allowed_ports=allowed_ports)
        cleaned_url, hostname, port, is_literal_ip = validate_url_syntax(url, allowed_ports=allowed_ports)
        if not is_literal_ip:
            if self._public_resolver is not None:
                await self._public_resolver.resolve(hostname, port, socket.AF_UNSPEC)
            else:
                await async_resolve_and_validate_ips(hostname, port=port, family=socket.AF_UNSPEC)
        return cleaned_url

    async def fetch_public_url(
        self,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        max_bytes: int = _DEFAULT_MAX_PUBLIC_BYTES,
        max_redirects: int = 5,
        timeout_seconds: float = 15.0,
        allowed_ports: set[int] | None = None,
        use_conditional_cache: bool = False,
    ) -> tuple[int, str, bytes]:
        """
        Fetch a public HTTP(S) URL using the SSRF-pinned session with hop-by-hop redirect
        validation, optional in-memory ETag/Last-Modified 304 cache, and strict streaming body cap.
        Returns: (status_code, content_type, body_bytes)
        """
        session = await self.get_public_session()
        initial_url = await self._validate_public_hop(url, allowed_ports=allowed_ports)
        base_headers = {
            k: v for k, v in (headers or {}).items() if k.lower() not in ("if-none-match", "if-modified-since")
        }
        caller_cond_headers = {
            k: v for k, v in (headers or {}).items() if k.lower() in ("if-none-match", "if-modified-since")
        }

        current_url = initial_url
        used_cached_redirect = False
        if use_conditional_cache:
            cached_target = self._permanent_redirects.get(initial_url)
            if cached_target is not None:
                current_url = await self._validate_public_hop(cached_target, allowed_ports=allowed_ports)
                used_cached_redirect = True

        effective_cap = max(1, int(max_bytes))

        async with asyncio.timeout(timeout_seconds):
            while True:
                all_permanent_redirects = True
                followed_redirect = False
                restart_from_initial = False
                for hop in range(max_redirects + 1):
                    hop_headers = dict(base_headers)
                    if hop == 0 and caller_cond_headers and not used_cached_redirect:
                        hop_headers.update(caller_cond_headers)
                    if use_conditional_cache:
                        self._conditional_cache.apply_headers(current_url, hop_headers)

                    req_timeout = aiohttp.ClientTimeout(total=timeout_seconds, connect=min(10.0, timeout_seconds))
                    try:
                        async with session.get(
                            current_url,
                            headers=hop_headers,
                            allow_redirects=False,
                            timeout=req_timeout,
                        ) as resp:
                            if resp.status in _REDIRECT_STATUSES:
                                location = resp.headers.get("Location") or resp.headers.get("location")
                                if not location:
                                    return resp.status, str(resp.headers.get("Content-Type", "")), b""
                                if resp.status not in _PERMANENT_REDIRECT_STATUSES:
                                    all_permanent_redirects = False
                                next_url = urllib.parse.urljoin(current_url, location.strip())
                                current_url = await self._validate_public_hop(next_url, allowed_ports=allowed_ports)
                                followed_redirect = True
                                continue

                            if resp.status == 304:
                                if use_conditional_cache:
                                    if followed_redirect and all_permanent_redirects:
                                        self._permanent_redirects.put(initial_url, current_url)
                                    self._conditional_cache.store_from_response(current_url, resp.headers)
                                return 304, "", b""

                            if used_cached_redirect and (resp.status in _REDIRECT_EVICT_STATUSES or resp.status >= 500):
                                self._permanent_redirects.invalidate(initial_url)
                                current_url = initial_url
                                used_cached_redirect = False
                                restart_from_initial = True
                                break

                            content_len_hdr = resp.headers.get("Content-Length")
                            if content_len_hdr is not None:
                                try:
                                    if int(content_len_hdr) > effective_cap:
                                        raise ValueError(
                                            f"Response Content-Length {content_len_hdr} exceeds cap {effective_cap} bytes"
                                        )
                                except ValueError as exc:
                                    if "exceeds cap" in str(exc):
                                        raise

                            buf = bytearray()
                            async for chunk in resp.content.iter_chunked(65536):
                                buf.extend(chunk)
                                if len(buf) > effective_cap:
                                    raise ValueError(
                                        f"Response body exceeded maximum allowed cap of {effective_cap} bytes"
                                    )

                            if use_conditional_cache and 200 <= resp.status < 300:
                                if followed_redirect and all_permanent_redirects:
                                    self._permanent_redirects.put(initial_url, current_url)
                                self._conditional_cache.store_from_response(current_url, resp.headers)
                            content_type = str(resp.headers.get("Content-Type", ""))
                            return resp.status, content_type, bytes(buf)
                    except aiohttp.ClientError:
                        if used_cached_redirect:
                            self._permanent_redirects.invalidate(initial_url)
                            current_url = initial_url
                            used_cached_redirect = False
                            restart_from_initial = True
                            break
                        raise

                if not restart_from_initial:
                    raise SSRFViolationError(f"Exceeded maximum redirects ({max_redirects}) fetching public URL")

    async def close_all(self) -> None:
        """Gracefully closes all open sessions and underlying pooled connectors."""
        logger.debug("[HttpClientFactory] Closing all shared HTTP connection pools...")
        await self._close_pool_pair("_session", "_connector")
        await self._close_pool_pair("_public_session", "_public_connector")
        await self._close_pool_pair("_local_session", "_local_connector")
        self._public_resolver = None
        self._loop = None


def fetch_public_url_sync(
    url: str,
    *,
    headers: Optional[dict[str, str]] = None,
    max_bytes: int = _DEFAULT_MAX_PUBLIC_BYTES,
    max_redirects: int = 5,
    timeout_seconds: float = 15.0,
    allowed_ports: set[int] | None = None,
) -> tuple[int, str, bytes]:
    """Run an SSRF-safe public GET synchronously using an isolated local HttpClientFactory."""

    async def _run() -> tuple[int, str, bytes]:
        local_factory = HttpClientFactory()
        try:
            return await local_factory.fetch_public_url(
                url,
                headers=headers,
                max_bytes=max_bytes,
                max_redirects=max_redirects,
                timeout_seconds=timeout_seconds,
                allowed_ports=allowed_ports,
            )
        finally:
            await local_factory.close_all()

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_run())

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _run()).result()


__all__ = [
    "HttpClientFactory",
    "assert_loopback_url",
    "fetch_public_url_sync",
]
