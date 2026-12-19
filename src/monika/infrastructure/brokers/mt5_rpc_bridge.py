# ==============================================================================
# Package: monika.infrastructure.brokers
# File: mt5_rpc_bridge.py
# Description: Hardened Authenticated & Whitelisted MT5 RPC Server/Client
# ==============================================================================

"""
Dedicated authenticated MT5 RPC bridge replacing unauthenticated ``rpyc_classic``.

Design invariants (F10-CRIT-02 / F4-HIGH-11):
- Strict allowlist of MT5 API method names (no arbitrary ``getattr``/``eval``/``modules``).
- Fail-closed authentication: requires ``MT5_RPC_SECRET`` (HMAC-SHA256 challenge-response)
  and/or mutual TLS (``MT5_RPC_TLS_CA`` + cert/key). Refuses unauthenticated connections.
- Explicit socket connect and I/O timeouts on both server and client.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import hashlib
import hmac
import importlib
import json
import logging
import os
import secrets
import socket
import socketserver
import ssl
import struct
import threading
from types import SimpleNamespace
from typing import Any, Optional

logger = logging.getLogger(__name__)

_MAX_FRAME_BYTES = 16 * 1024 * 1024  # 16 MiB safety cap
_DEFAULT_RPC_TIMEOUT = 10.0

ALLOWED_MT5_METHODS: frozenset[str] = frozenset(
    {
        "initialize",
        "login",
        "shutdown",
        "last_error",
        "version",
        "terminal_info",
        "account_info",
        "symbol_info",
        "symbol_info_tick",
        "symbols_total",
        "symbols_get",
        "positions_total",
        "positions_get",
        "orders_total",
        "orders_get",
        "history_orders_total",
        "history_orders_get",
        "history_deals_total",
        "history_deals_get",
        "copy_rates_from",
        "copy_rates_from_pos",
        "copy_rates_range",
        "copy_ticks_from",
        "copy_ticks_range",
        "order_check",
        "order_calc_margin",
        "order_calc_profit",
        "order_send",
        "market_book_add",
        "market_book_get",
        "market_book_release",
    }
)


class MT5RpcAuthError(ConnectionError):
    """Raised when MT5 RPC authentication/TLS configuration or verification fails."""


def _resolve_auth_config(
    secret: Optional[str] = None,
    tls_ca: Optional[str] = None,
    tls_cert: Optional[str] = None,
    tls_key: Optional[str] = None,
) -> tuple[str, Optional[str], Optional[str], Optional[str]]:
    eff_secret = (secret if secret is not None else os.getenv("MT5_RPC_SECRET", "")).strip()
    eff_ca = (tls_ca if tls_ca is not None else os.getenv("MT5_RPC_TLS_CA", "")).strip() or None
    eff_cert = (tls_cert if tls_cert is not None else os.getenv("MT5_RPC_TLS_CERT", "")).strip() or None
    eff_key = (tls_key if tls_key is not None else os.getenv("MT5_RPC_TLS_KEY", "")).strip() or None
    mtls_ready = bool(eff_ca and eff_cert and eff_key)
    if not eff_secret and not mtls_ready:
        raise MT5RpcAuthError(
            "MT5 RPC bridge requires MT5_RPC_SECRET (min 16 chars recommended) or mutual TLS "
            "(MT5_RPC_TLS_CA, MT5_RPC_TLS_CERT, MT5_RPC_TLS_KEY)."
        )
    if eff_secret and len(eff_secret) < 16:
        raise MT5RpcAuthError("MT5_RPC_SECRET must be at least 16 characters.")
    return eff_secret, eff_ca, eff_cert, eff_key


def _send_frame(sock: socket.socket, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > _MAX_FRAME_BYTES:
        raise ValueError(f"MT5 RPC frame size {len(raw)} exceeds limit {_MAX_FRAME_BYTES}")
    header = struct.pack(">I", len(raw))
    sock.sendall(header + raw)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("MT5 RPC socket closed unexpectedly.")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _recv_frame(sock: socket.socket) -> dict[str, Any]:
    header = _recv_exact(sock, 4)
    (length,) = struct.unpack(">I", header)
    if length <= 0 or length > _MAX_FRAME_BYTES:
        raise ValueError(f"Invalid MT5 RPC frame length: {length}")
    raw = _recv_exact(sock, length)
    parsed = json.loads(raw.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("Invalid MT5 RPC frame payload type.")
    return parsed


def _serialize_value(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, datetime):
        dt = obj.astimezone(UTC) if obj.tzinfo else obj.replace(tzinfo=UTC)
        return {"__mt5_dt__": dt.timestamp()}
    asdict_fn = getattr(obj, "_asdict", None)
    if callable(asdict_fn):
        asdict_res = asdict_fn()
        if isinstance(asdict_res, dict):
            return {"__mt5_ns__": {str(k): _serialize_value(v) for k, v in asdict_res.items()}}
    if isinstance(obj, SimpleNamespace):
        return {"__mt5_ns__": {k: _serialize_value(v) for k, v in vars(obj).items()}}
    if isinstance(obj, tuple):
        return {"__mt5_tuple__": [_serialize_value(v) for v in obj]}
    if isinstance(obj, list):
        return [_serialize_value(v) for v in obj]
    if isinstance(obj, dict):
        return {str(k): _serialize_value(v) for k, v in obj.items()}
    # Handle numpy ndarray / structured records (copy_rates_*, copy_ticks_*)
    if hasattr(obj, "dtype") and hasattr(obj, "tolist"):
        dtype = obj.dtype
        names = getattr(dtype, "names", None)
        if names:
            records = []
            for row in obj:
                records.append(
                    {
                        name: _serialize_value(row[name].item() if hasattr(row[name], "item") else row[name])
                        for name in names
                    }
                )
            return {"__mt5_records__": records, "dtype": [(name, str(dtype.fields[name][0])) for name in names]}
        return _serialize_value(obj.tolist())
    if hasattr(obj, "item") and callable(obj.item):
        return _serialize_value(obj.item())
    return str(obj)


def _deserialize_value(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, list):
        return [_deserialize_value(v) for v in obj]
    if isinstance(obj, dict):
        if "__mt5_dt__" in obj:
            return datetime.fromtimestamp(float(obj["__mt5_dt__"]), tz=UTC)
        if "__mt5_ns__" in obj:
            fields = obj["__mt5_ns__"]
            return SimpleNamespace(**{k: _deserialize_value(v) for k, v in fields.items()})
        if "__mt5_tuple__" in obj:
            return tuple(_deserialize_value(v) for v in obj["__mt5_tuple__"])
        if "__mt5_records__" in obj:
            records = obj["__mt5_records__"]
            dtype_spec = obj.get("dtype") or []
            try:
                import numpy as np

                if dtype_spec and records:
                    np_dtype = [(str(name), str(fmt)) for name, fmt in dtype_spec]
                    tuples = [tuple(rec[name] for name, _ in np_dtype) for rec in records]
                    return np.array(tuples, dtype=np_dtype)
                if dtype_spec and not records:
                    np_dtype = [(str(name), str(fmt)) for name, fmt in dtype_spec]
                    return np.empty(0, dtype=np_dtype)
            except ImportError as exc:
                logger.debug("NumPy unavailable in MT5 RPC bridge, returning SimpleNamespace list: %s", exc)
            return [SimpleNamespace(**rec) for rec in records]
        return {k: _deserialize_value(v) for k, v in obj.items()}
    return obj


class _MT5RpcHandler(socketserver.BaseRequestHandler):
    """Per-connection authenticated handler serving only ALLOWED_MT5_METHODS."""

    def handle(self) -> None:
        srv = self.server
        if not isinstance(srv, MT5AuthenticatedRpcServer):
            return
        sock: socket.socket = self.request
        sock.settimeout(srv.timeout)
        nonce = secrets.token_hex(32)
        try:
            _send_frame(sock, {"nonce": nonce, "auth_required": True})
            auth_msg = _recv_frame(sock)
            if srv.secret:
                supplied = str(auth_msg.get("hmac") or "")
                expected = hmac.new(srv.secret.encode("utf-8"), nonce.encode("utf-8"), hashlib.sha256).hexdigest()
                if not supplied or not hmac.compare_digest(supplied, expected):
                    _send_frame(sock, {"ok": False, "error": "Unauthorized MT5 RPC credentials"})
                    return
            elif srv.require_client_cert:
                if not isinstance(sock, ssl.SSLSocket) or not sock.getpeercert():
                    _send_frame(sock, {"ok": False, "error": "Client TLS certificate required"})
                    return
            else:
                _send_frame(sock, {"ok": False, "error": "No authentication mechanism active"})
                return

            _send_frame(sock, {"ok": True, "auth": "verified"})

            while not srv.stop_requested:
                try:
                    req = _recv_frame(sock)
                except ConnectionError, TimeoutError, EOFError:
                    break
                method = str(req.get("method") or "")
                if method == "__ping__":
                    _send_frame(sock, {"ok": True, "result": "pong"})
                    continue
                if method not in ALLOWED_MT5_METHODS:
                    _send_frame(sock, {"ok": False, "error": f"Method '{method}' is not whitelisted on MT5 RPC bridge"})
                    continue
                raw_args = req.get("args") or []
                raw_kwargs = req.get("kwargs") or {}
                if not isinstance(raw_args, list) or not isinstance(raw_kwargs, dict):
                    _send_frame(sock, {"ok": False, "error": "Invalid RPC args/kwargs types"})
                    continue
                args = [_deserialize_value(a) for a in raw_args]
                kwargs = {str(k): _deserialize_value(v) for k, v in raw_kwargs.items()}
                try:
                    fn = getattr(srv.mt5_module, method)
                    mt5_lock = getattr(srv, "_mt5_lock", None)
                    if mt5_lock is not None:
                        with mt5_lock:
                            res = fn(*args, **kwargs)
                    else:
                        res = fn(*args, **kwargs)
                    _send_frame(sock, {"ok": True, "result": _serialize_value(res)})
                except Exception as exc:
                    _send_frame(sock, {"ok": False, "error": str(exc)})
        except Exception as exc:
            logger.debug("[MT5RpcServer] Session ended: %s", exc)


class MT5AuthenticatedRpcServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    """Thread-safe authenticated TCP/mTLS RPC server wrapping a MetaTrader5 module."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        mt5_module: Any,
        *,
        secret: Optional[str] = None,
        tls_ca: Optional[str] = None,
        tls_cert: Optional[str] = None,
        tls_key: Optional[str] = None,
        timeout: float = _DEFAULT_RPC_TIMEOUT,
    ) -> None:
        eff_secret, eff_ca, eff_cert, eff_key = _resolve_auth_config(secret, tls_ca, tls_cert, tls_key)
        self.mt5_module = mt5_module
        self._mt5_lock = threading.Lock()
        self.secret = eff_secret
        self.timeout = max(1.0, float(timeout))
        self.stop_requested = False
        self.require_client_cert = bool(eff_ca and eff_cert and eff_key)
        self._ssl_ctx: Optional[ssl.SSLContext] = None
        if eff_cert and eff_key:
            ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ctx.load_cert_chain(certfile=eff_cert, keyfile=eff_key)
            if eff_ca:
                ctx.load_verify_locations(cafile=eff_ca)
                ctx.verify_mode = ssl.CERT_REQUIRED
            self._ssl_ctx = ctx
        super().__init__(server_address, _MT5RpcHandler)

    def get_request(self) -> tuple[socket.socket, Any]:
        newsock, fromaddr = super().get_request()
        if self._ssl_ctx is not None:
            newsock = self._ssl_ctx.wrap_socket(newsock, server_side=True)
        return newsock, fromaddr

    def shutdown(self) -> None:
        self.stop_requested = True
        super().shutdown()


