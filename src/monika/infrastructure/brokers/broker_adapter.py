# ==============================================================================
# File: execution/broker_adapter.py
# ==============================================================================

"""
Broker Adapter Abstraction & Parity Engine (Phase 3).
Provides standardized broker abstraction for 100% research-to-live execution parity.

Adapters:
1. BrokerAdapter (ABC): Formal abstract interface.
2. MT5LiveAdapter: Live and paper trading wrapper around MT5Client.
3. SimulatedBrokerAdapter: High-fidelity simulation engine with spread model,
   ATR slippage, fill latency, margin & balance simulation.
4. MT5RemoteGatewayAdapter: Remote HTTP/REST gateway adapter.
"""

from abc import ABC, abstractmethod
import logging
import os
from typing import Any, Dict, List, Optional

from monika.core.config.settings import resolve_execution_adapter_type
from monika.domain.execution.broker_plugin import OrderRequest, normalize_order_request
from monika.domain.ports import BrokerPort, MarketDataPort
from monika.infrastructure.database.models import Order, OrderStatus

logger = logging.getLogger("TradingAgent.BrokerAdapter")


def _get_pip_size(symbol: str, symbol_info: Any = None) -> float:
    """Determine pip size from broker symbol_info first, then canonical instrument spec (fail closed)."""
    if symbol_info is not None:
        raw_point = getattr(symbol_info, "point", None)
        raw_digits = getattr(symbol_info, "digits", None)
        if isinstance(raw_point, (int, float)) and not isinstance(raw_point, bool) and raw_point > 0:
            if isinstance(raw_digits, int) and not isinstance(raw_digits, bool) and raw_digits in (3, 5):
                return float(raw_point) * 10.0
            return float(raw_point)

    from monika.domain.market.instrument_identity import strip_broker_affixes
    from monika.domain.risk.position_sizing import get_instrument_spec

    clean = strip_broker_affixes(symbol)
    spec = get_instrument_spec(symbol) or get_instrument_spec(clean)
    if spec is None:
        raise ValueError(f"Unknown instrument spec for pip size lookup: {symbol!r}")
    return float(spec.pip_size)


def _get_contract_size(symbol: str, symbol_info: Any = None) -> float:
    """Determine contract lot size from broker symbol_info first, then canonical spec (fail closed)."""
    if symbol_info is not None:
        raw_cs = getattr(symbol_info, "trade_contract_size", None)
        if isinstance(raw_cs, (int, float)) and not isinstance(raw_cs, bool) and raw_cs > 0:
            return float(raw_cs)

    from monika.domain.market.instrument_identity import strip_broker_affixes
    from monika.domain.risk.position_sizing import get_instrument_spec

    clean = strip_broker_affixes(symbol)
    spec = get_instrument_spec(symbol) or get_instrument_spec(clean)
    if spec is None:
        raise ValueError(f"Unknown instrument spec for contract size lookup: {symbol!r}")
    return float(spec.contract_size)


