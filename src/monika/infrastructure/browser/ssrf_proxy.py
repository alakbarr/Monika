"""
Localhost SSRF-Enforcing HTTP/CONNECT Proxy for Playwright Browser Isolation.

Resolves target hostnames asynchronously via `ssrf_guard`, validates every resolved IP via
`ssrf_guard.is_ip_private_or_reserved`, and connects directly to the validated IP
so Playwright Chromium cannot be tricked by DNS rebinding, request smuggling, or WebRTC leaks.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import logging
import secrets
from typing import Iterable, Optional, Set, Tuple
from urllib.parse import urlsplit

from monika.core.security.ssrf_guard import (
    SSRFPinningResolver,
    SSRFViolationError,
    async_resolve_and_validate_ips,
    canonicalize_ip_or_host,
)
from monika.infrastructure.browser._browser_telemetry import (
    is_scoped_loopback_allowed,
    validate_scoped_dev_port,
)

logger = logging.getLogger("TradingAgent.Infrastructure.Browser.SSRFProxy")

_ALLOWED_PROXY_PORTS: Set[int] = {80, 443}
_MAX_HEAD_BYTES = 64 * 1024
_MAX_BODY_BYTES = 2 * 1024 * 1024
_MAX_CONCURRENT_CONNECTIONS = 64
_IDLE_TUNNEL_TIMEOUT_SECONDS = 60.0


async def resolve_and_validate_host(
    host: str,
    port: int,
    allowed_ports: Optional[Set[int]] = None,
    *,
    resolver: Optional[SSRFPinningResolver] = None,
    allowed_loopback_ports: Optional[Iterable[int]] = None,
) -> Tuple[str, int]:
    """Resolve `host` asynchronously and return the first safe non-private IP (or scoped dev loopback)."""
    clean_host = host.strip().strip("[]").rstrip(".").lower()
    if clean_host and is_scoped_loopback_allowed(clean_host, port, allowed_loopback_ports):
        canon_loop = canonicalize_ip_or_host(clean_host)
        return ("::1" if canon_loop == "::1" else "127.0.0.1"), port

    ports = allowed_ports if allowed_ports is not None else _ALLOWED_PROXY_PORTS
    if port not in ports:
        raise PermissionError(f"SSRF Proxy blocked disallowed port {port} (allowed: {sorted(ports)})")

    if not clean_host or clean_host in ("localhost", "localhost.localdomain") or clean_host.endswith(".localhost"):
        raise PermissionError(f"SSRF Proxy blocked loopback hostname '{clean_host}'")

    canon_host = canonicalize_ip_or_host(clean_host)
    try:
        if resolver is not None:
            results = await resolver.resolve(canon_host, port=port)
        else:
            results = await async_resolve_and_validate_ips(canon_host, port=port)
    except SSRFViolationError as exc:
        raise PermissionError(f"SSRF Proxy blocked private/reserved host '{clean_host}': {exc}") from exc

    if not results:
        raise ConnectionError(f"No valid IP addresses resolved for '{clean_host}'")
    return str(results[0]["host"]), port


class SSRFEnforcingProxy:
    """Loopback HTTP/CONNECT proxy enforcing `ssrf_guard` IP pinning and strict HTTP framing."""

    def __init__(
        self,
        require_auth: bool = True,
        allowed_ports: Optional[Set[int]] = None,
        allowed_loopback_ports: Optional[Iterable[int]] = None,
    ) -> None:
        self.username: str = "monika"
        self.password: str = secrets.token_hex(16)
        self.require_auth: bool = require_auth
        self.allowed_ports: Set[int] = set(allowed_ports) if allowed_ports is not None else set(_ALLOWED_PROXY_PORTS)
        self.allowed_loopback_ports: Set[int] = {validate_scoped_dev_port(p) for p in (allowed_loopback_ports or ())}
        self._server: Optional[asyncio.AbstractServer] = None
        self.port: int = 0
        from monika.core.primitives.async_locks import LoopBoundAsyncLock

        self._lifecycle_lock = LoopBoundAsyncLock()
        self._conn_semaphore: asyncio.Semaphore = asyncio.Semaphore(_MAX_CONCURRENT_CONNECTIONS)
        self._dns_resolver: SSRFPinningResolver = SSRFPinningResolver(cache_ttl_seconds=60.0)

    def allow_loopback_port(self, port: int) -> int:
        """Register a validated ephemeral dev-server loopback port on this proxy."""
        validated = validate_scoped_dev_port(port)
        self.allowed_loopback_ports.add(validated)
        return validated

    def revoke_loopback_port(self, port: int) -> None:
        """Remove a previously allowed dev-server loopback port from this proxy."""
        self.allowed_loopback_ports.discard(port)

    @property
    def proxy_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> int:
        async with self._lifecycle_lock:
            if self._server is not None:
                return self.port
            self._conn_semaphore = asyncio.Semaphore(_MAX_CONCURRENT_CONNECTIONS)
            self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
            sock = self._server.sockets[0]
            self.port = int(sock.getsockname()[1])
            return self.port

    async def stop(self) -> None:
        async with self._lifecycle_lock:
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

    async def _send_status(self, writer: asyncio.StreamWriter, status_line: str, extra_headers: str = "") -> None:
        payload = f"HTTP/1.1 {status_line}\r\n{extra_headers}\r\n".encode("latin1")
        writer.write(payload)
        await writer.drain()

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await asyncio.wait_for(reader.read(65536), timeout=_IDLE_TUNNEL_TIMEOUT_SECONDS)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        except Exception as exc:
            logger.debug("[SSRFProxy] Pipe loop ended: %s", exc)
        finally:
            try:
                writer.close()
            except Exception as exc:
                logger.debug("[SSRFProxy] Failed closing pipe writer: %s", exc)

    async def _read_bounded_chunked_body(self, client_reader: asyncio.StreamReader) -> bytes:
        buf = bytearray()
        while True:
            size_line = await asyncio.wait_for(client_reader.readline(), timeout=10.0)
            if not size_line:
                raise ValueError("Truncated chunked request body")
            chunk_hex = size_line.split(b";", 1)[0].strip()
            chunk_size = int(chunk_hex, 16)
            if chunk_size < 0:
                raise ValueError("Negative chunk size")
            if chunk_size == 0:
                while True:
                    trailer = await asyncio.wait_for(client_reader.readline(), timeout=10.0)
                    if trailer in (b"\r\n", b"\n", b""):
                        break
                break
            if len(buf) + chunk_size > _MAX_BODY_BYTES:
                raise OverflowError("Chunked request body exceeds limit")
            data = await asyncio.wait_for(client_reader.readexactly(chunk_size), timeout=10.0)
            buf.extend(data)
            crlf = await asyncio.wait_for(client_reader.readexactly(2), timeout=10.0)
            if crlf != b"\r\n":
                raise ValueError("Malformed chunk delimiter")
        return bytes(buf)

    async def _read_bounded_fixed_body(self, client_reader: asyncio.StreamReader, content_length: int) -> bytes:
        if content_length > _MAX_BODY_BYTES:
            raise OverflowError("Content-Length exceeds limit")
        if content_length == 0:
            return b""
        buf = bytearray()
        remaining = content_length
        while remaining > 0:
            chunk = await asyncio.wait_for(
                client_reader.read(min(remaining, 16384)),
                timeout=10.0,
            )
            if not chunk:
                raise ValueError("Truncated HTTP body")
            buf.extend(chunk)
            remaining -= len(chunk)
        return bytes(buf)

    async def _handle_client(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        if self._conn_semaphore.locked():
            try:
                await self._send_status(client_writer, "503 Service Unavailable", "Connection: close\r\n")
            except Exception as exc:
                logger.debug("[SSRFProxy] Failed sending 503 status: %s", exc)
            finally:
                try:
                    client_writer.close()
                except Exception as exc:
                    logger.debug("[SSRFProxy] Failed closing rejected client writer: %s", exc)
            return

        async with self._conn_semaphore:
            await self._handle_client_inner(client_reader, client_writer)

    async def _handle_client_inner(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        remote_writer: Optional[asyncio.StreamWriter] = None
        try:
            head_bytes = await asyncio.wait_for(
                client_reader.readuntil(b"\r\n\r\n"),
                timeout=10.0,
            )
            if len(head_bytes) > _MAX_HEAD_BYTES:
                await self._send_status(client_writer, "431 Request Header Fields Too Large")
                return

            lines = head_bytes.decode("latin1").split("\r\n")
            if not lines or not lines[0]:
                return
            parts = lines[0].split(" ", 2)
            if len(parts) < 2:
                await self._send_status(client_writer, "400 Bad Request")
                return
            method, target = parts[0].upper(), parts[1]
            http_version = parts[2] if len(parts) > 2 and parts[2].startswith("HTTP/1.") else "HTTP/1.1"

            headers: dict[str, str] = {}
            header_pairs: list[tuple[str, str]] = []
            content_length_values: list[str] = []
            for raw_h in lines[1:]:
                if not raw_h:
                    continue
                if ":" not in raw_h:
                    await self._send_status(client_writer, "400 Bad Request")
                    return
                k, v = raw_h.split(":", 1)
                k_clean = k.strip()
                v_clean = v.strip()
                k_lower = k_clean.lower()
                if k_lower == "content-length":
                    content_length_values.append(v_clean)
                headers[k_lower] = v_clean
                header_pairs.append((k_clean, v_clean))

            # Reject CL.CL and TE.CL request smuggling
            if len(content_length_values) > 1:
                await self._send_status(client_writer, "400 Bad Request")
                return
            has_te = "transfer-encoding" in headers
            if has_te and content_length_values:
                await self._send_status(client_writer, "400 Bad Request")
                return

            if not self._check_proxy_auth(headers):
                await self._send_status(
                    client_writer,
                    "407 Proxy Authentication Required",
                    'Proxy-Authenticate: Basic realm="monika"\r\n',
                )
                return

            if method == "CONNECT":
                if "@" in target or "/" in target or "?" in target or "#" in target:
                    await self._send_status(client_writer, "400 Bad Request")
                    return
                parsed_connect = urlsplit(f"//{target}")
                host = (parsed_connect.hostname or "").strip().rstrip(".")
                try:
                    port = parsed_connect.port if parsed_connect.port is not None else 443
                except ValueError:
                    await self._send_status(client_writer, "400 Bad Request")
                    return
                if not host or port <= 0 or port > 65535:
                    await self._send_status(client_writer, "400 Bad Request")
                    return

                pinned_ip, pinned_port = await resolve_and_validate_host(
                    host,
                    port,
                    self.allowed_ports,
                    resolver=self._dns_resolver,
                    allowed_loopback_ports=self.allowed_loopback_ports,
                )
                remote_reader, remote_writer = await asyncio.wait_for(
                    asyncio.open_connection(pinned_ip, pinned_port),
                    timeout=10.0,
                )
                await self._send_status(client_writer, "200 Connection Established")
                await asyncio.gather(
                    self._pipe(client_reader, remote_writer),
                    self._pipe(remote_reader, client_writer),
                )
                return

            # Plain HTTP forwarding only (non-CONNECT https:// targets rejected to prevent plaintext downgrade)
            parsed = urlsplit(target)
            scheme = parsed.scheme.lower()
            if scheme != "http" or not parsed.hostname:
                await self._send_status(client_writer, "403 Forbidden")
                return
            if parsed.username or parsed.password:
                await self._send_status(client_writer, "400 Bad Request")
                return
            try:
                port = parsed.port if parsed.port is not None else 80
            except ValueError:
                await self._send_status(client_writer, "400 Bad Request")
                return
            if port <= 0 or port > 65535:
                await self._send_status(client_writer, "400 Bad Request")
                return

            pinned_ip, pinned_port = await resolve_and_validate_host(
                parsed.hostname,
                port,
                self.allowed_ports,
                resolver=self._dns_resolver,
                allowed_loopback_ports=self.allowed_loopback_ports,
            )

            content_length = 0
            if content_length_values:
                try:
                    content_length = int(content_length_values[0])
                    if content_length < 0:
                        raise ValueError("negative content-length")
                except ValueError:
                    await self._send_status(client_writer, "400 Bad Request")
                    return

            try:
                if has_te:
                    if "chunked" not in headers.get("transfer-encoding", "").lower():
                        await self._send_status(client_writer, "501 Not Implemented")
                        return
                    body_bytes = await self._read_bounded_chunked_body(client_reader)
                elif content_length > 0:
                    body_bytes = await self._read_bounded_fixed_body(client_reader, content_length)
                else:
                    body_bytes = b""
            except OverflowError:
                await self._send_status(client_writer, "413 Payload Too Large")
                return
            except ValueError:
                await self._send_status(client_writer, "400 Bad Request")
                return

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
                "host",
                "content-length",
            }
            conn_tokens = {tok.strip().lower() for tok in headers.get("connection", "").split(",") if tok.strip()}
            strip_headers = hop_by_hop | conn_tokens

            canonical_host = parsed.hostname
            if ":" in canonical_host and not canonical_host.startswith("["):
                canonical_host = f"[{canonical_host}]"
            host_header = f"{canonical_host}:{port}" if parsed.port is not None else canonical_host

            fwd_lines = [f"{method} {path} {http_version}", f"Host: {host_header}"]
            for h_name, h_val in header_pairs:
                if h_name.lower() in strip_headers:
                    continue
                fwd_lines.append(f"{h_name}: {h_val}")
            if body_bytes or content_length_values:
                fwd_lines.append(f"Content-Length: {len(body_bytes)}")
            fwd_lines.append("Connection: close")
            fwd_head = "\r\n".join(fwd_lines) + "\r\n\r\n"

            remote_writer.write(fwd_head.encode("latin1"))
            if body_bytes:
                remote_writer.write(body_bytes)
            await remote_writer.drain()

            try:
                await self._pipe(remote_reader, client_writer)
            finally:
                remote_writer.close()
        except PermissionError as sec_err:
            logger.warning(f"[SSRFProxy] {sec_err}")
            try:
                await self._send_status(client_writer, "403 Forbidden")
            except Exception as exc:
                logger.debug("[SSRFProxy] Failed sending 403 status: %s", exc)
        except asyncio.LimitOverrunError:
            try:
                await self._send_status(client_writer, "431 Request Header Fields Too Large")
            except Exception as exc:
                logger.debug("[SSRFProxy] Failed sending 431 status: %s", exc)
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError, ConnectionAbortedError) as exc:
            logger.debug(f"[SSRFProxy] Peer closed connection before request completed: {exc}")
        except Exception as exc:
            logger.warning(f"[SSRFProxy] Upstream proxy error: {exc}")
            try:
                await self._send_status(client_writer, "502 Bad Gateway")
            except Exception as send_exc:
                logger.debug("[SSRFProxy] Failed sending 502 status: %s", send_exc)
        finally:
            if remote_writer is not None:
                try:
                    remote_writer.close()
                except Exception as exc:
                    logger.debug("[SSRFProxy] Failed closing remote writer: %s", exc)
            try:
                client_writer.close()
            except Exception as exc:
                logger.debug("[SSRFProxy] Failed closing client writer: %s", exc)
