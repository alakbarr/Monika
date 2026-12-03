"""
Remote Gateway Broker Adapter for Cross-Platform Headless Linux / VPS Deployment.
"""

import logging
import urllib.parse
from typing import Any, List, Optional, Union

import aiohttp

import monika.core.primitives.clock as clock
from monika.domain.execution.broker_plugin import normalize_order_request
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter

logger = logging.getLogger("TradingAgent.BrokerAdapter")


class MT5RemoteGatewayAdapter(BrokerAdapter):
    """
    Remote Gateway Broker Adapter for decoupled headless Linux / Ubuntu VPS deployment.
    Communicates with a remote MT5 bridge service via HTTP/REST / WebSocket RPC.
    Enables running the AI Trading Agent without requiring local Windows MetaTrader5 C-extension.
    """

    def __init__(
        self,
        gateway_url: str = "http://127.0.0.1:8080",
        api_token: Optional[Union[str, Any]] = None,
        timeout: float = 10.0,
    ):
        self.gateway_url = gateway_url.rstrip("/")
        if api_token is not None and callable(getattr(api_token, "get_secret_value", None)):
            self.api_token = str(getattr(api_token, "get_secret_value")())
        else:
            self.api_token = str(api_token) if api_token is not None else None
        self.timeout = timeout
        self._connected = False

    async def _get_session(self) -> Any:
        from monika.infrastructure.network.http_client_factory import HttpClientFactory

        return await HttpClientFactory.get_instance().get_session()

    async def ensure_connected(self) -> bool:
        """Verify connectivity to remote gateway."""
        try:
            headers = {"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}
            session = await self._get_session()
            async with session.get(
                f"{self.gateway_url}/health",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as resp:
                self._connected = resp.status == 200
                return self._connected
        except Exception as e:
            logger.debug(f"[MT5RemoteGatewayAdapter] Connection check note: {e}")
            self._connected = False
            return False

    async def get_tick(self, symbol: str) -> dict:
        try:
            headers = {"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}
            safe_sym = urllib.parse.quote(symbol, safe="")
            session = await self._get_session()
            async with session.get(
                f"{self.gateway_url}/tick/{safe_sym}",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if isinstance(data, dict):
                        return data
        except Exception as e:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_tick failed for {symbol}: {e}")
        return {
            "symbol": symbol,
            "bid": 0.0,
            "ask": 0.0,
            "last": 0.0,
            "spread": 0.0,
            "time": clock.now().isoformat(),
            "error": "Failed to get tick from remote gateway",
        }

    async def get_current_price(self, symbol: str) -> dict:
        return await self.get_tick(symbol)

    async def submit_order(self, order: Any, **kwargs) -> dict:
        order = normalize_order_request(order)
        try:
            headers = {"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}
            order_type_val = getattr(order.order_type, "value", str(order.order_type))
            volume = getattr(order, "volume", None) or getattr(order, "requested_volume", 0.0)
            entry_price = (
                getattr(order, "entry_price", None)
                or getattr(order, "requested_price", 0.0)
                or getattr(order, "price", 0.0)
            )
            direction = getattr(order, "direction", "buy")
            sl = kwargs.get("sl") or getattr(order, "stop_loss", None) or getattr(order, "sl", None)
            tp = kwargs.get("tp") or getattr(order, "take_profit", None) or getattr(order, "tp", None)
            comment = kwargs.get("comment", getattr(order, "comment", ""))
            payload = {
                "symbol": order.symbol,
                "direction": str(direction).lower(),
                "order_type": order_type_val,
                "volume": float(volume),
                "entry_price": float(entry_price),
                "stop_loss": float(sl) if sl is not None else None,
                "take_profit": float(tp) if tp is not None else None,
                "client_order_id": order.client_order_id,
                "comment": str(comment),
            }
            session = await self._get_session()
            async with session.post(
                f"{self.gateway_url}/orders",
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as resp:
                if resp.status == 200:
                    return await resp.json()
                err_text = await resp.text()
                return {"success": False, "error": f"Gateway error {resp.status}: {err_text}"}
        except Exception as e:
            logger.error(f"[MT5RemoteGatewayAdapter] submit_order failed: {e}")
            return {"success": False, "error": str(e)}

    async def cancel_order(self, client_order_id: str) -> bool:
        try:
            headers = {"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}
            safe_cid = urllib.parse.quote(str(client_order_id), safe="")
            session = await self._get_session()
            async with session.delete(
                f"{self.gateway_url}/orders/{safe_cid}",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as resp:
                return resp.status == 200
        except Exception as e:
            logger.warning(f"[MT5RemoteGatewayAdapter] cancel_order failed for {client_order_id}: {e}")
            return False

    async def close_position(self, ticket: int, lots: Optional[float] = None) -> dict:
        try:
            headers = {"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}
            payload = {"lots": lots} if lots else {}
            session = await self._get_session()
            async with session.post(
                f"{self.gateway_url}/positions/{ticket}/close",
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as resp:
                if resp.status == 200:
                    return await resp.json()
                err_text = await resp.text()
                return {
                    "success": False,
                    "ticket": ticket,
                    "price": 0.0,
                    "pnl": 0.0,
                    "error": f"Gateway error {resp.status}: {err_text}",
                }
        except Exception as e:
            logger.error(f"[MT5RemoteGatewayAdapter] close_position failed for {ticket}: {e}")
            return {"success": False, "ticket": ticket, "price": 0.0, "pnl": 0.0, "error": str(e)}

    async def get_orders(self, symbol: Optional[str] = None) -> List[dict]:
        try:
            headers = {"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}
            params = {"symbol": symbol} if symbol else {}
            session = await self._get_session()
            async with session.get(
                f"{self.gateway_url}/orders",
                headers=headers,
                params=params,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception as e:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_orders failed: {e}")
        return []

    async def get_positions(self) -> List[dict]:
        try:
            headers = {"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}
            session = await self._get_session()
            async with session.get(
                f"{self.gateway_url}/positions",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception as e:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_positions failed: {e}")
        return []

    async def get_open_positions(self, symbol: Optional[str] = None) -> List[dict]:
        positions = await self.get_positions()
        if symbol:
            return [p for p in positions if p.get("symbol", "").upper() == symbol.upper()]
        return positions

    async def get_account_info(self) -> dict:
        try:
            headers = {"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}
            session = await self._get_session()
            async with session.get(
                f"{self.gateway_url}/account",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception as e:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_account_info failed: {e}")
        return {
            "balance": 0.0,
            "equity": 0.0,
            "margin": 0.0,
            "free_margin": 0.0,
            "leverage": 0.0,
            "error": "Gateway unavailable",
        }

    async def get_deal_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> List[dict]:
        _ = as_dicts
        try:
            headers = {"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}
            params: dict[str, Any] = {}
            if ticket is not None:
                params["ticket"] = ticket
            if symbol:
                params["symbol"] = symbol
            if date_from is not None:
                params["date_from"] = date_from.isoformat() if hasattr(date_from, "isoformat") else str(date_from)
            if date_to is not None:
                params["date_to"] = date_to.isoformat() if hasattr(date_to, "isoformat") else str(date_to)
            session = await self._get_session()
            async with session.get(
                f"{self.gateway_url}/deals",
                headers=headers,
                params=params,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return list(data) if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"[MT5RemoteGatewayAdapter] get_deal_history failed: {e}")
        return []