class BrokerAdapter(BrokerPort, MarketDataPort, ABC):
    """
    Abstract base class defining the standardized broker execution interface.
    Guarantees that both live execution and backtest simulation adhere to the
    exact same contracts and state semantics.
    """

    @abstractmethod
    async def get_tick(self, symbol: str) -> dict:
        """Fetch latest tick quote."""
        pass

    async def get_spread(self, symbol: str) -> dict:
        """Standardized spread snapshot derived from tick quote."""
        tick = await self.get_tick(symbol)
        if not tick or tick.get("error"):
            return {
                "symbol": symbol,
                "spread_points": 0.0,
                "spread": 0.0,
                "bid": 0.0,
                "ask": 0.0,
                "spread_cost": 0.0,
            }
        bid = float(tick.get("bid", 0.0))
        ask = float(tick.get("ask", 0.0))
        pip_size = _get_pip_size(symbol)
        diff = max(0.0, ask - bid)
        spread_pts = round(diff / pip_size, 1) if pip_size > 0 else 0.0
        return {
            "symbol": symbol,
            "spread_points": spread_pts,
            "spread": spread_pts,
            "bid": bid,
            "ask": ask,
            "spread_cost": diff,
        }

    async def get_quote(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Fetch current quote for a symbol (delegates to get_tick)."""
        tick = await self.get_tick(symbol)
        return tick if tick else None

    async def get_bars(
        self,
        symbol: str,
        timeframe: str = "H1",
        count: int = 100,
    ) -> Any:
        """Retrieve historical OHLCV price bars."""
        return []

    async def get_order_book(self, symbol: str) -> Dict[str, Any]:
        """Retrieve current order book depth / market liquidity."""
        return {}

    @abstractmethod
    async def submit_order(self, order: Any, **kwargs) -> dict:
        """Submit an order for execution."""
        pass

    @abstractmethod
    async def cancel_order(self, client_order_id: str) -> bool:
        """Cancel a pending/in-flight order."""
        pass

    async def modify_pending_order(
        self,
        ticket_or_id: Any,
        *,
        price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        expiration_utc: Optional[Any] = None,
    ) -> dict:
        """Modify pending order terms on broker adapter (fail-closed default)."""
        return {"success": False, "error": "modify_pending_order not supported by adapter"}

    @abstractmethod
    async def get_orders(self, symbol: Optional[str] = None) -> List[dict]:
        """Return list of all active pending orders."""
        pass

    @abstractmethod
    async def get_positions(self) -> List[dict]:
        """Return list of all open positions."""
        pass

    @abstractmethod
    async def get_account_info(self) -> dict:
        """Return account financial status."""
        pass

    @abstractmethod
    async def close_position(self, ticket: int, lots: Optional[float] = None) -> dict:
        """Close an open position."""
        pass

    async def close_all_positions(self, comment: str = "KillSwitch") -> dict:
        """
        Close all open positions on the broker adapter.
        Default implementation iterates over get_positions and calls close_position.
        """
        positions = await self.get_positions()
        closed_count = 0
        failed_count = 0
        errors = []
        for pos in positions:
            ticket = pos.get("ticket")
            if ticket:
                res = await self.close_position(ticket)
                if res.get("success"):
                    closed_count += 1
                else:
                    failed_count += 1
                    errors.append(res.get("error", f"Ticket {ticket} failed"))
        return {
            "closed": closed_count,
            "failed": failed_count,
            "total": len(positions),
            "errors": errors,
        }

    async def get_open_positions(self, symbol: Optional[str] = None) -> List[dict]:
        """Universal compatibility alias for get_positions with optional symbol filter."""
        positions = await self.get_positions()
        if symbol:
            sym_upper = symbol.upper()
            return [p for p in positions if p.get("symbol", "").upper() == sym_upper]
        return positions

    async def get_current_price(self, symbol: str) -> dict:
        """Universal compatibility alias for get_tick."""
        return await self.get_tick(symbol)

    async def ensure_connected(self) -> bool:
        """Universal compatibility check for broker connection."""
        return True

    async def is_connected(self) -> bool:
        """Universal check whether broker connection is active."""
        return True

    async def get_deal_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> List[dict]:
        """Return executed broker deals filtered by ticket, symbol, and/or time range."""
        return []

    async def get_order_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> List[dict]:
        """Return historical broker orders filtered by ticket, symbol, and/or time range."""
        return []


from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter
from monika.infrastructure.brokers.mt5_remote_gateway_adapter import MT5RemoteGatewayAdapter
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter


def create_broker_adapter_from_settings(settings: Optional[dict[str, Any]]) -> Optional[BrokerAdapter]:
    """
    Canonical factory for instantiating BrokerAdapter based on execution configuration.
    Supports ``remote_gateway`` and ``ibkr`` / ``interactive_brokers``, returning ``None``
    for default MT5 / paper routing handled by ExecutionService.
    """
    if not isinstance(settings, dict):
        return None
    exec_cfg = settings.get("execution", {}) if isinstance(settings, dict) else {}
    adapter_type = resolve_execution_adapter_type(settings, default="live")
    if adapter_type == "remote_gateway":
        gateway_url = (
            exec_cfg.get("remote_gateway_url")
            or exec_cfg.get("gateway_url")
            or os.getenv("EXECUTION_SERVICE_URL")
            or os.getenv("MT5_GATEWAY_URL")
            or "http://127.0.0.1:8080"
        )
        api_token = (
            exec_cfg.get("remote_gateway_token")
            or exec_cfg.get("api_token")
            or os.getenv("EXECUTION_SERVICE_AUTH_TOKEN")
            or os.getenv("MT5_GATEWAY_TOKEN")
        )
        return MT5RemoteGatewayAdapter(gateway_url=gateway_url, api_token=api_token)
    if adapter_type in ("ibkr", "interactive_brokers"):
        from monika.infrastructure.brokers.ibkr_adapter import IBKRBrokerAdapter

        ibkr_cfg = exec_cfg.get("ibkr") or {}
        if not isinstance(ibkr_cfg, dict):
            ibkr_cfg = {}
        env_port = os.getenv("IBKR_PORT", "").strip()
        env_cid = os.getenv("IBKR_CLIENT_ID", "").strip()
        return IBKRBrokerAdapter(
            host=str(ibkr_cfg.get("host") or os.getenv("IBKR_HOST") or "127.0.0.1"),
            port=int(ibkr_cfg.get("port") or (int(env_port) if env_port else 7497)),
            client_id=int(ibkr_cfg.get("client_id") or (int(env_cid) if env_cid else 1)),
            account=str(ibkr_cfg.get("account") or os.getenv("IBKR_ACCOUNT") or ""),
            timeout_seconds=float(ibkr_cfg.get("timeout_seconds", 15.0)),
            fill_wait_timeout_seconds=float(ibkr_cfg.get("fill_wait_timeout_seconds", 10.0)),
            allow_live_ports=bool(ibkr_cfg.get("allow_live_ports", False)),
            require_bracket_sl=bool(ibkr_cfg.get("require_bracket_sl", True)),
            max_active_tickers=int(ibkr_cfg.get("max_active_tickers", 32)),
        )
    return None


__all__ = [
    "BrokerAdapter",
    "MT5LiveAdapter",
    "MT5RemoteGatewayAdapter",
    "Order",
    "OrderRequest",
    "OrderStatus",
    "SimulatedBrokerAdapter",
    "_get_contract_size",
    "_get_pip_size",
    "create_broker_adapter_from_settings",
    "normalize_order_request",
]
