# ==============================================================================
# File: execution/service/sizing_calculator.py
# ==============================================================================

"""
Sizing calculation, slippage calculation, and price drift validation helpers.
"""

import logging
import math
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Optional, Tuple

logger = logging.getLogger("TradingAgent.ExecutionService.SizingCalculator")


class SizingCalculator:
    """Helper for sizing validations, pip values, and price drift checks."""

    @staticmethod
    def _to_finite_decimal(value: float | int | str | Decimal, label: str) -> Decimal:
        try:
            if isinstance(value, bool):
                raise ValueError(f"{label} cannot be bool")
            d = value if isinstance(value, Decimal) else Decimal(str(value))
            if not d.is_finite():
                raise ValueError(f"{label} must be finite")
            return d
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid {label}={value!r}: {exc}") from None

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
        try:
            curr_d = SizingCalculator._to_finite_decimal(current_market_price, "current_market_price")
            ref_d = SizingCalculator._to_finite_decimal(reference_price, "reference_price")
            limit_d = SizingCalculator._to_finite_decimal(max_drift_pct, "max_drift_pct")
        except ValueError:
            return False, float("inf")

        if ref_d <= Decimal("0") or curr_d <= Decimal("0") or limit_d < Decimal("0"):
            return False, float("inf")

        drift_d = (abs(curr_d - ref_d) / ref_d) * Decimal("100")
        is_valid = drift_d <= limit_d
        return is_valid, float(drift_d)

    @staticmethod
    def compute_slippage_pips(
        expected_price: float,
        executed_price: float,
        pip_size: Optional[float] = None,
        point_size: Optional[float] = None,
        symbol: Optional[str] = None,
    ) -> float:
        """Computes slippage in pips between expected entry and filled price using Decimal ROUND_DOWN."""
        try:
            exp_d = SizingCalculator._to_finite_decimal(expected_price, "expected_price")
            exec_d = SizingCalculator._to_finite_decimal(executed_price, "executed_price")
        except ValueError:
            raise ValueError(
                f"Cannot compute slippage: expected_price and executed_price must be finite and numeric "
                f"(got expected={expected_price!r}, executed={executed_price!r})"
            ) from None
        if exp_d <= Decimal("0") or exec_d <= Decimal("0"):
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
        if sz is None or isinstance(sz, bool) or not math.isfinite(float(sz)) or float(sz) <= 0:
            raise ValueError(
                f"Cannot compute slippage: valid finite pip_size, point_size, or symbol is required "
                f"(got pip_size={pip_size}, point_size={point_size}, symbol={symbol})"
            )
        sz_d = Decimal(str(sz))
        pips_d = (abs(exec_d - exp_d) / sz_d).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        return float(pips_d)
