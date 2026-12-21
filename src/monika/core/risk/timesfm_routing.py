"""Canonical TimesFM forecast timeframe routing by strategy ID (SSOT in core layer)."""

from __future__ import annotations

from typing import Literal

_D1_TIMESFM_STRATEGIES: frozenset[str] = frozenset(
    {
        "connors_rsi2_equity",
        "index_ibs_pullback",
        "equity_intraday_gap_fade",
        "equity_gap_fade_bear_short",
        "fx_yield_carry_jpy",
        "crypto_asymmetric_trend",
    }
)
_H4_TIMESFM_STRATEGIES: frozenset[str] = frozenset(
    {
        "metals_donchian_trend",
        "crypto_donchian_h4",
    }
)


def resolve_timesfm_timeframe(strategy_id: str | None) -> Literal["D1", "H4", "H1"]:
    """Return the matched TimesFM forecast timeframe for a given strategy ID."""
    sid = str(strategy_id or "").strip().lower()
    if sid in _D1_TIMESFM_STRATEGIES:
        return "D1"
    if sid in _H4_TIMESFM_STRATEGIES:
        return "H4"
    return "H1"


__all__ = ["resolve_timesfm_timeframe"]
