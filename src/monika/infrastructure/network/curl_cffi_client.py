"""SSRF-enforcing async curl_cffi client routed strictly through SSRFEnforcingProxy."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional
import urllib.parse

from curl_cffi.requests import Session as CurlSession

from monika.core.security.ssrf_guard import SSRFViolationError, async_validate_request_url
from monika.infrastructure.browser.ssrf_proxy import SSRFEnforcingProxy

logger = logging.getLogger("TradingAgent.Infrastructure.Network.CurlCffi")

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_DEFAULT_MAX_PUBLIC_BYTES = 2 * 1024 * 1024


class CurlCffiClient:
    """Async curl_cffi TLS-impersonating client pinned strictly to SSRFEnforcingProxy."""

    def __init__(
        self,
        *,
        allowed_ports: Optional[set[int]] = None,
        impersonate: str = "chrome",
    ) -> None:
        self._allowed_ports = set(allowed_ports) if allowed_ports is not None else None
        self._impersonate = impersonate
        self._proxy: Optional[SSRFEnforcingProxy] = None
        self._proxy_loop: Optional[asyncio.AbstractEventLoop] = None
        self._proxy_lock: Optional[asyncio.Lock] = None

    def _get_lock(self, loop: asyncio.AbstractEventLoop) -> asyncio.Lock:
        if self._proxy_lock is None or self._proxy_loop != loop:
            self._proxy_lock = asyncio.Lock()
            self._proxy_loop = loop
        return self._proxy_lock

    async def _ensure_proxy(self) -> SSRFEnforcingProxy:
        loop = asyncio.get_running_loop()
        async with self._get_lock(loop):
            if self._proxy is not None and self._proxy.port > 0:
                return self._proxy
            if self._proxy is not None:
                await self._proxy.stop()
            proxy = SSRFEnforcingProxy(require_auth=True, allowed_ports=self._allowed_ports)
            await proxy.start()
            self._proxy = proxy
            self._proxy_loop = loop
            return proxy

    async def __aenter__(self) -> CurlCffiClient:
        await self._ensure_proxy()
        return self

    async def __aexit__(self, *_args: object) -> None:
        await self.close()

    async def close(self) -> None:
        """Stop the dedicated SSRFEnforcingProxy and release loopback sockets cleanly."""
        if self._proxy is not None:
            try:
                await self._proxy.stop()
            finally:
                self._proxy = None
                self._proxy_loop = None

    @staticmethod
    def _sync_hop(
        target_url: str,
        *,
        headers: dict[str, str],
        proxy_url: str,
        proxy_auth: tuple[str, str],
        impersonate: str,
        max_bytes: int,
        timeout_seconds: float,
    ) -> tuple[int, str, bytes, str]:
        with CurlSession(
            proxy=proxy_url,
            proxy_auth=proxy_auth,
            trust_env=False,
            allow_redirects=False,
            impersonate=impersonate,
            discard_cookies=True,
        ) as session:
            resp = session.get(
                target_url,
                headers=headers,
                timeout=timeout_seconds,
                stream=True,
            )
            try:
                status = int(resp.status_code)
                content_type = str(resp.headers.get("Content-Type") or resp.headers.get("content-type") or "")
                if status in _REDIRECT_STATUSES:
                    location = str(resp.headers.get("Location") or resp.headers.get("location") or "")
                    return status, content_type, b"", location

                content_len_hdr = resp.headers.get("Content-Length") or resp.headers.get("content-length")
                if content_len_hdr is not None:
                    try:
                        if int(content_len_hdr) > max_bytes:
                            raise ValueError(f"Response Content-Length {content_len_hdr} exceeds cap {max_bytes} bytes")
                    except ValueError as exc:
                        if "exceeds cap" in str(exc):
                            raise

                buf = bytearray()
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise ValueError(f"Response body exceeded maximum allowed cap of {max_bytes} bytes")
                return status, content_type, bytes(buf), ""
            finally:
                resp.close()

    async def fetch_public_url(
        self,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        impersonate: Optional[str] = None,
        max_bytes: int = _DEFAULT_MAX_PUBLIC_BYTES,
        max_redirects: int = 5,
        timeout_seconds: float = 15.0,
        allowed_ports: set[int] | None = None,
    ) -> tuple[int, str, bytes]:
        """Fetch public URL with TLS impersonation routed strictly through SSRFEnforcingProxy."""
        eff_ports = allowed_ports if allowed_ports is not None else self._allowed_ports
        current_url = await async_validate_request_url(url, allowed_ports=eff_ports)
        proxy = await self._ensure_proxy()
        proxy_url = proxy.proxy_url
        proxy_auth = (proxy.username, proxy.password)
        req_headers = dict(headers or {})
        eff_impersonate = impersonate or self._impersonate
        effective_cap = max(1, int(max_bytes))

        async with asyncio.timeout(timeout_seconds):
            for _hop in range(max_redirects + 1):
                status, content_type, body, location = await asyncio.to_thread(
                    self._sync_hop,
                    current_url,
                    headers=req_headers,
                    proxy_url=proxy_url,
                    proxy_auth=proxy_auth,
                    impersonate=eff_impersonate,
                    max_bytes=effective_cap,
                    timeout_seconds=timeout_seconds,
                )
                if status in _REDIRECT_STATUSES:
                    if not location.strip():
                        return status, content_type, b""
                    next_url = urllib.parse.urljoin(current_url, location.strip())
                    current_url = await async_validate_request_url(next_url, allowed_ports=eff_ports)
                    continue
                return status, content_type, body

        raise SSRFViolationError(f"Exceeded maximum redirects ({max_redirects}) fetching public URL")


__all__ = ["CurlCffiClient"]
