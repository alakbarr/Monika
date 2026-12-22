"""Canonical TimesFM forecast timeframe routing by strategy ID (SSOT in core layer)."""

from __future__ import annotations

from typing import Literal

from monika.core.risk.sleeve_policy import get_sleeve_policy


def resolve_timesfm_timeframe(strategy_id: str | None) -> Literal["D1", "H4", "H1"]:
    """Return the matched TimesFM forecast timeframe for a given strategy ID."""
    pol = get_sleeve_policy(strategy_id)
    if pol is not None and pol.timesfm_tf in ("D1", "H4", "H1"):
        return pol.timesfm_tf
    return "H1"


__all__ = ["resolve_timesfm_timeframe"]
