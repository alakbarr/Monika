"""Unified compounded paper equity calculation (SSOT for RiskRepository & CPPI Governor)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, InvalidOperation, localcontext
import math

_ZERO = Decimal("0")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")


def compute_compounded_paper_equity(
    initial_balance: Decimal | float | int,
    closed_pnl_pcts: Sequence[float | Decimal | None],
) -> Decimal:
    """Compute compounded paper equity from ordered closed trade `pnl_pct` values (fail-closed)."""
    with localcontext() as ctx:
        ctx.prec = 28
        try:
            equity = initial_balance if isinstance(initial_balance, Decimal) else Decimal(str(initial_balance))
        except InvalidOperation, ValueError:
            return _ZERO
        if not equity.is_finite() or equity <= _ZERO:
            return _ZERO

        for raw_pct in closed_pnl_pcts:
            if raw_pct is None:
                continue
            if isinstance(raw_pct, bool):
                continue
            if isinstance(raw_pct, float) and not math.isfinite(raw_pct):
                continue
            try:
                pct_dec = raw_pct if isinstance(raw_pct, Decimal) else Decimal(str(raw_pct))
            except InvalidOperation, ValueError:
                continue
            if not pct_dec.is_finite():
                continue
            factor = _ONE + (pct_dec / _HUNDRED)
            if factor <= _ZERO:
                return _ZERO
            equity = equity * factor
        return equity


__all__ = ["compute_compounded_paper_equity"]
