"""Custom exit mode helpers for ClientOrderEmulator (extracted to respect LOC ceilings)."""

from __future__ import annotations

from collections.abc import Callable
import math
from typing import Any, Mapping

from monika.core.risk.trailing_math import (
    FIXED_HORIZON_MODE,
    LONDON_GOLD_INTRADAY_MODE,
    compute_r_ratchet_stop,
)

_EMULATOR_SKIP_GENERIC_MODES: frozenset[str] = frozenset(
    {
        "equity_sma5_d1",
        "equity_intraday_eod",
        "metals_h4_ema20_trail",
        FIXED_HORIZON_MODE,
        LONDON_GOLD_INTRADAY_MODE,
    }
)


def is_emulator_custom_skip_mode(custom_mode: Any) -> bool:
    """Return True when generic ATR / partial-TP1 trailing in ClientOrderEmulator must be skipped."""
    if not isinstance(custom_mode, str):
        return False
    return custom_mode.strip().lower() in _EMULATOR_SKIP_GENERIC_MODES


def resolve_r_trailing_initial_sl(meta: Mapping[str, Any]) -> float | None:
    """Extract validated finite initial_sl from position metadata; fail closed (None) if absent."""
    raw = meta.get("initial_sl")
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        val = float(raw)
    except ValueError, TypeError:
        return None
    if not math.isfinite(val) or val <= 0.0:
        return None
    return val


def evaluate_r_trailing_stop(
    *,
    meta: Mapping[str, Any],
    direction: str,
    entry: float,
    current_sl: float,
    current_price: float,
    override_cfg: dict[str, Any],
    ratchet_fn: Callable[..., tuple[float | None, str]] | None = None,
) -> tuple[float | None, str]:
    """Compute fail-closed R-multiple ratchet stop for ClientOrderEmulator."""
    initial_sl = resolve_r_trailing_initial_sl(meta)
    if initial_sl is None:
        return None, ""
    fn = ratchet_fn if ratchet_fn is not None else compute_r_ratchet_stop
    return fn(
        direction=direction,
        entry_price=entry,
        initial_sl=initial_sl,
        current_sl=current_sl,
        favorable_price=current_price,
        override_cfg=override_cfg,
    )


__all__ = [
    "evaluate_r_trailing_stop",
    "is_emulator_custom_skip_mode",
    "resolve_r_trailing_initial_sl",
]
