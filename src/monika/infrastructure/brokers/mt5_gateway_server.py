"""
Split Execution MT5 HTTP/REST Gateway Server & EA Watchdog Relay (G13, G26, G43).

Runs alongside Windows MetaTrader 5 + AIAgent_EA.ex5 and exposes all 19 BrokerAdapter
operations plus EA heartbeat/command relay over loopback (`127.0.0.1`) and optional
Tailscale WireGuard interfaces (`100.64.0.0/10` / `fd7a:115c:a1e0::/48`).
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import socket
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Dict, Literal, Mapping, Optional, Sequence

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from monika.core.config.settings import is_placeholder_secret, load_settings
from monika.core.exceptions import BrokerConnectionError
from monika.core.paths import atomic_write_text
from monika.domain.execution.broker_plugin import OrderRequest
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter
from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import EA_STALE_THRESHOLD_SECONDS, HeartbeatManager
from monika.infrastructure.network.remote_tunnel_manager import probe_tailscale

logger = logging.getLogger("TradingAgent.MT5GatewayServer")

_TAILSCALE_IPV4_NET = ipaddress.IPv4Network("100.64.0.0/10")
_TAILSCALE_IPV6_NET = ipaddress.IPv6Network("fd7a:115c:a1e0::/48")
_MIN_TOKEN_LEN = 16
_MAX_EA_FUTURE_SKEW_SECS = 60
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._/#-]{1,64}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_EA_COMMAND_FILENAME = "monika_ea_cmd.json"
_EA_ACK_FILENAME = "monika_ea_cmd_ack.json"


class MT5GatewayConfigError(ValueError):
    """Raised when MT5 Execution Gateway configuration violates fail-closed security rules."""


def validate_gateway_auth_token(token: Optional[str]) -> str:
    """Validate Bearer token fail-closed: non-empty, >= 16 chars, and non-placeholder."""
    clean = (token or "").strip()
    if len(clean) < _MIN_TOKEN_LEN or is_placeholder_secret(clean):
        raise MT5GatewayConfigError("MT5_GATEWAY_TOKEN must be a non-placeholder secret of at least 16 characters.")
    return clean


def validate_gateway_bind_host(host: str) -> str:
    """Allow only loopback or Tailscale WireGuard addresses; reject 0.0.0.0/::/LAN/public IPs."""
    clean = (host or "").strip()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1].strip()
    if not clean or clean in ("0.0.0.0", "::", "*"):
        raise MT5GatewayConfigError(f"Forbidden wildcard/empty gateway bind host: {host!r}")
    if clean.lower() == "localhost":
        return "localhost"
    try:
        ip_obj = ipaddress.ip_address(clean)
    except ValueError as exc:
        raise MT5GatewayConfigError(
            f"Gateway bind host must be localhost, loopback, or Tailscale IP: {host!r}"
        ) from exc

    is_tailscale = (isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _TAILSCALE_IPV4_NET) or (
        isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj in _TAILSCALE_IPV6_NET
    )
    if not ip_obj.is_loopback and not is_tailscale:
        raise MT5GatewayConfigError(
            f"Gateway bind host {host!r} rejected fail-closed; only loopback or Tailscale WireGuard IPs are allowed."
        )
    return str(ip_obj)


def resolve_gateway_bind_hosts(
    primary_host: str = "127.0.0.1",
    *,
    extra_hosts: Optional[str] = None,
    include_tailscale: bool = True,
) -> list[str]:
    """Build validated deduplicated bind list from primary host, Tailscale IP, and extras."""
    hosts: list[str] = [validate_gateway_bind_host(primary_host)]
    if include_tailscale:
        _installed, connected, ts_ip, _url = probe_tailscale()
        if connected and ts_ip:
            valid_ts = validate_gateway_bind_host(ts_ip)
            if valid_ts not in hosts:
                hosts.append(valid_ts)
    for raw_item in (extra_hosts or "").split(","):
        if raw_item.strip():
            cand = validate_gateway_bind_host(raw_item)
            if cand not in hosts:
                hosts.append(cand)
    return hosts


def _close_sockets(sockets: Sequence[socket.socket]) -> None:
    for sock in sockets:
        try:
            sock.close()
        except OSError:
            logger.debug("Suppressed socket cleanup error")


def build_gateway_bind_sockets(hosts: Sequence[str], port: int) -> list[socket.socket]:
    """Bind non-blocking TCP sockets for multi-host Uvicorn startup with atomic rollback."""
    if isinstance(port, bool) or int(port) <= 0 or int(port) > 65535:
        raise MT5GatewayConfigError(f"Invalid gateway port: {port!r}")
    port_int = int(port)
    bound: list[socket.socket] = []
    try:
        for raw_host in hosts:
            host = validate_gateway_bind_host(raw_host)
            bind_addr = "127.0.0.1" if host.lower() == "localhost" else host
            sock = socket.socket(socket.AF_INET6 if ":" in bind_addr else socket.AF_INET, socket.SOCK_STREAM)
            reuse_opt = getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR)
            sock.setsockopt(socket.SOL_SOCKET, reuse_opt, 1)
            sock.bind((bind_addr, port_int))
            sock.listen(128)
            sock.setblocking(False)
            bound.append(sock)
    except Exception:
        _close_sockets(bound)
        raise
    return bound


def _to_json_safe(value: Any) -> Any:
    """Recursively convert broker objects, decimals, datetimes, DataFrames, and non-finite floats."""
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, datetime):
        aware = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return aware.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _to_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_json_safe(item) for item in value]
    to_dict_fn = getattr(value, "to_dict", None)
    if callable(to_dict_fn):
        return _to_json_safe(to_dict_fn(orient="records"))
    item_fn = getattr(value, "item", None)
    if callable(item_fn):
        return _to_json_safe(item_fn())
    return str(value)


def _parse_optional_datetime(raw: Optional[str]) -> Optional[datetime]:
    if raw is None:
        return None
    clean = raw.strip()
    if not clean:
        return None
    try:
        dt = datetime.fromisoformat(clean.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid ISO datetime parameter: {raw!r}") from exc
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _validate_symbol(symbol: str) -> str:
    clean = (symbol or "").strip()
    if not _SYMBOL_RE.match(clean) or ".." in clean:
        raise HTTPException(status_code=400, detail=f"Invalid trading symbol: {symbol!r}")
    return clean


def _validate_screenshot_filename(raw_path: Optional[str], symbol: str) -> str:
    if raw_path is None or not raw_path.strip():
        safe_sym = re.sub(r"[^A-Za-z0-9._-]", "_", symbol)
        return f"ea_screenshot_{safe_sym}.png"
    clean = raw_path.strip()
    if ".." in clean or "/" in clean or "\\" in clean or not _SAFE_FILENAME_RE.match(clean):
        raise HTTPException(status_code=400, detail="Unsafe screenshot filepath; basename only allowed")
    return clean


@dataclass
class _IdempotencyEntry:
    state: Literal["IN_FLIGHT", "COMPLETED"]
    expires_at: float
    result: Optional[Dict[str, Any]] = None


class GatewayIdempotencyCache:
    """Async-safe TTL idempotency cache preventing duplicate remote order submissions."""

    def __init__(
        self,
        *,
        inflight_ttl_seconds: float = 90.0,
        completed_ttl_seconds: float = 300.0,
        max_entries: int = 4096,
    ) -> None:
        self._inflight_ttl = float(inflight_ttl_seconds)
        self._completed_ttl = float(completed_ttl_seconds)
        self._max_entries = max(16, int(max_entries))
        self._entries: Dict[str, _IdempotencyEntry] = {}
        self._lock = asyncio.Lock()

    def _prune_unlocked(self, now: float) -> None:
        expired = [k for k, v in self._entries.items() if v.expires_at <= now]
        for k in expired:
            self._entries.pop(k, None)
        while len(self._entries) >= self._max_entries:
            oldest_key = next(iter(self._entries))
            self._entries.pop(oldest_key, None)

    async def begin(self, key: str) -> tuple[Literal["ACQUIRED", "IN_FLIGHT", "COMPLETED"], Optional[Dict[str, Any]]]:
        now = time.monotonic()
        async with self._lock:
            self._prune_unlocked(now)
            existing = self._entries.get(key)
            if existing is not None:
                if existing.state == "COMPLETED" and existing.result is not None:
                    return "COMPLETED", dict(existing.result)
                return "IN_FLIGHT", None
            self._entries[key] = _IdempotencyEntry(state="IN_FLIGHT", expires_at=now + self._inflight_ttl)
            return "ACQUIRED", None

    async def complete(self, key: str, result: Dict[str, Any]) -> None:
        async with self._lock:
            self._entries[key] = _IdempotencyEntry(
                state="COMPLETED",
                expires_at=time.monotonic() + self._completed_ttl,
                result=dict(result),
            )

    async def release(self, key: str) -> None:
        async with self._lock:
            self._entries.pop(key, None)


class GatewaySubmitOrderRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=64)
    direction: Literal["buy", "sell", "BUY", "SELL"]
    order_type: str = Field(default="MARKET", min_length=1, max_length=32)
    volume: float = Field(..., gt=0.0, allow_inf_nan=False)
    entry_price: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    stop_loss: Optional[float] = Field(default=None, ge=0.0)
    take_profit: Optional[float] = Field(default=None, ge=0.0)
    client_order_id: Optional[str] = Field(default=None, max_length=128)
    comment: str = Field(default="", max_length=128)
    expiration_utc: Optional[str] = Field(default=None, max_length=64)
    max_spread_multiplier: Optional[float] = Field(default=None, gt=0.0)


class GatewayModifyOrderRequest(BaseModel):
    price: Optional[float] = Field(default=None, gt=0.0)
    sl: Optional[float] = Field(default=None, ge=0.0)
    tp: Optional[float] = Field(default=None, ge=0.0)
    expiration_utc: Optional[str] = Field(default=None, max_length=64)


class GatewayClosePositionRequest(BaseModel):
    lots: Optional[float] = Field(default=None, gt=0.0)


class GatewayCloseAllRequest(BaseModel):
    comment: str = Field(default="KillSwitch", min_length=1, max_length=64)


class EaHeartbeatRequest(BaseModel):
    timestamp: Optional[int] = Field(default=None)


class EaCommandRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=64)
    symbol: Optional[str] = Field(default=None, max_length=64)
    width: int = Field(default=1280, ge=100, le=4096)
    height: int = Field(default=720, ge=100, le=4096)
    filepath: Optional[str] = Field(default=None, max_length=128)
    comment: str = Field(default="RemoteEmergencyClose", min_length=1, max_length=64)


def _validate_positive_timeout(val: float, name: str) -> float:
    if isinstance(val, bool) or not math.isfinite(float(val)) or float(val) <= 0.0:
        raise MT5GatewayConfigError(f"{name} must be a finite positive number")
    return float(val)


def create_gateway_app(
    broker: BrokerAdapter,
    *,
    auth_token: str,
    heartbeat_manager: Optional[HeartbeatManager] = None,
    request_timeout_seconds: float = 10.0,
    close_all_timeout_seconds: float = 25.0,
) -> FastAPI:
    """Construct the fail-closed FastAPI application serving all 19 broker methods & EA relay."""
    validated_token = validate_gateway_auth_token(auth_token)
    req_timeout = _validate_positive_timeout(request_timeout_seconds, "request_timeout_seconds")
    close_timeout = _validate_positive_timeout(close_all_timeout_seconds, "close_all_timeout_seconds")
    hb_mgr = heartbeat_manager or HeartbeatManager()
    idem_cache = GatewayIdempotencyCache()

    async def _require_bearer(request: Request) -> None:
        scheme, _, candidate = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            candidate.strip().encode("utf-8"), validated_token.encode("utf-8")
        ):
            raise HTTPException(status_code=401, detail="Unauthorized", headers={"WWW-Authenticate": "Bearer"})

    async def _run_broker(coro: Any, *, timeout_secs: Optional[float] = None) -> Any:
        try:
            async with asyncio.timeout(timeout_secs if timeout_secs is not None else req_timeout):
                return await coro
        except TimeoutError as exc:
            raise HTTPException(status_code=504, detail="Broker operation timed out") from exc
        except BrokerConnectionError as exc:
            raise HTTPException(status_code=503, detail=str(exc) or "Broker unavailable") from exc

    app = FastAPI(
        title="Monika Split MT5 Execution Gateway", version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None
    )
    router = APIRouter(dependencies=[Depends(_require_bearer)])

    @router.get("/health")
    async def gateway_health() -> JSONResponse:
        connected = bool(await _run_broker(broker.ensure_connected()))
        ea_alive, ea_stale = await asyncio.to_thread(hb_mgr.check_ea_alive)
        payload = {
            "status": "ok" if connected else "disconnected",
            "connected": connected,
            "ea_alive": bool(ea_alive),
            "ea_stale_seconds": int(ea_stale),
        }
        return JSONResponse(status_code=200 if connected else 503, content=payload)

    async def _fetch_symbol_dict(symbol: str, broker_fn: Any, fallback_err: str) -> Dict[str, Any]:
        sym = _validate_symbol(symbol)
        res = await _run_broker(broker_fn(sym))
        if not isinstance(res, dict) or res.get("error"):
            err = res.get("error") if isinstance(res, dict) else fallback_err
            raise HTTPException(status_code=503, detail=str(err))
        return dict(_to_json_safe(res))

    async def _fetch_history_list(
        broker_fn: Any,
        *,
        ticket: Optional[int],
        symbol: Optional[str],
        date_from: Optional[str],
        date_to: Optional[str],
    ) -> list[Dict[str, Any]]:
        rows = await _run_broker(
            broker_fn(
                ticket=ticket,
                symbol=_validate_symbol(symbol) if symbol else None,
                date_from=_parse_optional_datetime(date_from),
                date_to=_parse_optional_datetime(date_to),
                as_dicts=True,
            )
        )
        safe = _to_json_safe(rows)
        return list(safe) if isinstance(safe, list) else []

    @router.get("/tick/{symbol}")
    async def gateway_get_tick(symbol: str) -> Dict[str, Any]:
        return await _fetch_symbol_dict(symbol, broker.get_tick, "Invalid tick response")

    @router.get("/spread/{symbol}")
    async def gateway_get_spread(symbol: str) -> Dict[str, Any]:
        return await _fetch_symbol_dict(symbol, broker.get_spread, "Invalid spread response")

    @router.get("/quote/{symbol}")
    async def gateway_get_quote(symbol: str) -> Dict[str, Any]:
        return await _fetch_symbol_dict(symbol, broker.get_quote, "Quote unavailable")

    @router.get("/bars/{symbol}")
    async def gateway_get_bars(
        symbol: str,
        timeframe: Annotated[str, Query(min_length=1, max_length=16)] = "H1",
        count: Annotated[int, Query(ge=1, le=5000)] = 100,
    ) -> list[Dict[str, Any]]:
        sym = _validate_symbol(symbol)
        res = await _run_broker(broker.get_bars(sym, timeframe=timeframe.strip(), count=count))
        safe = _to_json_safe(res)
        return list(safe) if isinstance(safe, list) else []

    @router.get("/order-book/{symbol}")
    async def gateway_get_order_book(symbol: str) -> Dict[str, Any]:
        sym = _validate_symbol(symbol)
        res = await _run_broker(broker.get_order_book(sym))
        if not isinstance(res, dict):
            return {}
        return dict(_to_json_safe(res))

    @router.post("/orders")
    async def gateway_submit_order(
        payload: GatewaySubmitOrderRequest,
        x_idempotency_key: Annotated[Optional[str], Header(alias="X-Idempotency-Key")] = None,
    ) -> Dict[str, Any]:
        sym = _validate_symbol(payload.symbol)
        exp_dt = _parse_optional_datetime(payload.expiration_utc)
        idem_key = (x_idempotency_key or payload.client_order_id or "").strip()
        if idem_key:
            state, cached = await idem_cache.begin(idem_key)
            if state == "COMPLETED" and cached is not None:
                return cached
            if state == "IN_FLIGHT":
                raise HTTPException(status_code=409, detail="Order with this idempotency key is already in flight")

        order_req = OrderRequest(
            symbol=sym,
            direction=payload.direction.lower(),
            volume=float(payload.volume),
            order_type=payload.order_type.upper(),
            price=float(payload.entry_price) if payload.entry_price > 0.0 else None,
            sl=payload.stop_loss,
            tp=payload.take_profit,
            comment=payload.comment,
            client_order_id=payload.client_order_id,
        )
        submit_kwargs: Dict[str, Any] = {
            "sl": payload.stop_loss,
            "tp": payload.take_profit,
            "comment": payload.comment,
        }
        if exp_dt is not None:
            submit_kwargs["expiration_utc"] = exp_dt
        if payload.max_spread_multiplier is not None:
            submit_kwargs["max_spread_multiplier"] = payload.max_spread_multiplier

        try:
            res = await _run_broker(broker.submit_order(order_req, **submit_kwargs))
        except HTTPException as exc:
            if idem_key and exc.status_code != 504:
                await idem_cache.release(idem_key)
            raise
        except Exception:
            if idem_key:
                await idem_cache.release(idem_key)
            raise

        safe_res = dict(_to_json_safe(res)) if isinstance(res, dict) else {"success": False, "error": "Invalid result"}
        if idem_key:
            if safe_res.get("success"):
                await idem_cache.complete(idem_key, safe_res)
            else:
                await idem_cache.release(idem_key)
        return safe_res

    @router.delete("/orders/{client_order_id}")
    async def gateway_cancel_order(client_order_id: str) -> Dict[str, Any]:
        cid = client_order_id.strip()
        if not cid:
            raise HTTPException(status_code=400, detail="client_order_id is required")
        ok = bool(await _run_broker(broker.cancel_order(cid)))
        if not ok:
            raise HTTPException(status_code=404, detail=f"Order {cid} could not be cancelled")
        return {"success": True, "client_order_id": cid}

    @router.patch("/orders/{ticket_or_id}")
    async def gateway_modify_order(ticket_or_id: str, payload: GatewayModifyOrderRequest) -> Dict[str, Any]:
        clean_id = ticket_or_id.strip()
        if not clean_id:
            raise HTTPException(status_code=400, detail="ticket_or_id is required")
        exp_dt = _parse_optional_datetime(payload.expiration_utc)
        if payload.price is None and payload.sl is None and payload.tp is None and exp_dt is None:
            raise HTTPException(status_code=400, detail="At least one modification field is required")
        res = await _run_broker(
            broker.modify_pending_order(
                clean_id, price=payload.price, sl=payload.sl, tp=payload.tp, expiration_utc=exp_dt
            )
        )
        return dict(_to_json_safe(res)) if isinstance(res, dict) else {"success": False, "error": "Invalid result"}

    @router.get("/orders")
    async def gateway_get_orders(symbol: Annotated[Optional[str], Query()] = None) -> list[Dict[str, Any]]:
        orders = await _run_broker(broker.get_orders(symbol=_validate_symbol(symbol) if symbol else None))
        safe = _to_json_safe(orders)
        return list(safe) if isinstance(safe, list) else []

    @router.get("/positions")
    async def gateway_get_positions(symbol: Annotated[Optional[str], Query()] = None) -> list[Dict[str, Any]]:
        positions = await _run_broker(
            broker.get_open_positions(symbol=_validate_symbol(symbol)) if symbol else broker.get_positions()
        )
        safe = _to_json_safe(positions)
        return list(safe) if isinstance(safe, list) else []

    @router.post("/positions/close-all")
    async def gateway_close_all_positions(payload: Optional[GatewayCloseAllRequest] = None) -> Dict[str, Any]:
        comment = payload.comment if payload is not None else "KillSwitch"
        res = await _run_broker(broker.close_all_positions(comment=comment), timeout_secs=close_timeout)
        return dict(_to_json_safe(res)) if isinstance(res, dict) else {"closed": 0, "failed": 1, "total": 0}

    @router.post("/positions/{ticket}/close")
    async def gateway_close_position(
        ticket: int, payload: Optional[GatewayClosePositionRequest] = None
    ) -> Dict[str, Any]:
        if ticket <= 0:
            raise HTTPException(status_code=400, detail="ticket must be positive")
        lots = payload.lots if payload is not None else None
        res = await _run_broker(broker.close_position(ticket, lots=lots))
        return dict(_to_json_safe(res)) if isinstance(res, dict) else {"success": False, "ticket": ticket}

    @router.get("/account")
    async def gateway_get_account() -> Dict[str, Any]:
        res = await _run_broker(broker.get_account_info())
        if not isinstance(res, dict) or not res or res.get("error"):
            err = res.get("error") if isinstance(res, dict) else "Account info unavailable"
            raise HTTPException(status_code=503, detail=str(err or "Account info unavailable"))
        return dict(_to_json_safe(res))

    @router.get("/deals")
    async def gateway_get_deals(
        ticket: Annotated[Optional[int], Query()] = None,
        symbol: Annotated[Optional[str], Query()] = None,
        date_from: Annotated[Optional[str], Query()] = None,
        date_to: Annotated[Optional[str], Query()] = None,
    ) -> list[Dict[str, Any]]:
        return await _fetch_history_list(
            broker.get_deal_history,
            ticket=ticket,
            symbol=symbol,
            date_from=date_from,
            date_to=date_to,
        )

    @router.get("/order-history")
    async def gateway_get_order_history(
        ticket: Annotated[Optional[int], Query()] = None,
        symbol: Annotated[Optional[str], Query()] = None,
        date_from: Annotated[Optional[str], Query()] = None,
        date_to: Annotated[Optional[str], Query()] = None,
    ) -> list[Dict[str, Any]]:
        return await _fetch_history_list(
            broker.get_order_history,
            ticket=ticket,
            symbol=symbol,
            date_from=date_from,
            date_to=date_to,
        )

    @router.post("/ea/heartbeat")
    async def gateway_post_ea_heartbeat(payload: Optional[EaHeartbeatRequest] = None) -> Dict[str, Any]:
        now_ts = int(time.time())
        ts = payload.timestamp if (payload is not None and payload.timestamp is not None) else now_ts
        if ts <= 0:
            raise HTTPException(status_code=400, detail="Heartbeat timestamp must be positive")
        lag = now_ts - ts
        if lag > EA_STALE_THRESHOLD_SECONDS or -lag > _MAX_EA_FUTURE_SKEW_SECS:
            raise HTTPException(
                status_code=400,
                detail=f"Heartbeat timestamp outside safe skew/freshness window ({lag}s)",
            )
        await asyncio.to_thread(atomic_write_text, hb_mgr.heartbeat_file, str(ts))
        return {
            "success": True,
            "timestamp": int(ts),
            "heartbeat_file": str(hb_mgr.heartbeat_file),
        }

    @router.get("/ea/status")
    async def gateway_get_ea_status(
        stale_threshold_seconds: Annotated[Optional[float], Query(gt=0.0)] = None,
        expected_magic: Annotated[Optional[int], Query()] = None,
    ) -> Dict[str, Any]:
        alive, stale = await asyncio.to_thread(
            hb_mgr.check_ea_alive,
            stale_threshold_seconds=stale_threshold_seconds,
            expected_magic=expected_magic,
        )
        eff_magic = expected_magic if expected_magic is not None else hb_mgr.expected_magic
        magic_match = bool(
            alive and (eff_magic is None or hb_mgr.last_ea_magic is None or hb_mgr.last_ea_magic == eff_magic)
        )
        return {
            "alive": bool(alive),
            "stale_seconds": int(stale),
            "ea_magic": hb_mgr.last_ea_magic,
            "expected_magic": eff_magic,
            "magic_match": magic_match,
            "reason": hb_mgr.last_failure_reason,
        }

    @router.post("/ea/command")
    async def gateway_post_ea_command(payload: EaCommandRequest) -> Dict[str, Any]:
        cmd = payload.command.strip().upper()
        if cmd == "CAPTURE_SCREENSHOT":
            sym = _validate_symbol(payload.symbol or "EURUSD")
            safe_file = _validate_screenshot_filename(payload.filepath, sym)
            cmd_path = Path(hb_mgr.common_path) / _EA_COMMAND_FILENAME
            cmd_body = json.dumps(
                {
                    "command": "CAPTURE_SCREENSHOT",
                    "symbol": sym,
                    "width": payload.width,
                    "height": payload.height,
                    "filepath": safe_file,
                    "timestamp": int(time.time()),
                },
                separators=(",", ":"),
            )
            await asyncio.to_thread(atomic_write_text, cmd_path, cmd_body)
            return {
                "success": True,
                "command": "CAPTURE_SCREENSHOT",
                "symbol": sym,
                "filepath": safe_file,
                "command_file": str(cmd_path),
            }

        if cmd == "EMERGENCY_CLOSE_ALL":
            close_res = await _run_broker(
                broker.close_all_positions(comment=payload.comment),
                timeout_secs=close_timeout,
            )
            stale_ts = max(1, int(time.time()) - (EA_STALE_THRESHOLD_SECONDS + 60))
            await asyncio.to_thread(atomic_write_text, hb_mgr.heartbeat_file, str(stale_ts))
            return {
                "success": True,
                "command": "EMERGENCY_CLOSE_ALL",
                "broker_result": _to_json_safe(close_res),
                "heartbeat_stale_written": stale_ts,
            }

        if cmd == "READ_ACK":
            ack_path = Path(hb_mgr.common_path) / _EA_ACK_FILENAME
            if not ack_path.is_file():
                return {"success": False, "command": "READ_ACK", "ack": None, "error": "EA ack file not found"}
            raw_ack = await asyncio.to_thread(ack_path.read_text, encoding="utf-8")
            try:
                parsed = json.loads(raw_ack)
            except json.JSONDecodeError:
                return {"success": False, "command": "READ_ACK", "ack": None, "error": "Corrupt EA ack JSON"}
            return {"success": True, "command": "READ_ACK", "ack": _to_json_safe(parsed)}

        raise HTTPException(status_code=400, detail=f"Unsupported EA command: {cmd!r}")

    app.include_router(router)
    return app


class MT5ExecutionGatewayServer:
    """Lifecycle wrapper binding Split MT5 Gateway over loopback + optional Tailscale IP."""

    def __init__(
        self,
        broker: BrokerAdapter,
        *,
        auth_token: Optional[str] = None,
        heartbeat_manager: Optional[HeartbeatManager] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        extra_bind_hosts: Optional[str] = None,
        include_tailscale: bool = True,
        request_timeout_seconds: float = 10.0,
        close_all_timeout_seconds: float = 25.0,
    ) -> None:
        eff_token = auth_token if auth_token is not None else os.getenv("MT5_GATEWAY_TOKEN", "")
        eff_host = host if host is not None else os.getenv("MT5_GATEWAY_HOST", "127.0.0.1")
        eff_extra = extra_bind_hosts if extra_bind_hosts is not None else os.getenv("MT5_GATEWAY_EXTRA_BIND_HOSTS", "")
        eff_port_raw = port if port is not None else int(os.getenv("MT5_GATEWAY_PORT", "8080") or "8080")
        if isinstance(eff_port_raw, bool) or int(eff_port_raw) <= 0 or int(eff_port_raw) > 65535:
            raise MT5GatewayConfigError(f"Invalid MT5_GATEWAY_PORT: {eff_port_raw!r}")

        self.port = int(eff_port_raw)
        self.bind_hosts = resolve_gateway_bind_hosts(
            eff_host,
            extra_hosts=eff_extra,
            include_tailscale=include_tailscale,
        )
        self.app = create_gateway_app(
            broker,
            auth_token=eff_token,
            heartbeat_manager=heartbeat_manager,
            request_timeout_seconds=request_timeout_seconds,
            close_all_timeout_seconds=close_all_timeout_seconds,
        )

    async def serve(
        self,
        *,
        shutdown_event: Optional[asyncio.Event] = None,
        sockets: Optional[list[socket.socket]] = None,
    ) -> None:
        owned_sockets = build_gateway_bind_sockets(self.bind_hosts, self.port) if sockets is None else []
        active_sockets = list(sockets) if sockets is not None else owned_sockets
        primary = "127.0.0.1" if self.bind_hosts[0].lower() == "localhost" else self.bind_hosts[0]
        config = uvicorn.Config(app=self.app, host=primary, port=self.port, log_level="warning", loop="asyncio")
        server = uvicorn.Server(config)
        setattr(server, "install_signal_handlers", lambda: None)

        exit_task: Optional[asyncio.Task[None]] = None
        if shutdown_event is not None:

            async def _watch_shutdown() -> None:
                await shutdown_event.wait()
                server.should_exit = True

            exit_task = asyncio.create_task(_watch_shutdown())

        try:
            await server.serve(sockets=active_sockets)
        finally:
            if exit_task is not None and not exit_task.done():
                exit_task.cancel()
                try:
                    await exit_task
                except asyncio.CancelledError:
                    logger.debug("Gateway shutdown watcher cancelled")
            _close_sockets(owned_sockets)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint starting the fail-closed Split MT5 Execution Gateway server."""
    parser = argparse.ArgumentParser(description="Monika Split MT5 Execution Gateway Server")
    parser.add_argument("--host", default=None, help="Primary bind host (loopback or Tailscale IP)")
    parser.add_argument("--port", type=int, default=None, help="Listening port (default MT5_GATEWAY_PORT or 8080)")
    parser.add_argument("--dry-run", action="store_true", help="Enable MT5LiveAdapter dry-run simulation mode")
    parser.add_argument("--no-tailscale", action="store_true", help="Do not auto-bind Tailscale interface IP")
    args = parser.parse_args(list(argv) if argv is not None else None)

    settings = load_settings()
    broker = MT5LiveAdapter(settings=settings, dry_run=bool(args.dry_run))
    hb_manager = HeartbeatManager(settings=settings)
    server = MT5ExecutionGatewayServer(
        broker,
        heartbeat_manager=hb_manager,
        host=args.host,
        port=args.port,
        include_tailscale=not bool(args.no_tailscale),
    )
    logger.info("Starting MT5 Execution Gateway on %s:%d", server.bind_hosts, server.port)
    asyncio.run(server.serve())
    return 0


__all__ = [
    "EaCommandRequest",
    "EaHeartbeatRequest",
    "GatewayCloseAllRequest",
    "GatewayClosePositionRequest",
    "GatewayIdempotencyCache",
    "GatewayModifyOrderRequest",
    "GatewaySubmitOrderRequest",
    "MT5ExecutionGatewayServer",
    "MT5GatewayConfigError",
    "build_gateway_bind_sockets",
    "create_gateway_app",
    "main",
    "resolve_gateway_bind_hosts",
    "validate_gateway_auth_token",
    "validate_gateway_bind_host",
]

if __name__ == "__main__":
    raise SystemExit(main())
