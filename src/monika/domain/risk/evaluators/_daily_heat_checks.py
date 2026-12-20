"""Strict hard-reject daily new-entry risk heat cap check under account-scoped lock."""

from __future__ import annotations

import logging
import math
from typing import Any

import monika.core.primitives.clock as clock
from monika.core.primitives.async_locks import LoopBoundKeyedLocks
from monika.domain.risk.evaluators.base import get_trading_day_start
from monika.domain.risk.position_sizing import SizingResult

logger = logging.getLogger(__name__)
_DAILY_HEAT_ACCOUNT_LOCKS = LoopBoundKeyedLocks()


async def check_daily_new_entry_heat(
    evaluator: Any,
    session: Any,
    proposed_sizing: SizingResult,
    *,
    simulated_positions: list | None = None,
    is_backtest: bool = False,
    is_paper: bool | None = None,
) -> tuple[bool, str]:
    """Enforce strict hard-reject `daily_new_entry_heat_pct + proposed_risk_pct <= max_daily_new_entry_heat_pct`."""
    if is_backtest or simulated_positions is not None:
        return True, "daily_new_entry_heat_skipped_sim"

    host = evaluator._host()
    settings = evaluator._host_settings()
    risk_cfg = (settings.get("trading") or {}).get("risk") or {}
    raw_cap = getattr(host, "max_daily_new_entry_heat_pct", None)
    if raw_cap is None:
        raw_cap = risk_cfg.get("max_daily_new_entry_heat_pct")
    if raw_cap is None:
        return True, "daily_new_entry_heat_unconfigured"

    try:
        max_daily_heat = float(raw_cap)
    except TypeError, ValueError:
        return False, f"Daily new-entry heat unverifiable: invalid cap={raw_cap!r} (fail-closed)"
    if not math.isfinite(max_daily_heat) or max_daily_heat <= 0.0:
        return False, f"Daily new-entry heat unverifiable: non-positive cap={max_daily_heat!r} (fail-closed)"

    proposed_pct = getattr(proposed_sizing, "risk_percent", None)
    if proposed_pct is None or not math.isfinite(float(proposed_pct)) or float(proposed_pct) < 0.0:
        return (
            False,
            f"Daily new-entry heat unverifiable: invalid proposed risk_percent={proposed_pct!r} (fail-closed)",
        )
    proposed_val = float(proposed_pct)

    repo = evaluator._resolve_risk_provider(session)
    if repo is None or not hasattr(repo, "get_daily_new_entry_heat_pct"):
        return False, "Daily new-entry heat unverifiable: DailyNewEntryHeatPort unavailable (fail-closed)"

    is_paper_mode = is_paper if is_paper is not None else bool(getattr(host, "dry_run", False))
    now = clock.now()
    today_start = get_trading_day_start(settings, now)
    lock_key = "paper" if is_paper_mode else "live"

    async with _DAILY_HEAT_ACCOUNT_LOCKS.get(lock_key):
        used_heat = await repo.get_daily_new_entry_heat_pct(
            is_paper=is_paper_mode,
            today_start=today_start,
            session=session,
        )
        if used_heat is None or not math.isfinite(float(used_heat)) or float(used_heat) < 0.0:
            return (
                False,
                f"Daily new-entry heat unverifiable: repository returned {used_heat!r} (fail-closed)",
            )
        used_val = float(used_heat)
        projected = used_val + proposed_val
        if not math.isfinite(projected):
            return False, "Daily new-entry heat unverifiable: non-finite projected heat (fail-closed)"
        if projected > max_daily_heat + 1e-9:
            return (
                False,
                f"Daily new-entry heat would reach {projected:.2f}% "
                f"(limit={max_daily_heat:.2f}%, used={used_val:.2f}%, proposed={proposed_val:.2f}%)",
            )
        return True, f"daily_new_entry_heat={projected:.2f}%/{max_daily_heat:.2f}%"


__all__ = ["check_daily_new_entry_heat"]
