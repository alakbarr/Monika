"""Execution and sizing domain tool handlers."""

import logging
from typing import Any, Dict, Optional

from monika.domain.ports.tool_trade_intel_runtime_port import ToolTradeIntelRuntimePort

logger = logging.getLogger("TradingAgent.ExecutionHandlers")


def _runtime() -> ToolTradeIntelRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_trade_intel_runtime_port", ToolTradeIntelRuntimePort)


class ExecutionToolHandlers:
    """Handlers for execution proposals, spread inspection, and deterministic position sizing."""

    def __init__(self, settings: Optional[dict] = None, mt5_client: Optional[Any] = None):
        self.settings = settings or {}
        self.mt5_client = mt5_client

    async def calculate_position_size(
        self,
        symbol: str = "",
        entry_price: float = 0.0,
        stop_loss: float = 0.0,
        risk_pct: float = 1.0,
        session: Optional[Any] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """
        Deterministic position sizing implementation.
        Computes exact lot size based on account balance and risk formula.
        """
        import math

        clean_sym = str(symbol or "").strip().upper().replace("/", "")
        if not clean_sym:
            return {
                "status": "error",
                "error": "CALCULATION_REJECTED: Required 'symbol' parameter is missing (Fail-Closed).",
                "lots": 0.0,
                "risk_amount": 0.0,
                "units": 0,
            }
        if (
            not math.isfinite(float(entry_price))
            or float(entry_price) <= 0
            or not math.isfinite(float(stop_loss))
            or float(stop_loss) <= 0
            or not math.isfinite(float(risk_pct))
            or float(risk_pct) <= 0
        ):
            return {
                "status": "error",
                "error": (
                    "CALCULATION_REJECTED: entry_price, stop_loss, and risk_pct must all be strictly "
                    "positive finite numbers (Fail-Closed)."
                ),
                "lots": 0.0,
                "risk_amount": 0.0,
                "units": 0,
            }
        from monika.application.bootstrap import resolve_shared_position_sizer
        from monika.domain.risk.position_sizing import calculate_lot_size

        mt5 = kwargs.pop("mt5_client", None) or self.mt5_client
        if mt5 is None and self.settings:
            try:
                mt5 = _runtime().get_broker_client(self.settings)
            except Exception:
                mt5 = None
        if "position_sizer" not in kwargs:
            kwargs["position_sizer"] = resolve_shared_position_sizer(settings=self.settings, mt5_client=mt5)

        return await calculate_lot_size(
            symbol=clean_sym,
            entry_price=entry_price,
            stop_loss=stop_loss,
            risk_pct=risk_pct,
            session=session,
            settings=self.settings,
            mt5_client=mt5,
            **kwargs,
        )

    async def get_spread_snapshot(
        self, symbol: Optional[str] = None, session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        if kwargs.get("symbols") or (session and not kwargs.get("mock_only")):
            from monika.application.analysis.tools.handlers.market_data_tools import handle_get_spread_snapshot

            return await handle_get_spread_snapshot(
                {"symbol": symbol, **kwargs}, session=session, settings=self.settings
            )
        client: Any = self.mt5_client if self.mt5_client is not None else _runtime().get_broker_client(self.settings)
        if client:
            return await client.get_spread(symbol=symbol or "EURUSD")
        return {
            "status": "error",
            "symbol": symbol or "EURUSD",
            "error": "SPREAD_UNAVAILABLE: MT5 client is not connected. Spread cannot be verified (Fail-Closed).",
        }

    async def calculate_margin(
        self, symbol: str, lot_size: float, action: str = "buy", price: Optional[float] = None, **kwargs
    ) -> Dict[str, Any]:
        """Calculates margin requirement for a given volume and instrument."""
        client: Any = self.mt5_client if self.mt5_client is not None else _runtime().get_broker_client(self.settings)
        if hasattr(client, "calc_margin"):
            import inspect

            res = client.calc_margin(symbol=symbol, lot=lot_size, action=action, price=price)
            if inspect.iscoroutine(res):
                res = await res
            return res
        return {
            "status": "error",
            "symbol": symbol,
            "lot": lot_size,
            "error": "MARGIN_CALCULATION_UNAVAILABLE: MT5 client does not support calc_margin (Fail-Closed).",
        }
