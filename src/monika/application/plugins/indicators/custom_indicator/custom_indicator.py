"""
Custom Indicator Reference Plugin for Monika.
Demonstrates custom volatility and VWAP indicator calculation without modifying core codebase.
"""

from typing import Any, Dict, Optional

from monika.application.plugins.engine.contract import (
    PluginCategory,
    PluginMetadata,
    PluginOrigin,
    TradingPlugin,
)


def calculate_vwap_deviation(args: Dict[str, Any]) -> Dict[str, Any]:
    """Calculates Volume-Weighted Average Price (VWAP) deviation for a symbol."""
    import math

    symbol = str(args.get("symbol", "EURUSD")).upper()
    current_price = float(args.get("current_price", 1.0850))
    vwap_reference = float(args.get("vwap_reference", 1.0820))
    if (
        not math.isfinite(current_price)
        or not math.isfinite(vwap_reference)
        or vwap_reference <= 0.0
        or current_price <= 0.0
    ):
        return {
            "symbol": symbol,
            "current_price": current_price,
            "vwap_reference": vwap_reference,
            "deviation_pct": 0.0,
            "status": "invalid_input",
        }
    deviation_pct = (current_price - vwap_reference) / vwap_reference * 100.0
    return {
        "symbol": symbol,
        "current_price": current_price,
        "vwap_reference": vwap_reference,
        "deviation_pct": round(deviation_pct, 3),
        "status": "calculated",
    }


class CustomIndicatorPlugin(TradingPlugin):
    """Custom technical indicator plugin for volume and price analysis."""

    metadata = PluginMetadata(
        id="custom_indicator_plugin",
        name="Custom Indicator Plugin",
        version="1.0.0",
        category=PluginCategory.TOOL,
        description="Reference custom technical indicator plugin for volume and price analysis",
        origin=PluginOrigin.LOCAL_DIRECTORY,
    )

    def calculate(self, symbol: str, current_price: float, vwap_reference: float) -> Dict[str, Any]:
        return calculate_vwap_deviation(
            {
                "symbol": symbol,
                "current_price": current_price,
                "vwap_reference": vwap_reference,
            }
        )


def initialize(manager: Optional[Any] = None, config: Optional[Dict[str, Any]] = None, *args, **kwargs) -> None:
    """Plugin startup lifecycle initialization."""
    pass


def post_cycle(cycle_data: Optional[Dict[str, Any]] = None, *args, **kwargs) -> None:
    """Invoked after trading cycle completion."""
    pass
