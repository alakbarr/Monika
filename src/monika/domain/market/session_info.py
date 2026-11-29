"""Market session tracking and timing rules utility with DST and weekend awareness."""

from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import monika.core.primitives.clock as clock

TOKYO_TZ = ZoneInfo("Asia/Tokyo")
LONDON_TZ = ZoneInfo("Europe/London")
NY_TZ = ZoneInfo("America/New_York")
SYDNEY_TZ = ZoneInfo("Australia/Sydney")

ASIA_SESSION_SYMBOLS: frozenset[str] = frozenset(
    {
        "USDJPY",
        "AUDUSD",
        "NZDUSD",
        "AUDJPY",
        "GBPJPY",
        "EURJPY",
        "CADJPY",
        "CHFJPY",
        "NZDJPY",
        "JP225",
        "AU200",
        "HK50",
        "BTCUSD",
        "ETHUSD",
    }
)
METALS_SESSION_SYMBOLS: frozenset[str] = frozenset({"XAUUSD", "XAGUSD", "XAUEUR", "XAUGBP", "XAGEUR"})


def is_symbol_eligible_outside_active_hours(symbol: str, hour_utc: int) -> bool:
    """Return True if a symbol may be analyzed/executed outside primary London/NY active hours on weekdays."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return False
    is_asian_session = 0 <= hour_utc < 9
    if sym in METALS_SESSION_SYMBOLS:
        return True
    return sym in ASIA_SESSION_SYMBOLS and (is_asian_session or "BTC" in sym or "ETH" in sym)


def get_trading_day_start(settings: dict[str, Any] | None, now: datetime | None = None) -> datetime:
    """Compute trading day start from broker rollover (17:00 America/New_York DST-aware by default)."""
    if now is None:
        now = clock.now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    risk_cfg = (settings or {}).get("trading", {}).get("risk", {})
    rollover_hour_cfg = risk_cfg.get("daily_rollover_utc_hour")

    if rollover_hour_cfg is not None and int(rollover_hour_cfg) == 0:
        return now.replace(hour=0, minute=0, second=0, microsecond=0)

    broker_tz_name = risk_cfg.get("broker_timezone", "America/New_York")
    broker_rollover_hour = int(risk_cfg.get("broker_rollover_hour", 17))

    try:
        tz = ZoneInfo(broker_tz_name)
        now_tz = now.astimezone(tz)
        if now_tz.hour >= broker_rollover_hour:
            tz_start = now_tz.replace(hour=broker_rollover_hour, minute=0, second=0, microsecond=0)
        else:
            tz_start = (now_tz - timedelta(days=1)).replace(
                hour=broker_rollover_hour, minute=0, second=0, microsecond=0
            )
        return tz_start.astimezone(UTC)
    except Exception:
        rollover_hour = int(rollover_hour_cfg if rollover_hour_cfg is not None else 21)
        if now.hour >= rollover_hour:
            return now.replace(hour=rollover_hour, minute=0, second=0, microsecond=0)
        yesterday = now - timedelta(days=1)
        return yesterday.replace(hour=rollover_hour, minute=0, second=0, microsecond=0)


def get_daily_risk_cutoff(now: datetime, risk_cfg: dict[str, Any]) -> datetime:
    """Helper alias for get_trading_day_start with (now, risk_cfg)."""
    return get_trading_day_start({"trading": {"risk": risk_cfg}}, now)


def assess_ny_weekend_gap_window(now: datetime, gap_protection_hours: int = 2) -> tuple[bool, str]:
    """Check whether `now` falls in FX/CFD weekend close or Friday gap window (17:00 America/New_York)."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    try:
        ny_now = now.astimezone(NY_TZ)
        wd = ny_now.weekday()
        hr = ny_now.hour
        close_hr = 17
        tz_label = ny_now.tzname() or "NY"
    except Exception:
        wd = now.weekday()
        hr = now.hour
        close_hr = 21
        tz_label = "UTC"

    if wd == 5:
        return (
            False,
            f"Forex/commodity markets closed all day Saturday. No new positions until Sunday {close_hr}:00 {tz_label}.",
        )
    if wd == 6 and hr < close_hr:
        return (
            False,
            f"Forex/commodity markets closed (Sunday before {close_hr}:00 {tz_label}). Sydney opens at {close_hr}:00 {tz_label}.",
        )
    threshold_hour = close_hr - max(0, int(gap_protection_hours))
    if wd == 4 and hr >= threshold_hour:
        return (
            False,
            f"Blocked: {hr}:00 {tz_label} Friday is within {gap_protection_hours}h of weekend close ({close_hr}:00 {tz_label}). "
            f"High weekend gap risk. Wait until Sunday {close_hr}:00 {tz_label} for new positions.",
        )
    return True, "ok - not near weekend"


def get_current_market_session(dt: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Mengembalikan sesi pasar yang sedang aktif, status overlap London-NY,
    deteksi akhir pekan (penutupan pasar FX), dan modifier confluence
    sesuai spesifikasi skills/trading/session_timing_rules.md dengan dukungan DST.
    """
    if dt is None:
        dt = clock.now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    # Convert to market local timezones
    ny_time = dt.astimezone(NY_TZ)
    london_time = dt.astimezone(LONDON_TZ)
    tokyo_time = dt.astimezone(TOKYO_TZ)
    sydney_time = dt.astimezone(SYDNEY_TZ)

    # Weekend check: FX markets close Friday 17:00 NY and reopen Sunday 17:00 NY
    weekday = ny_time.weekday()  # Monday is 0, Sunday is 6
    is_friday_after_close = weekday == 4 and ny_time.hour >= 17
    is_saturday = weekday == 5
    is_sunday_before_open = weekday == 6 and ny_time.hour < 17

    is_weekend = is_friday_after_close or is_saturday or is_sunday_before_open

    if is_weekend:
        return {
            "current_time_utc": dt.strftime("%H:%M:%S"),
            "active_sessions": ["Weekend"],
            "is_london_ny_overlap": False,
            "is_off_peak": True,
            "is_weekend": True,
            "session_modifier": -5,
            "status": "closed",
        }

    active_sessions: List[str] = []

    # Sydney: 07:00 - 16:00 Sydney local time
    if 7 <= sydney_time.hour < 16:
        active_sessions.append("Sydney")

    # Tokyo: 09:00 - 18:00 Tokyo local time
    if 9 <= tokyo_time.hour < 18:
        active_sessions.append("Tokyo")

    # London: 08:00 - 16:30 London local time
    if 8 <= london_time.hour < 16 or (london_time.hour == 16 and london_time.minute <= 30):
        active_sessions.append("London")

    # New York: 08:00 - 17:00 New York local time
    if 8 <= ny_time.hour < 17:
        active_sessions.append("New York")

    is_london_ny_overlap = "London" in active_sessions and "New York" in active_sessions
    is_off_peak = len(active_sessions) == 0 or (len(active_sessions) == 1 and "Sydney" in active_sessions)

    if is_off_peak and "Off-Peak" not in active_sessions:
        active_sessions.append("Off-Peak")

    confluence_mod = 1 if is_london_ny_overlap else (-2 if is_off_peak else 0)

    return {
        "utc_time": dt.strftime("%H:%M UTC"),
        "current_time_utc": dt.strftime("%H:%M:%S"),
        "active_sessions": active_sessions,
        "overlap": "London-NY" if is_london_ny_overlap else None,
        "is_london_ny_overlap": is_london_ny_overlap,
        "is_off_peak": is_off_peak,
        "is_weekend": False,
        "highest_liquidity": is_london_ny_overlap,
        "session_modifier": confluence_mod,
        "status": "active",
    }
