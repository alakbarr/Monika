"""
Remote Gateway Broker Adapter for Cross-Platform Headless Linux / VPS Deployment.
"""

from __future__ import annotations

import logging
import math
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple, Union

import aiohttp

import monika.core.primitives.clock as clock
from monika.domain.execution.broker_plugin import normalize_order_request
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter

logger = logging.getLogger("TradingAgent.BrokerAdapter")


def _as_finite_float(value: Any, *, min_value: float = 0.0, strict_positive: bool = False) -> Optional[float]:
    """Validate and convert numeric input to a finite float, rejecting booleans/NaN/Inf."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except TypeError, ValueError:
        return None
    if not math.isfinite(num):
        return None
    if strict_positive and num <= min_value:
        return None
    if not strict_positive and num < min_value:
        return None
    return num


def _serialize_param_value(value: Any) -> str:
    """Serialize datetime or scalar query/payload parameters cleanly."""
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return str(value)


class MT5RemoteGatewayAdapter(BrokerAdapter):
    """
    Remote Gateway Broker Adapter for decoupled headless Linux / Ubuntu VPS deployment.
    Communicates with a remote MT5 bridge service via HTTP/REST RPC over loopback or WireGuard.
    Implements all 19 BrokerAdapter methods plus EA heartbeat/command relay with fail-closed semantics.
    """

    def __init__(
        self,
        gateway_url: str = "http://127.0.0.1:8080",
        api_token: Optional[Union[str, Any]] = None,
        timeout: float = 10.0,
    ):
        self.gateway_url = gateway_url.rstrip("/")
        secret_getter = getattr(api_token, "get_secret_value", None) if api_token is not None else None
        if callable(secret_getter):
            self.api_token: Optional[str] = str(secret_getter())
        else:
            self.api_token = str(api_token) if api_token is not None else None
        self.timeout = float(timeout)
        self._connected = False

    def _auth_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}
        if extra:
            headers.update(extra)
        return headers

    async def _get_session(self) -> Any:
        from monika.infrastructure.network.http_client_factory import HttpClientFactory

        return await HttpClientFactory.get_instance().get_session()

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        allow_empty_200: bool = False,
    ) -> Tuple[bool, int, Any, str]:
        """Execute HTTP request against gateway, returning `(ok, status, data, error_text)` fail-closed."""
        url = f"{self.gateway_url}{path}"
        headers = self._auth_headers(extra_headers)
        kwargs: Dict[str, Any] = {
            "headers": headers,
            "timeout": aiohttp.ClientTimeout(total=self.timeout),
        }
        if json_body is not None:
            kwargs["json"] = json_body
        if params is not None:
            kwargs["params"] = params

        try:
            session = await self._get_session()
            req_fn = getattr(session, method.lower())
            async with req_fn(url, **kwargs) as resp:
                status = int(resp.status)
                if status == 200:
                    try:
                        data = await resp.json()
                    except Exception as exc:
                        if allow_empty_200:
                            return True, status, {}, ""
                        return False, status, None, f"Invalid JSON response from gateway: {exc}"
                    return True, status, data, ""
                err_text = await resp.text()
                return False, status, None, f"Gateway error {status}: {err_text}"
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            self._connected = False
            return False, 0, None, str(exc)
        except Exception as exc:
            return False, 0, None, str(exc)

    async def is_connected(self) -> bool:
        """Fail-closed gateway connectivity check (overrides permissive base default)."""
        return bool(self._connected)

    async def ensure_connected(self) -> bool:
        """Verify connectivity to remote gateway fail-closed."""
        ok, _status, data, err = await self._request_json("GET", "/health")
        if not ok or not isinstance(data, dict):
            if err:
                logger.debug(f"[MT5RemoteGatewayAdapter] Connection check note: {err}")
            self._connected = False
            return False
        if data.get("connected") is False:
            self._connected = False
            return False
        raw_status = data.get("status")
        if raw_status is not None and str(raw_status).lower() not in ("ok", "healthy"):
            self._connected = False
            return False
        self._connected = True
        return True

    async def get_tick(self, symbol: str) -> dict:
        clean_sym = str(symbol or "").strip()
        if clean_sym:
            safe_sym = urllib.parse.quote(clean_sym, safe="")
            ok, _status, data, err = await self._request_json("GET", f"/tick/{safe_sym}")
            if ok and isinstance(data, dict):
                return data
            if err:
                logger.warning(f"[MT5RemoteGatewayAdapter] get_tick failed for {clean_sym}: {err}")
        return {
            "symbol": symbol,
            "bid": 0.0,
            "ask": 0.0,
            "last": 0.0,
            "spread": 0.0,
            "time": clock.now().isoformat(),
            "error": "Failed to get tick from remote gateway",
        }

    async def get_spread(self, symbol: str) -> dict:
        clean_sym = str(symbol or "").strip()
        err_msg = "Symbol is required"
        if clean_sym:
            safe_sym = urllib.parse.quote(clean_sym, safe="")
            ok, _status, data, err = await self._request_json("GET", f"/spread/{safe_sym}")
            if ok and isinstance(data, dict):
                return data
            err_msg = err or "Failed to get spread from remote gateway"
            logger.warning(f"[MT5RemoteGatewayAdapter] get_spread failed for {clean_sym}: {err_msg}")
        return {
            "symbol": symbol,
            "spread_points": 0.0,
            "spread": 0.0,
            "bid": 0.0,
            "ask": 0.0,
            "spread_cost": 0.0,
            "error": err_msg,
        }

    async def get_quote(self, symbol: str) -> Optional[Dict[str, Any]]:
        clean_sym = str(symbol or "").strip()
        if not clean_sym:
            return None
        safe_sym = urllib.parse.quote(clean_sym, safe="")
        ok, _status, data, err = await self._request_json("GET", f"/quote/{safe_sym}")
        if ok and isinstance(data, dict) and not data.get("error"):
            return data
        if err:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_quote failed for {clean_sym}: {err}")
        return None

    async def get_bars(
        self,
        symbol: str,
        timeframe: str = "H1",
        count: int = 100,
    ) -> List[Dict[str, Any]]:
        clean_sym = str(symbol or "").strip()
        clean_tf = str(timeframe or "").strip()
        if not clean_sym or not clean_tf or isinstance(count, bool) or int(count) <= 0:
            return []
        safe_sym = urllib.parse.quote(clean_sym, safe="")
        ok, _status, data, err = await self._request_json(
            "GET",
            f"/bars/{safe_sym}",
            params={"timeframe": clean_tf, "count": int(count)},
        )
        if ok and isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
        if err:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_bars failed for {clean_sym}/{clean_tf}: {err}")
        return []

    async def get_order_book(self, symbol: str) -> Dict[str, Any]:
        clean_sym = str(symbol or "").strip()
        if not clean_sym:
            return {}
        safe_sym = urllib.parse.quote(clean_sym, safe="")
        ok, _status, data, err = await self._request_json("GET", f"/order-book/{safe_sym}")
        if ok and isinstance(data, dict):
            return data
        if err:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_order_book failed for {clean_sym}: {err}")
        return {}

    async def get_current_price(self, symbol: str) -> dict:
        return await self.get_tick(symbol)

    async def submit_order(self, order: Any, **kwargs: Any) -> dict:
        try:
            norm = normalize_order_request(order)
        except (TypeError, ValueError) as exc:
            return {"success": False, "error": f"Invalid order payload: {exc}"}
        clean_sym = str(norm.symbol or "").strip()
        if not clean_sym:
            return {"success": False, "error": "Order symbol is required"}
        volume = _as_finite_float(norm.volume, min_value=0.0, strict_positive=True)
        if volume is None:
            return {"success": False, "error": f"Invalid order volume: {norm.volume!r}"}
        entry_price = 0.0 if norm.price is None else _as_finite_float(norm.price, min_value=0.0)
        if entry_price is None:
            return {"success": False, "error": f"Invalid order price: {norm.price!r}"}

        raw_sl = kwargs.get("sl") if kwargs.get("sl") is not None else norm.sl
        sl_val: Optional[float] = None
        if raw_sl is not None:
            sl_val = _as_finite_float(raw_sl, min_value=0.0)
            if sl_val is None:
                return {"success": False, "error": f"Invalid stop loss: {raw_sl!r}"}

        raw_tp = kwargs.get("tp") if kwargs.get("tp") is not None else norm.tp
        tp_val: Optional[float] = None
        if raw_tp is not None:
            tp_val = _as_finite_float(raw_tp, min_value=0.0)
            if tp_val is None:
                return {"success": False, "error": f"Invalid take profit: {raw_tp!r}"}

        comment = kwargs.get("comment", norm.comment)
        payload: Dict[str, Any] = {
            "symbol": clean_sym,
            "direction": str(norm.direction or "buy").lower(),
            "order_type": str(getattr(norm.order_type, "value", norm.order_type) or "MARKET"),
            "volume": volume,
            "entry_price": entry_price,
            "stop_loss": sl_val,
            "take_profit": tp_val,
            "client_order_id": norm.client_order_id,
            "comment": str(comment),
        }
        exp_utc = kwargs.get("expiration_utc")
        if exp_utc is not None:
            payload["expiration_utc"] = _serialize_param_value(exp_utc)
        if "max_spread_multiplier" in kwargs and kwargs["max_spread_multiplier"] is not None:
            payload["max_spread_multiplier"] = kwargs["max_spread_multiplier"]

        extra_headers = {"X-Idempotency-Key": str(norm.client_order_id)} if norm.client_order_id else None
        ok, _status, data, err = await self._request_json(
            "POST",
            "/orders",
            json_body=payload,
            extra_headers=extra_headers,
        )
        if ok and isinstance(data, dict):
            return data
        err_msg = err or "Invalid response from gateway"
        logger.error(f"[MT5RemoteGatewayAdapter] submit_order failed: {err_msg}")
        if _status in (0, 409, 502, 503, 504):
            return {
                "success": False,
                "status": "AMBIGUOUS_GATEWAY_FAILURE",
                "ambiguous": True,
                "reconciliation_required": True,
                "error": err_msg,
            }
        return {"success": False, "error": err_msg}

    async def cancel_order(self, client_order_id: str) -> bool:
        cid = str(client_order_id or "").strip()
        if not cid:
            return False
        safe_cid = urllib.parse.quote(cid, safe="")
        ok, _status, data, err = await self._request_json(
            "DELETE",
            f"/orders/{safe_cid}",
            allow_empty_200=True,
        )
        if ok:
            if isinstance(data, dict) and "success" in data:
                return bool(data["success"])
            return True
        logger.warning(f"[MT5RemoteGatewayAdapter] cancel_order failed for {cid}: {err}")
        return False

    async def modify_pending_order(
        self,
        ticket_or_id: Any,
        *,
        price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        expiration_utc: Optional[Any] = None,
    ) -> dict:
        if ticket_or_id is None or isinstance(ticket_or_id, bool) or not str(ticket_or_id).strip():
            return {"success": False, "error": "Invalid order ticket_or_id"}

        payload: Dict[str, Any] = {}
        if price is not None:
            price_val = _as_finite_float(price, min_value=0.0, strict_positive=True)
            if price_val is None:
                return {"success": False, "error": f"Invalid modified price: {price!r}"}
            payload["price"] = price_val
        if sl is not None:
            sl_val = _as_finite_float(sl, min_value=0.0)
            if sl_val is None:
                return {"success": False, "error": f"Invalid modified sl: {sl!r}"}
            payload["sl"] = sl_val
        if tp is not None:
            tp_val = _as_finite_float(tp, min_value=0.0)
            if tp_val is None:
                return {"success": False, "error": f"Invalid modified tp: {tp!r}"}
            payload["tp"] = tp_val
        if expiration_utc is not None:
            payload["expiration_utc"] = _serialize_param_value(expiration_utc)

        if not payload:
            return {"success": False, "error": "At least one modification field is required"}

        safe_id = urllib.parse.quote(str(ticket_or_id).strip(), safe="")
        ok, _status, data, err = await self._request_json(
            "PATCH",
            f"/orders/{safe_id}",
            json_body=payload,
        )
        if ok and isinstance(data, dict):
            return data
        err_msg = err or "Invalid response from gateway"
        logger.warning(f"[MT5RemoteGatewayAdapter] modify_pending_order failed for {ticket_or_id}: {err_msg}")
        return {"success": False, "error": err_msg}

    async def close_position(self, ticket: int, lots: Optional[float] = None) -> dict:
        if isinstance(ticket, bool) or int(ticket) <= 0:
            return {"success": False, "ticket": ticket, "price": 0.0, "pnl": 0.0, "error": "Invalid position ticket"}
        payload: Dict[str, Any] = {}
        if lots is not None:
            lots_val = _as_finite_float(lots, min_value=0.0, strict_positive=True)
            if lots_val is None:
                return {
                    "success": False,
                    "ticket": ticket,
                    "price": 0.0,
                    "pnl": 0.0,
                    "error": f"Invalid lots: {lots!r}",
                }
            payload["lots"] = lots_val

        ok, _status, data, err = await self._request_json(
            "POST",
            f"/positions/{int(ticket)}/close",
            json_body=payload,
        )
        if ok and isinstance(data, dict):
            return data
        err_msg = err or "Invalid response from gateway"
        logger.error(f"[MT5RemoteGatewayAdapter] close_position failed for {ticket}: {err_msg}")
        return {"success": False, "ticket": ticket, "price": 0.0, "pnl": 0.0, "error": err_msg}

    async def close_all_positions(self, comment: str = "KillSwitch") -> dict:
        ok, _status, data, err = await self._request_json(
            "POST",
            "/positions/close-all",
            json_body={"comment": str(comment or "KillSwitch")},
        )
        if ok and isinstance(data, dict):
            return data
        err_msg = err or "Invalid response from gateway"
        logger.error(f"[MT5RemoteGatewayAdapter] close_all_positions failed: {err_msg}")
        return {"closed": 0, "failed": 1, "total": 0, "errors": [err_msg]}

    async def get_orders(self, symbol: Optional[str] = None) -> List[dict]:
        params = {"symbol": symbol} if symbol else {}
        ok, _status, data, err = await self._request_json("GET", "/orders", params=params)
        if ok and isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
        if err:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_orders failed: {err}")
        return []

    async def get_positions(self) -> List[dict]:
        ok, _status, data, err = await self._request_json("GET", "/positions")
        if ok and isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
        if err:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_positions failed: {err}")
        return []

    async def get_open_positions(self, symbol: Optional[str] = None) -> List[dict]:
        positions = await self.get_positions()
        if symbol:
            sym_up = symbol.upper()
            return [p for p in positions if str(p.get("symbol", "")).upper() == sym_up]
        return positions

    async def get_account_info(self) -> dict:
        ok, _status, data, err = await self._request_json("GET", "/account")
        if ok and isinstance(data, dict):
            return data
        if err:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_account_info failed: {err}")
        return {
            "balance": 0.0,
            "equity": 0.0,
            "margin": 0.0,
            "free_margin": 0.0,
            "leverage": 0.0,
            "error": "Gateway unavailable",
        }

    async def _fetch_history(
        self,
        endpoint: str,
        *,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
    ) -> List[dict]:
        params: Dict[str, Any] = {}
        if ticket is not None:
            params["ticket"] = ticket
        if symbol:
            params["symbol"] = symbol
        if date_from is not None:
            params["date_from"] = _serialize_param_value(date_from)
        if date_to is not None:
            params["date_to"] = _serialize_param_value(date_to)
        ok, _status, data, err = await self._request_json("GET", endpoint, params=params)
        if ok and isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
        if err:
            logger.warning(f"[MT5RemoteGatewayAdapter] {endpoint} failed: {err}")
        return []

    async def get_deal_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> List[dict]:
        _ = as_dicts
        return await self._fetch_history(
            "/deals",
            ticket=ticket,
            symbol=symbol,
            date_from=date_from,
            date_to=date_to,
        )

    async def get_order_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> List[dict]:
        _ = as_dicts
        return await self._fetch_history(
            "/order-history",
            ticket=ticket,
            symbol=symbol,
            date_from=date_from,
            date_to=date_to,
        )

    async def send_ea_heartbeat(self, timestamp: Optional[int] = None) -> Dict[str, Any]:
        """Relay backend Unix heartbeat timestamp to local `ai_agent_heartbeat.txt` (G26)."""
        if timestamp is not None:
            if isinstance(timestamp, bool) or int(timestamp) <= 0:
                return {"success": False, "error": "Invalid heartbeat timestamp"}
            ts = int(timestamp)
        else:
            ts = int(time.time())
        ok, _status, data, err = await self._request_json(
            "POST",
            "/ea/heartbeat",
            json_body={"timestamp": ts},
        )
        if ok and isinstance(data, dict):
            return data
        return {"success": False, "error": err or "Failed to relay EA heartbeat"}

    async def get_ea_status(
        self,
        *,
        stale_threshold_seconds: Optional[float] = None,
        expected_magic: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Query remote EA bridge `ea_heartbeat.txt` freshness & magic number parity (G26)."""
        params: Dict[str, Any] = {}
        if stale_threshold_seconds is not None:
            params["stale_threshold_seconds"] = float(stale_threshold_seconds)
        if expected_magic is not None:
            params["expected_magic"] = int(expected_magic)
        ok, _status, data, err = await self._request_json("GET", "/ea/status", params=params or None)
        if ok and isinstance(data, dict):
            return data
        return {
            "alive": False,
            "stale_seconds": -1,
            "ea_magic": None,
            "expected_magic": expected_magic,
            "magic_match": False,
            "reason": err or "Failed to query EA status",
        }

    async def send_ea_command(
        self,
        command: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Relay an allowlisted emergency/diagnostic command to remote EA bridge (G26)."""
        clean_cmd = str(command or "").strip().upper()
        if not clean_cmd:
            return {"success": False, "error": "EA command is required"}
        body: Dict[str, Any] = dict(payload) if payload else {}
        body["command"] = clean_cmd
        ok, _status, data, err = await self._request_json("POST", "/ea/command", json_body=body)
        if ok and isinstance(data, dict):
            return data
        return {"success": False, "command": clean_cmd, "error": err or "Failed to relay EA command"}
