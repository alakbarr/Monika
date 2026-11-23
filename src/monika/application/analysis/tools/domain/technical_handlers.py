"""Technical domain tool handlers (OHLCV, Indicators, SMC, Fibonacci, ATR)."""

import logging
from typing import Any, Dict, Optional

from monika.domain.ports.tool_market_runtime_port import ToolMarketRuntimePort
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

logger = logging.getLogger("TradingAgent.TechnicalHandlers")


def _market_store() -> ToolMarketStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_market_store", ToolMarketStorePort)


def _runtime_port() -> ToolMarketRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_market_runtime_port", ToolMarketRuntimePort)


class TechnicalToolHandlers:
    """Handlers for technical price action, indicators, and market structure."""

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}

    async def get_market_quote(self, symbol: str, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.market_data_tools import handle_get_market_quote

        return await handle_get_market_quote({"symbol": symbol, **kwargs}, session=session, settings=self.settings)

    async def get_price_history(
        self, symbol: str, timeframe: str = "H4", count: int = 100, session: Optional[Any] = None, **kwargs
    ) -> Any:
        effective_count = kwargs.get("limit") or count
        client: Any = kwargs.get("mt5_client") or _runtime_port().get_broker_client(self.settings)
        if client and hasattr(client, "get_rates"):
            import inspect

            res = client.get_rates(symbol=symbol, timeframe=timeframe, count=effective_count)
            if inspect.iscoroutine(res):
                return await res
            return res

        from monika.application.analysis.tools.handlers.market_data_tools import handle_get_price_history

        return await handle_get_price_history(
            {"symbol": symbol, "timeframe": timeframe, "count": effective_count, **kwargs},
            session=session,
            settings=self.settings,
        )

    async def get_technical_indicators(
        self, symbol: str, timeframe: str = "H4", session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.market_data_tools import handle_get_technical_indicators

        return await handle_get_technical_indicators(
            {"symbol": symbol, "timeframe": timeframe, **kwargs}, session=session, settings=self.settings
        )

    async def get_atr(
        self, symbol: str, timeframe: str = "H4", period: int = 14, session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        if session:
            from monika.application.services.technical_indicator_service import TechnicalIndicatorService

            calc = TechnicalIndicatorService(session, self.settings)
            snapshot = await calc.get_snapshot(symbol, timeframe)
            atr_val = None
            if snapshot:
                target_key = f"ATR_{period}"
                atr_dict = snapshot.get(target_key) or snapshot.get("ATR") or {}
                atr_val = atr_dict.get("value") if isinstance(atr_dict, dict) else None
                if atr_val is None and isinstance(atr_dict, dict):
                    atr_val = atr_dict.get("atr")
            return {"symbol": symbol, "timeframe": timeframe, "period": period, "atr": atr_val}
        return {"symbol": symbol, "timeframe": timeframe, "period": period, "status": "no_session"}

    async def get_smc_zones(
        self, symbol: str, timeframe: str = "H4", session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        if session:
            from monika.core.primitives import clock

            now_dt = clock.now()
            include_mitigated = kwargs.get("include_mitigated", False)
            store = _market_store()

            sr_rows: Any = await store.list_sr_zones(
                symbol=symbol,
                timeframe=timeframe,
                as_of=now_dt,
                limit=10,
                tx=session,
            )
            ob_rows: Any = await store.list_order_blocks(
                symbol=symbol,
                timeframe=timeframe,
                as_of=now_dt,
                unmitigated_only=not include_mitigated,
                limit=10,
                tx=session,
            )
            fvg_rows: Any = await store.list_fvg_zones(
                symbol=symbol,
                timeframe=timeframe,
                as_of=now_dt,
                unfilled_only=not include_mitigated,
                order_desc=True,
                limit=10,
                tx=session,
            )

            formatted_fvg = [
                {
                    "gap_high": r.gap_high,
                    "gap_low": r.gap_low,
                    "direction": r.direction,
                    "filled": bool(r.filled_at and r.filled_at <= now_dt),
                }
                for r in fvg_rows
            ]
            return {
                "symbol": symbol,
                "timeframe": timeframe,
                "sr_zones": [
                    {"price_high": r.price_high, "price_low": r.price_low, "strength": getattr(r, "strength", 1.0)}
                    for r in sr_rows
                ],
                "order_blocks": [
                    {
                        "price_high": r.price_high,
                        "price_low": r.price_low,
                        "direction": r.direction,
                        "mitigated": bool(r.mitigated_at and r.mitigated_at <= now_dt),
                    }
                    for r in ob_rows
                ],
                "fvg_zones": formatted_fvg,
                "fair_value_gaps": formatted_fvg,
                "total_order_blocks": len(ob_rows),
                "total_fvg_zones": len(fvg_rows),
            }
        return {"symbol": symbol, "timeframe": timeframe, "status": "no_session"}

    async def get_structure_breaks(
        self, symbol: str, timeframe: str = "H4", session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        if session:
            breaks: Any = await _market_store().list_structure_breaks(
                symbol=symbol,
                timeframe=timeframe,
                limit=5,
                tx=session,
            )
            return {
                "symbol": symbol,
                "timeframe": timeframe,
                "breaks": [
                    {
                        "type": b.type,
                        "direction": getattr(b, "direction", None),
                        "price": getattr(b, "price", getattr(b, "broken_price", None)),
                        "broken_price": getattr(b, "price", getattr(b, "broken_price", None)),
                        "formed_at": b.formed_at.isoformat() if hasattr(b.formed_at, "isoformat") else str(b.formed_at),
                    }
                    for b in breaks
                ],
            }
        return {"symbol": symbol, "timeframe": timeframe, "status": "no_session"}

    async def get_fibonacci_levels(
        self, symbol: str, timeframe: str = "H4", session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.market_data_tools import handle_get_fibonacci_levels

        return await handle_get_fibonacci_levels(
            {"symbol": symbol, "timeframe": timeframe, **kwargs}, session=session, settings=self.settings
        )

    async def get_daily_range_context(self, symbol: str, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.market_data_tools import handle_get_daily_range_context

        return await handle_get_daily_range_context(
            {"symbol": symbol, **kwargs}, session=session, settings=self.settings
        )

    async def get_optimal_intraday_levels(
        self,
        symbol: str,
        direction: str = "buy",
        entry_price: float = 0.0,
        session: Optional[Any] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.market_data_tools import handle_get_optimal_intraday_levels

        return await handle_get_optimal_intraday_levels(
            {"symbol": symbol, "direction": direction, "entry_price": entry_price, **kwargs},
            session=session,
            settings=self.settings,
        )

    async def get_pivot_points(
        self,
        symbol: str,
        method: str = "classic",
        timeframe: str = "D1",
        session: Optional[Any] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.market_data_tools import handle_get_pivot_points

        return await handle_get_pivot_points(
            {"symbol": symbol, "method": method, "timeframe": timeframe, **kwargs},
            session=session,
            settings=self.settings,
        )

    async def get_ichimoku(
        self, symbol: str, timeframe: str = "H4", session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.market_data_tools import handle_get_ichimoku

        return await handle_get_ichimoku(
            {"symbol": symbol, "timeframe": timeframe, **kwargs}, session=session, settings=self.settings
        )

    async def scan_chart_patterns(
        self, symbol: str, timeframe: str = "H4", order: int = 5, session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.market_data_tools import handle_scan_chart_patterns

        return await handle_scan_chart_patterns(
            {"symbol": symbol, "timeframe": timeframe, "order": order, **kwargs},
            session=session,
            settings=self.settings,
        )

    async def get_seasonality(
        self, symbol: str, type: str = "all", session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.market_data_tools import handle_get_seasonality

        return await handle_get_seasonality(
            {"symbol": symbol, "type": type, **kwargs}, session=session, settings=self.settings
        )

    async def get_divergences(
        self, symbol: str, timeframes: Optional[list] = None, session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.market_data_tools import handle_get_divergences

        return await handle_get_divergences(
            {"symbol": symbol, "timeframes": timeframes or ["H1", "H4"], **kwargs},
            session=session,
            settings=self.settings,
        )
