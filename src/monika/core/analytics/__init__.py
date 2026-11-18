"""
Pure domain-agnostic analytics primitives and pricing helpers.
"""

from monika.core.analytics.trade_metrics import (
    binomial_confidence_interval,
    compute_closed_trade_metrics,
    is_trade_win,
)

__all__ = [
    "is_trade_win",
    "compute_closed_trade_metrics",
    "binomial_confidence_interval",
]
