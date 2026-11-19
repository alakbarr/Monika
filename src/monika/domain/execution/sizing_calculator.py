# ==============================================================================
# File: execution/service/sizing_calculator.py
# ==============================================================================

"""
Sizing calculation, slippage calculation, and price drift validation helpers.
"""

import logging
import math
from typing import Optional, Tuple

logger = logging.getLogger("TradingAgent.ExecutionService.SizingCalculator")


class SizingCalculator:
    """Helper for sizing validations, pip values, and price drift checks."""

    @staticmethod
    def validate_price_drift(
        current_market_price: float,
        reference_price: float,
        max_drift_pct: float = 1.0,
    ) -> Tuple[bool, float]:
        """
        Validates if current market price has drifted beyond max_drift_pct
        from reference_price (price_at_analysis).
        Returns (is_valid, drift_percentage).
        """
        if (
            reference_price <= 0
            or current_market_price <= 0
            or math.isnan(reference_price)
            or math.isnan(current_market_price)
            or math.isinf(reference_price)
            or math.isinf(current_market_price)
        ):
            return False, float("inf")

        drift_pct = abs(current_market_price - reference_price) / reference_price * 100.0
        is_valid = drift_pct <= max_drift_pct
        return is_valid, drift_pct

    @staticmethod
    def compute_slippage_pips(
        expected_price: float,
        executed_price: float,
        pip_size: Optional[float] = None,
        point_size: Optional[float] = None,
        symbol: Optional[str] = None,
    ) -> float:
        """Computes slippage in pips between expected entry and filled price."""
        try:
            exp_f = float(expected_price)
            exec_f = float(executed_price)
        except TypeError, ValueError:
            raise ValueError(
                f"Cannot compute slippage: expected_price and executed_price must be numeric "
                f"(got expected={expected_price!r}, executed={executed_price!r})"
            ) from None
        if not (math.isfinite(exp_f) and exp_f > 0 and math.isfinite(exec_f) and exec_f > 0):
            raise ValueError(
                f"Cannot compute slippage: expected_price and executed_price must be finite and > 0 "
                f"(got expected={expected_price!r}, executed={executed_price!r})"
            )
        sz = pip_size
        if sz is None and symbol:
            try:
                from monika.domain.market.instrument_identity import resolve_instrument_identity

                sz = resolve_instrument_identity(symbol).pip_size
            except KeyError, ValueError, RuntimeError:
                sz = None
        if sz is None and point_size is not None:
            sz = point_size
        if sz is None or not math.isfinite(float(sz)) or float(sz) <= 0:
            raise ValueError(
                f"Cannot compute slippage: valid finite pip_size, point_size, or symbol is required "
                f"(got pip_size={pip_size}, point_size={point_size}, symbol={symbol})"
            )
        diff = abs(exec_f - exp_f)
        return round(diff / float(sz), 2)
