"""Pure market-session and exchange holiday calendar helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

_NY_TZ = ZoneInfo("America/New_York")


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm for Easter Sunday."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed_date(d: date) -> date:
    """Shift Sat->Fri and Sun->Mon for US federal/NYSE fixed-date holidays."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _nth_weekday(year: int, month: int, weekday: int, nth: int) -> date:
    """Return the nth (1-based) weekday (0=Mon..6=Sun) of given month/year."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (nth - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Return the last given weekday (0=Mon..6=Sun) of given month/year."""
    next_month = date(year + (month == 12), (month % 12) + 1, 1)
    last_day = next_month - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def is_nyse_holiday(d: date) -> bool:
    """Check standard annual NYSE full-day market holidays."""
    y = d.year
    holidays = {
        _observed_date(date(y, 1, 1)),  # New Year's Day
        _observed_date(date(y + 1, 1, 1)),  # Dec 31 observed next-year New Year
        _nth_weekday(y, 1, 0, 3),  # MLK Jr. Day
        _nth_weekday(y, 2, 0, 3),  # Presidents' Day
        _easter_sunday(y) - timedelta(days=2),  # Good Friday
        _last_weekday(y, 5, 0),  # Memorial Day
        _observed_date(date(y, 6, 19)),  # Juneteenth
        _observed_date(date(y, 7, 4)),  # Independence Day
        _nth_weekday(y, 9, 0, 1),  # Labor Day
        _nth_weekday(y, 11, 3, 4),  # Thanksgiving
        _observed_date(date(y, 12, 25)),  # Christmas Day
    }
    return d in holidays


_is_nyse_holiday = is_nyse_holiday


def is_equity_market_closed(dt: datetime) -> bool:
    """
    Cek apakah sesi reguler saham AS (NYSE/NASDAQ: 09:30 - 16:00 America/New_York) sedang tutup,
    termasuk akhir pekan, pra-pasar, pasca-pasar, dan hari libur NYSE.
    """
    utc_dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    et_dt = utc_dt.astimezone(_NY_TZ)
    if et_dt.weekday() >= 5 or _is_nyse_holiday(et_dt.date()):
        return True
    mins = et_dt.hour * 60 + et_dt.minute
    return mins < (9 * 60 + 30) or mins >= (16 * 60)


def _to_utc(dt: datetime) -> datetime:
    """Normalize naive or tz-aware datetime to UTC."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def is_forex_market_closed(dt: datetime) -> bool:
    """
    Cek apakah pasar Forex/Komoditas sedang tutup (Weekend).
    Tutup: Jumat 22:00 UTC sampai Minggu 22:00 UTC.
    """
    utc_dt = _to_utc(dt)
    weekday = utc_dt.weekday()
    hour = utc_dt.hour
    return (weekday == 5) or (weekday == 6 and hour < 22) or (weekday == 4 and hour >= 22)


def is_market_reopen_window(dt: datetime) -> bool:
    """
    Jendela pembukaan kembali pasar Forex (Minggu 22:00 UTC - Senin 04:00 UTC).
    Pada jendela ini, bar penutupan Jumat masih menjadi referensi utama sampai bar baru lengkap.
    """
    utc_dt = _to_utc(dt)
    weekday = utc_dt.weekday()
    hour = utc_dt.hour
    return (weekday == 6 and hour >= 22) or (weekday == 0 and hour < 4)


# Cash-hours regional index schedules in UTC: symbol -> tuple of (open_hour_inclusive, close_hour_exclusive)
_REGIONAL_INDEX_OPEN_WINDOWS_UTC: dict[str, tuple[tuple[int, int], ...]] = {
    "EU50": ((7, 21),),
    "FR40": ((7, 21),),
    "HK50": ((1, 4), (5, 17)),
}


def is_regional_index_market_closed(symbol: str, dt: datetime) -> bool:
    """Return True when a cash-hours regional index CFD (EU50, FR40, HK50) is outside its active session."""
    windows = _REGIONAL_INDEX_OPEN_WINDOWS_UTC.get(symbol.strip().upper())
    if windows is None:
        return False
    utc_dt = _to_utc(dt)
    if utc_dt.weekday() >= 5:
        return True
    hour = utc_dt.hour
    return not any(start <= hour < end for start, end in windows)


__all__ = [
    "_easter_sunday",
    "_is_nyse_holiday",
    "_last_weekday",
    "_nth_weekday",
    "_observed_date",
    "is_equity_market_closed",
    "is_forex_market_closed",
    "is_market_reopen_window",
    "is_nyse_holiday",
    "is_regional_index_market_closed",
]
