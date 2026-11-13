"""
Localhost SSRF-Enforcing HTTP/CONNECT Proxy for Playwright Browser Isolation.

Resolves target hostnames asynchronously, validates every resolved IP via
`ssrf_guard.is_ip_private_or_reserved`, and connects directly to the validated IP
so Playwright Chromium cannot be tricked by DNS rebinding or WebRTC leaks.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import logging
import secrets
import socket
from typing import Optional, Set, Tuple

from monika.core.security.ssrf_guard import is_ip_private_or_reserved

logger = logging.getLogger("TradingAgent.Infrastructure.Browser.SSRFProxy")

_ALLOWED_PROXY_PORTS: Set[int] = {80, 443}


async def resolve_and_validate_host(
    host: str,
    port: int,
    allowed_ports: Optional[Set[int]] = None,
) -> Tuple[str, int]:
    """Resolve `host` asynchronously and return the first safe non-private IP address."""
    ports = allowed_ports if allowed_ports is not None else _ALLOWED_PROXY_PORTS
    if port not in ports:
        raise PermissionError(f"SSRF Proxy blocked disallowed port {port} (allowed: {sorted(ports)})")

    clean_host = host.strip().strip("[]").lower()
    if not clean_host or clean_host in ("localhost", "localhost.localdomain"):
        raise PermissionError(f"SSRF Proxy blocked loopback hostname '{clean_host}'")

    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(clean_host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise ConnectionError(f"DNS resolution failed for host '{clean_host}'")

    chosen_ip: Optional[str] = None
    for family, _type, _proto, _canon, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if is_ip_private_or_reserved(ip_str):
            raise PermissionError(f"SSRF Proxy blocked private/reserved IP '{ip_str}' for '{clean_host}'")
        if chosen_ip is None:
            chosen_ip = ip_str

    if not chosen_ip:
        raise ConnectionError(f"No valid IP addresses resolved for '{clean_host}'")
    return chosen_ip, port


class SSRFEnforcingProxy:
    """Loopback HTTP/CONNECT proxy enforcing `ssrf_guard` IP pinning."""

    def __init__(self, require_auth: bool = True, allowed_ports: Optional[Set[int]] = None) -> None:
        self.username: str = "monika"
        self.password: str = secrets.token_hex(16)
        self.require_auth: bool = require_auth
        self.allowed_ports: Set[int] = set(allowed_ports) if allowed_ports is not None else set(_ALLOWED_PROXY_PORTS)
        self._server: Optional[asyncio.AbstractServer] = None
        self.port: int = 0

    @property
    def proxy_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> int:
        if self._server is not None:
            return self.port
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
            self.port = 0

    def _check_proxy_auth(self, headers: dict[str, str]) -> bool:
        if not self.require_auth:
            return True
        auth_val = headers.get("proxy-authorization", "")
        if not auth_val.lower().startswith("basic "):
            return False
        try:
            decoded = base64.b64decode(auth_val[6:].strip()).decode("utf-8")
            expected = f"{self.username}:{self.password}"
            return hmac.compare_digest(decoded, expected)
        except Exception:
            return False

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _handle_client(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        remote_writer: Optional[asyncio.StreamWriter] = None
        try:
            head_bytes = await asyncio.wait_for(client_reader.readuntil(b"\r\n\r\n"), timeout=10.0)
            lines = head_bytes.decode("latin1").split("\r\n")
            if not lines or not lines[0]:
                return
            parts = lines[0].split(" ", 2)
            if len(parts) < 2:
                return
            method, target = parts[0].upper(), parts[1]
            headers: dict[str, str] = {}
            for raw_h in lines[1:]:
                if ":" in raw_h:
                    k, v = raw_h.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if not self._check_proxy_auth(headers):
                client_writer.write(
                    b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="monika"\r\n\r\n'
                )
                await client_writer.drain()
                return

            if method == "CONNECT":
                host_port = target.rsplit(":", 1)
                host = host_port[0]
                port = int(host_port[1]) if len(host_port) == 2 else 443
                pinned_ip, pinned_port = await resolve_and_validate_host(host, port, self.allowed_ports)
                remote_reader, remote_writer = await asyncio.wait_for(
                    asyncio.open_connection(pinned_ip, pinned_port),
                    timeout=10.0,
                )
                client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await client_writer.drain()
                await asyncio.gather(
                    self._pipe(client_reader, remote_writer),
                    self._pipe(remote_reader, client_writer),
                )
            else:
                from urllib.parse import urlsplit

                parsed = urlsplit(target)
                if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
                    client_writer.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                    await client_writer.drain()
                    return
                port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
                pinned_ip, pinned_port = await resolve_and_validate_host(parsed.hostname, port, self.allowed_ports)
                remote_reader, remote_writer = await asyncio.wait_for(
                    asyncio.open_connection(pinned_ip, pinned_port),
                    timeout=10.0,
                )
                path = parsed.path or "/"
                if parsed.query:
                    path = f"{path}?{parsed.query}"
                fwd_head = f"{method} {path} HTTP/1.1\r\nHost: {parsed.netloc}\r\nConnection: close\r\n\r\n"
                remote_writer.write(fwd_head.encode("latin1"))
                await remote_writer.drain()
                await self._pipe(remote_reader, client_writer)
        except PermissionError as sec_err:
            logger.warning(f"[SSRFProxy] {sec_err}")
            try:
                client_writer.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                await client_writer.drain()
            except Exception:
                pass
        except Exception:
            pass
        finally:
            if remote_writer is not None:
                try:
                    remote_writer.close()
                except Exception:
                    pass
            try:
                client_writer.close()
            except Exception:
                pass
