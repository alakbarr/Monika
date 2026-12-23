"""Pure slot, weekend-crypto, subset-filter, and tick-timestamp helpers for MarketDataScheduler."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import math
from typing import Optional
from zoneinfo import ZoneInfo

from monika.application.validation.data_validator import _is_nyse_holiday, is_crypto_symbol

WEEKEND_CRYPTO_SYMBOLS: frozenset[str] = frozenset({"BTCUSD", "ETHUSD", "SOLUSD"})
_NY_TZ = ZoneInfo("America/New_York")
_MAX_TICK_AGE_SECONDS = 259200.0


def is_weekend_crypto_symbol(symbol: str) -> bool:
    """Return True for 24/7 crypto symbols exempted from weekend market-closed skips."""
    clean = str(symbol or "").strip().upper()
    if not clean:
        return False
    return clean in WEEKEND_CRYPTO_SYMBOLS or bool(is_crypto_symbol(clean))


def quant_d1_sync_slot(now_utc: datetime) -> Optional[tuple[str, str]]:
    """Return NYSE D1 ingestion window ('premarket', 'open_bar', 'post_close') or None."""
    et_dt = now_utc.astimezone(_NY_TZ)
    if et_dt.weekday() >= 5 or _is_nyse_holiday(et_dt.date()):
        return None
    mins = et_dt.hour * 60 + et_dt.minute
    day_str = et_dt.date().isoformat()
    if (8 * 60 + 30) <= mins <= (9 * 60 + 29):
        return (day_str, "premarket")
    if (9 * 60 + 30) <= mins <= (9 * 60 + 50):
        return (day_str, "open_bar")
    if mins >= (16 * 60 + 5):
        return (day_str, "post_close")
    return None


def dedupe_symbol_subset(
    active_universe: Sequence[str],
    requested_symbols: Optional[Sequence[str]],
) -> list[str]:
    """Return deduplicated target symbols, filtered to `requested_symbols` when provided."""
    source = requested_symbols if requested_symbols is not None else active_universe
    seen: set[str] = set()
    out: list[str] = []
    for raw in source:
        clean = str(raw or "").strip()
        up = clean.upper()
        if clean and up not in seen:
            seen.add(up)
            out.append(clean)
    return out


def compute_weekend_sync_targets(
    target_symbols: Sequence[str],
    *,
    is_cold_boot: bool,
    db_last_timestamps: dict[tuple[str, str], datetime],
    now_utc: datetime,
) -> tuple[list[str], list[str], list[str]]:
    """Partition weekend targets into (combined, crypto_symbols, stale_non_crypto)."""
    crypto_symbols = [s for s in target_symbols if is_weekend_crypto_symbol(s)]
    stale_non_crypto: list[str] = []
    if is_cold_boot and db_last_timestamps:
        days_since_fri = (now_utc.weekday() - 4) % 7
        fri_close_utc = (now_utc - timedelta(days=days_since_fri)).replace(hour=20, minute=0, second=0, microsecond=0)
        for s in target_symbols:
            if is_weekend_crypto_symbol(s):
                continue
            s_ts = db_last_timestamps.get((s.upper(), "M15")) or db_last_timestamps.get((s.upper(), "H1"))
            if s_ts is None:
                stale_non_crypto.append(s)
            else:
                s_utc = s_ts.replace(tzinfo=timezone.utc) if s_ts.tzinfo is None else s_ts.astimezone(timezone.utc)
                if s_utc < fri_close_utc:
                    stale_non_crypto.append(s)
    combined = list(dict.fromkeys([*crypto_symbols, *stale_non_crypto]))
    return combined, crypto_symbols, stale_non_crypto


def parse_tick_timestamp(raw_time: object, now_utc: datetime) -> tuple[Optional[datetime], bool]:
    """Parse broker tick timestamp to UTC datetime and flag ticks older than 72h as stale."""
    quote_dt: Optional[datetime] = None
    if isinstance(raw_time, datetime):
        quote_dt = (
            raw_time.replace(tzinfo=timezone.utc) if raw_time.tzinfo is None else raw_time.astimezone(timezone.utc)
        )
    elif (
        isinstance(raw_time, (int, float))
        and not isinstance(raw_time, bool)
        and math.isfinite(float(raw_time))
        and float(raw_time) > 0.0
    ):
        quote_dt = datetime.fromtimestamp(float(raw_time), tz=timezone.utc)
    is_stale = quote_dt is not None and (now_utc - quote_dt).total_seconds() > _MAX_TICK_AGE_SECONDS
    return quote_dt, is_stale


def supports_counts_by_pair(fetch_fn: object) -> bool:
    """Return True if `fetch_fn` accepts `counts_by_pair` or `**kwargs`."""
    import inspect

    if not callable(fetch_fn):
        return False
    try:
        sig = inspect.signature(fetch_fn)
    except ValueError, TypeError:
        return False
    return "counts_by_pair" in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def compute_backoff_minutes(streak: int) -> int:
    """Return exponential backoff duration in minutes for repeated empty OHLCV fetches."""
    if streak <= 1:
        return 3
    if streak == 2:
        return 15
    return 60


__all__ = [
    "WEEKEND_CRYPTO_SYMBOLS",
    "compute_backoff_minutes",
    "compute_weekend_sync_targets",
    "dedupe_symbol_subset",
    "is_weekend_crypto_symbol",
    "parse_tick_timestamp",
    "quant_d1_sync_slot",
    "supports_counts_by_pair",
]
