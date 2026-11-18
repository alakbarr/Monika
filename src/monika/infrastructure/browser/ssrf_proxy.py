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

    clean_host = host.strip().strip("[]").rstrip(".").lower()
    if not clean_host or clean_host in ("localhost", "localhost.localdomain") or clean_host.endswith(".localhost"):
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
            http_version = parts[2] if len(parts) > 2 and parts[2].startswith("HTTP/1.") else "HTTP/1.1"
            headers: dict[str, str] = {}
            header_pairs: list[tuple[str, str]] = []
            for raw_h in lines[1:]:
                if ":" in raw_h:
                    k, v = raw_h.split(":", 1)
                    k_clean = k.strip()
                    v_clean = v.strip()
                    headers[k_clean.lower()] = v_clean
                    header_pairs.append((k_clean, v_clean))

            if not self._check_proxy_auth(headers):
                client_writer.write(
                    b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="monika"\r\n\r\n'
                )
                await client_writer.drain()
                return

            if method == "CONNECT":
                from urllib.parse import urlsplit

                parsed_connect = urlsplit(f"//{target}")
                host = (parsed_connect.hostname or "").strip().rstrip(".")
                try:
                    port = parsed_connect.port if parsed_connect.port is not None else 443
                except ValueError:
                    client_writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                    await client_writer.drain()
                    return
                if not host:
                    client_writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                    await client_writer.drain()
                    return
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

                hop_by_hop = {
                    "connection",
                    "keep-alive",
                    "proxy-authenticate",
                    "proxy-authorization",
                    "proxy-connection",
                    "te",
                    "trailers",
                    "transfer-encoding",
                    "upgrade",
                }
                conn_tokens = {tok.strip().lower() for tok in headers.get("connection", "").split(",") if tok.strip()}
                strip_headers = hop_by_hop | conn_tokens

                raw_cl = headers.get("content-length")
                content_length = 0
                if raw_cl is not None:
                    try:
                        content_length = int(raw_cl)
                        if content_length < 0:
                            raise ValueError("negative content-length")
                    except ValueError:
                        client_writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                        await client_writer.drain()
                        remote_writer.close()
                        return

                fwd_lines = [f"{method} {path} {http_version}"]
                has_host = False
                for h_name, h_val in header_pairs:
                    h_lower = h_name.lower()
                    if h_lower in strip_headers:
                        continue
                    if h_lower == "host":
                        has_host = True
                    fwd_lines.append(f"{h_name}: {h_val}")
                if not has_host:
                    fwd_lines.append(f"Host: {parsed.netloc}")
                fwd_lines.append("Connection: close")
                fwd_head = "\r\n".join(fwd_lines) + "\r\n\r\n"

                remote_writer.write(fwd_head.encode("latin1"))
                if content_length > 0:
                    remaining = content_length
                    while remaining > 0:
                        chunk = await asyncio.wait_for(
                            client_reader.read(min(remaining, 16384)),
                            timeout=10.0,
                        )
                        if not chunk:
                            break
                        remote_writer.write(chunk)
                        remaining -= len(chunk)
                elif "chunked" in headers.get("transfer-encoding", "").lower():
                    while True:
                        line = await asyncio.wait_for(client_reader.readline(), timeout=10.0)
                        if not line:
                            break
                        remote_writer.write(line)
                        chunk_size = int(line.split(b";", 1)[0].strip(), 16)
                        if chunk_size == 0:
                            while True:
                                trailer = await asyncio.wait_for(client_reader.readline(), timeout=10.0)
                                remote_writer.write(trailer)
                                if trailer in (b"\r\n", b"\n", b""):
                                    break
                            break
                        rem_chunk = chunk_size + 2
                        while rem_chunk > 0:
                            data_bytes = await asyncio.wait_for(client_reader.read(rem_chunk), timeout=10.0)
                            if not data_bytes:
                                break
                            remote_writer.write(data_bytes)
                            rem_chunk -= len(data_bytes)

                await remote_writer.drain()
                try:
                    await self._pipe(remote_reader, client_writer)
                finally:
                    remote_writer.close()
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