class MT5AuthenticatedRpcClient:
    """Fail-closed RPC client proxy exposing only ALLOWED_MT5_METHODS."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        secret: Optional[str] = None,
        tls_ca: Optional[str] = None,
        tls_cert: Optional[str] = None,
        tls_key: Optional[str] = None,
        timeout: float = _DEFAULT_RPC_TIMEOUT,
    ) -> None:
        eff_secret, eff_ca, eff_cert, eff_key = _resolve_auth_config(secret, tls_ca, tls_cert, tls_key)
        self.host = host
        self.port = int(port)
        self.secret = eff_secret
        self.timeout = max(1.0, float(timeout))
        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._ssl_ctx: Optional[ssl.SSLContext] = None
        if eff_ca or (eff_cert and eff_key):
            ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=eff_ca)
            if eff_cert and eff_key:
                ctx.load_cert_chain(certfile=eff_cert, keyfile=eff_key)
            self._ssl_ctx = ctx
        self.connect()

    def connect(self) -> None:
        raw_sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock: socket.socket = raw_sock
        if self._ssl_ctx is not None:
            sock = self._ssl_ctx.wrap_socket(raw_sock, server_hostname=self.host)
        sock.settimeout(self.timeout)
        try:
            challenge = _recv_frame(sock)
            nonce = str(challenge.get("nonce") or "")
            if not nonce:
                raise MT5RpcAuthError("Missing challenge nonce from MT5 RPC server.")
            if self.secret:
                digest = hmac.new(self.secret.encode("utf-8"), nonce.encode("utf-8"), hashlib.sha256).hexdigest()
                _send_frame(sock, {"hmac": digest})
            else:
                _send_frame(sock, {"mtls": True})
            auth_reply = _recv_frame(sock)
            if not auth_reply.get("ok"):
                raise MT5RpcAuthError(str(auth_reply.get("error") or "MT5 RPC authentication rejected"))
            self._sock = sock
        except Exception:
            try:
                sock.close()
            except OSError as exc:
                logger.debug("Closing failed MT5 RPC socket skipped: %s", exc)
            raise

    def call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        if method not in ALLOWED_MT5_METHODS:
            raise AttributeError(f"MetaTrader5 RPC method '{method}' is not whitelisted.")
        with self._lock:
            if self._sock is None:
                self.connect()
            sock = self._sock
            assert sock is not None
            payload = {
                "method": method,
                "args": [_serialize_value(a) for a in args],
                "kwargs": {str(k): _serialize_value(v) for k, v in kwargs.items()},
            }
            try:
                _send_frame(sock, payload)
                resp = _recv_frame(sock)
            except Exception:
                # RC-36: Close & reset socket on any timeout/framing/IO error to prevent stale reply desync.
                try:
                    sock.close()
                except OSError as exc:
                    logger.debug("MT5 RPC socket reset close skipped: %s", exc)
                self._sock = None
                raise
            if not resp.get("ok"):
                raise ConnectionError(str(resp.get("error") or f"MT5 RPC call '{method}' failed"))
            return _deserialize_value(resp.get("result"))

    def close(self) -> None:
        with self._lock:
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError as exc:
                    logger.debug("MT5 RPC socket close skipped: %s", exc)
                self._sock = None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") or name not in ALLOWED_MT5_METHODS:
            raise AttributeError(f"MT5AuthenticatedRpcClient has no whitelisted method '{name}'")

        def _rpc_invoker(*args: Any, **kwargs: Any) -> Any:
            return self.call(name, *args, **kwargs)

        return _rpc_invoker


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] [MT5-RPC] %(message)s")
    parser = argparse.ArgumentParser(description="Authenticated Monika MT5 RPC Server")
    parser.add_argument("--host", default=os.getenv("MT5_RPC_BIND_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MT5_LINUX_PORT", "18812")))
    args = parser.parse_args()

    mt5_mod = importlib.import_module("MetaTrader5")
    srv = MT5AuthenticatedRpcServer((args.host, args.port), mt5_mod)
    logger.info("Authenticated MT5 RPC server listening on %s:%d", args.host, args.port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        logger.info("Authenticated MT5 RPC server interrupted by user; shutting down.")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
