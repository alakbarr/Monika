"""Strict pure-Decimal daily heat reservation & single-trade risk cap checks under account-scoped lock."""

from __future__ import annotations

import logging
import time
from decimal import Decimal, InvalidOperation
from typing import Any

import monika.core.primitives.clock as clock
from monika.core.primitives.async_locks import LoopBoundKeyedLocks
from monika.domain.risk.evaluators.base import get_trading_day_start
from monika.domain.risk.position_sizing import SizingResult

logger = logging.getLogger(__name__)
_DAILY_HEAT_ACCOUNT_LOCKS = LoopBoundKeyedLocks()
DEFAULT_HEAT_RESERVATION_TTL_SECONDS: float = 120.0
# Key: lock_key ("paper"|"live") -> {reservation_id: (day_iso, reserved_pct, expires_mono)}
_HEAT_RESERVATIONS: dict[str, dict[str, tuple[str, Decimal, float]]] = {}


def _to_dec(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation, ValueError, TypeError:
        return None
    return dec if dec.is_finite() else None


def _prune_and_sum_reservations(lock_key: str, day_iso: str, now_mono: float) -> Decimal:
    bucket = _HEAT_RESERVATIONS.get(lock_key)
    if not bucket:
        return Decimal("0")
    expired = [rid for rid, (r_day, _amt, exp) in bucket.items() if r_day != day_iso or exp <= now_mono]
    for rid in expired:
        bucket.pop(rid, None)
    return sum((amt for _r_day, amt, _exp in bucket.values()), Decimal("0"))


def release_daily_heat_reservation(reservation_id: str, *, is_paper: bool) -> None:
    """Release an in-flight daily heat reservation by ID for the given account scope."""
    lock_key = "paper" if is_paper else "live"
    bucket = _HEAT_RESERVATIONS.get(lock_key)
    if bucket:
        bucket.pop(reservation_id, None)


def clear_daily_heat_reservations() -> None:
    """Clear all in-flight daily heat reservations (used for test isolation)."""
    _HEAT_RESERVATIONS.clear()


def check_max_single_trade_risk_pct(risk_percent: object, settings: dict[str, Any] | None) -> tuple[bool, str]:
    """Fail-closed pure-Decimal enforcement of ``trading.risk.max_single_trade_risk_pct``."""
    trading_cfg = (settings.get("trading") or {}) if isinstance(settings, dict) else {}
    risk_cfg = trading_cfg.get("risk") or (settings.get("risk") if isinstance(settings, dict) else {}) or {}
    if not isinstance(risk_cfg, dict) or risk_cfg.get("max_single_trade_risk_pct") is None:
        return True, "max_single_trade_risk_pct_unconfigured"

    raw_cap = risk_cfg.get("max_single_trade_risk_pct")
    cap = _to_dec(raw_cap)
    if cap is None or cap <= Decimal("0"):
        return False, f"Single-trade risk cap invalid or non-positive: {raw_cap!r} (fail-closed)"

    risk_dec = _to_dec(risk_percent)
    if risk_dec is None or risk_dec <= Decimal("0"):
        return False, f"Proposed single-trade risk_percent invalid or non-positive: {risk_percent!r} (fail-closed)"

    if risk_dec > cap:
        return (
            False,
            f"Proposed single-trade risk {risk_dec:.4f}% exceeds max_single_trade_risk_pct cap {cap:.4f}% (fail-closed)",
        )
    return True, f"single_trade_risk={risk_dec:.4f}%/{cap:.4f}%"


async def check_daily_new_entry_heat(
    evaluator: Any,
    session: Any,
    proposed_sizing: SizingResult,
    *,
    simulated_positions: list | None = None,
    is_backtest: bool = False,
    is_paper: bool | None = None,
    reservation_id: str | None = None,
    reservation_ttl_seconds: float = DEFAULT_HEAT_RESERVATION_TTL_SECONDS,
) -> tuple[bool, str]:
    """Enforce strict pure-Decimal daily new-entry heat cap with optional atomic reservation."""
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

    max_daily_heat = _to_dec(raw_cap)
    if max_daily_heat is None:
        return False, f"Daily new-entry heat unverifiable: invalid cap={raw_cap!r} (fail-closed)"
    if max_daily_heat <= Decimal("0"):
        return False, f"Daily new-entry heat unverifiable: non-positive cap={max_daily_heat!r} (fail-closed)"

    raw_proposed = getattr(proposed_sizing, "risk_percent", None)
    proposed_dec = _to_dec(raw_proposed)
    if proposed_dec is None or proposed_dec < Decimal("0"):
        return (
            False,
            f"Daily new-entry heat unverifiable: invalid proposed risk_percent={raw_proposed!r} (fail-closed)",
        )

    repo = evaluator._resolve_risk_provider(session)
    if repo is None or not hasattr(repo, "get_daily_new_entry_heat_pct"):
        return False, "Daily new-entry heat unverifiable: DailyNewEntryHeatPort unavailable (fail-closed)"

    is_paper_mode = evaluator._resolve_is_paper(is_paper)
    now = clock.now()
    today_start = get_trading_day_start(settings, now)
    day_iso = today_start.isoformat()
    lock_key = "paper" if is_paper_mode else "live"

    async with _DAILY_HEAT_ACCOUNT_LOCKS.get(lock_key):
        used_heat = await repo.get_daily_new_entry_heat_pct(
            is_paper=is_paper_mode,
            today_start=today_start,
            session=session,
        )
        used_dec = _to_dec(used_heat)
        if used_dec is None or used_dec < Decimal("0"):
            return (
                False,
                f"Daily new-entry heat unverifiable: repository returned {used_heat!r} (fail-closed)",
            )
        now_mono = time.monotonic()
        reserved_dec = _prune_and_sum_reservations(lock_key, day_iso, now_mono)
        if reservation_id and reservation_id in _HEAT_RESERVATIONS.get(lock_key, {}):
            reserved_dec -= _HEAT_RESERVATIONS[lock_key][reservation_id][1]
        projected = used_dec + reserved_dec + proposed_dec
        if projected > max_daily_heat:
            return (
                False,
                f"Daily new-entry heat would reach {float(projected):.2f}% "
                f"(limit={float(max_daily_heat):.2f}%, used={float(used_dec):.2f}%, "
                f"reserved={float(reserved_dec):.2f}%, proposed={float(proposed_dec):.2f}%)",
            )
        if reservation_id:
            ttl = max(1.0, float(reservation_ttl_seconds))
            _HEAT_RESERVATIONS.setdefault(lock_key, {})[reservation_id] = (day_iso, proposed_dec, now_mono + ttl)
        return True, f"daily_new_entry_heat={float(projected):.2f}%/{float(max_daily_heat):.2f}%"


__all__ = [
    "DEFAULT_HEAT_RESERVATION_TTL_SECONDS",
    "check_daily_new_entry_heat",
    "check_max_single_trade_risk_pct",
    "clear_daily_heat_reservations",
    "release_daily_heat_reservation",
]
