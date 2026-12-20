"""NYSE trading-day force-close expiry and calendar helpers for EdgeStrategyRunner."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from monika.core.validation.market_calendar import is_nyse_holiday

_NY_TZ = ZoneInfo("America/New_York")


def compute_nyse_trading_day_force_close_utc(opened_utc: datetime, max_hold_trading_days: int) -> datetime:
    """Compute 15:55 America/New_York on the N-th NYSE trading day after ``opened_utc``, in UTC."""
    base_utc = (
        opened_utc.astimezone(timezone.utc)
        if opened_utc.tzinfo is not None
        else opened_utc.replace(tzinfo=timezone.utc)
    )
    cur_date = base_utc.astimezone(_NY_TZ).date()
    target_days = max(1, int(max_hold_trading_days))
    counted = 0
    while counted < target_days:
        cur_date = cur_date + timedelta(days=1)
        if cur_date.weekday() < 5 and not is_nyse_holiday(cur_date):
            counted += 1
    close_ny = datetime(cur_date.year, cur_date.month, cur_date.day, 15, 55, tzinfo=_NY_TZ)
    return close_ny.astimezone(timezone.utc)


def compute_force_close_fire_at_iso(
    *,
    now_utc: datetime,
    max_hold_minutes: float,
    meta: Mapping[str, Any] | None,
) -> str:
    """Resolve ISO UTC timestamp for force_close trigger, using NYSE trading days when configured."""
    raw_td = meta.get("max_hold_trading_days") if isinstance(meta, Mapping) else None
    if raw_td is None and isinstance(meta, Mapping):
        ov = meta.get("trailing_override")
        if isinstance(ov, Mapping):
            raw_td = ov.get("max_hold_trading_days")
    if isinstance(raw_td, (int, float)) and not isinstance(raw_td, bool) and int(raw_td) > 0:
        return compute_nyse_trading_day_force_close_utc(now_utc, int(raw_td)).isoformat()
    return (now_utc + timedelta(minutes=float(max_hold_minutes))).isoformat()


def compute_leg_force_close_iso(now_utc: datetime, leg: Any) -> str:
    """Compute force_close ISO UTC timestamp directly from an EdgeSignal leg."""
    return compute_force_close_fire_at_iso(
        now_utc=now_utc,
        max_hold_minutes=float(getattr(leg, "max_hold_minutes", 0.0) or 0.0),
        meta=getattr(leg, "meta", None),
    )


__all__ = [
    "compute_force_close_fire_at_iso",
    "compute_leg_force_close_iso",
    "compute_nyse_trading_day_force_close_utc",
]
