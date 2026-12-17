"""
utils/scheduling/wall_clock.py

Wall-clock ("jadwal jam tetap") scheduling helpers.

Masalah yang diselesaikan: beberapa loop background di sistem ini langsung
menjalankan pekerjaan mahal (AI Stage1+Stage2) begitu proses start,
lalu baru tidur N jam sebelum jalan lagi. Karena agent sering di-restart
saat development, setiap restart memicu satu siklus analisis penuh yang
mahal — memboroskan budget API tanpa manfaat.

Modul ini memungkinkan sebuah loop untuk bilang "jalankan pada jam-jam
tertentu setiap hari, di timezone ini" (mis. WIB / Asia/Jakarta), lalu
cukup tidur sampai jam berikutnya — berapa kali pun proses di-restart di
antaranya.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from datetime import time as dtime
import logging
from typing import Optional, Sequence

import monika.core.primitives.clock as clock

logger = logging.getLogger("TradingAgent.WallClockScheduler")

_FIXED_OFFSETS_HOURS = {
    "Asia/Jakarta": 7,  # WIB
    "Asia/Pontianak": 7,
    "WIB": 7,
    "UTC+7": 7,
    "GMT+7": 7,
    "Asia/Makassar": 8,  # WITA
    "Asia/Jayapura": 9,  # WIT
    "UTC": 0,
}


def get_tzinfo(tz_name: str):
    """
    Return a tzinfo object for `tz_name`. Prefers stdlib `zoneinfo` (IANA
    tz database); falls back to fixed UTC offset only for known Indonesia/UTC aliases
    when host `tzdata` is missing, failing loudly on unknown invalid timezones.
    """
    tz_clean = str(tz_name or "").strip()
    if not tz_clean:
        raise ValueError("Timezone name cannot be empty.")
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(tz_clean)
    except Exception as tz_err:
        offset_hours = _FIXED_OFFSETS_HOURS.get(tz_clean)
        if offset_hours is not None:
            return timezone(timedelta(hours=offset_hours))
        raise ValueError(f"Unknown or unavailable timezone '{tz_clean}': {tz_err}") from tz_err


def parse_time_list(times: Sequence[str]) -> list[dtime]:
    """Parse ['07:00', '14:00', ...] (format 24 jam HH:MM, waktu lokal) menjadi list[time] terurut."""
    parsed = []
    for t in times:
        t = str(t).strip()
        if ":" not in t:
            raise ValueError(f"Invalid HH:MM time format: '{t}'")
        hh_s, mm_s = t.split(":", 1)
        hh, mm = int(hh_s), int(mm_s)
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError(f"Time out of range HH:MM: '{t}'")
        parsed.append(dtime(hour=hh, minute=mm))
    if not parsed:
        raise ValueError("Minimal satu jam terjadwal harus dikonfigurasi.")
    return sorted(parsed)


def next_occurrence(
    times_local: Sequence[dtime],
    tz_name: str = "Asia/Jakarta",
    now_utc: datetime | None = None,
) -> datetime:
    """
    Dari daftar jam lokal harian, kembalikan kejadian berikutnya (sebagai
    datetime UTC tz-aware) yang berada strictly setelah `now_utc`.
    """
    if not times_local:
        raise ValueError("times_local cannot be empty.")
    tz = get_tzinfo(tz_name)
    now_utc = now_utc or clock.now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    now_local = now_utc.astimezone(tz)

    candidates = []
    for day_offset in (0, 1):
        target_date = (now_local + timedelta(days=day_offset)).date()
        for t in times_local:
            candidate_local = datetime.combine(target_date, t, tzinfo=tz)
            if candidate_local > now_local:
                candidates.append(candidate_local)
    candidates.sort()
    next_local = candidates[0]
    return next_local.astimezone(timezone.utc)


def previous_occurrence(
    times_local: Sequence[dtime],
    tz_name: str = "Asia/Jakarta",
    now_utc: datetime | None = None,
) -> datetime:
    """
    Dari daftar jam lokal harian, kembalikan kejadian terjadwal terakhir
    (sebagai datetime UTC tz-aware) yang berada <= `now_utc`.
    """
    if not times_local:
        raise ValueError("times_local cannot be empty.")
    tz = get_tzinfo(tz_name)
    now_utc = now_utc or clock.now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    now_local = now_utc.astimezone(tz)

    candidates = []
    for day_offset in (-1, 0):
        target_date = (now_local + timedelta(days=day_offset)).date()
        for t in times_local:
            candidate_local = datetime.combine(target_date, t, tzinfo=tz)
            if candidate_local <= now_local:
                candidates.append(candidate_local)
    candidates.sort()
    prev_local = candidates[-1]
    return prev_local.astimezone(timezone.utc)


async def sleep_until_next(
    times_local: Sequence[dtime],
    tz_name: str = "Asia/Jakarta",
    label: str = "task",
    shutdown_event: Optional[asyncio.Event] = None,
) -> datetime:
    """Tidur sampai jam terjadwal berikutnya tiba atau shutdown_event diset. Mengembalikan target datetime (UTC)."""
    target = next_occurrence(times_local, tz_name)
    now = clock.now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    wait_seconds = max(0.0, (target - now).total_seconds())
    tz = get_tzinfo(tz_name)
    logger.info(
        f"[{label}] Jadwal berikutnya: {target.astimezone(tz).strftime('%Y-%m-%d %H:%M')} {tz_name} "
        f"({target.strftime('%Y-%m-%d %H:%M UTC')}) — tidur {wait_seconds / 3600:.2f} jam "
        f"({wait_seconds / 60:.0f} menit)"
    )
    if wait_seconds > 0:
        if shutdown_event is not None:
            try:
                await asyncio.wait_for(shutdown_event.wait(), timeout=wait_seconds)
            except asyncio.TimeoutError:
                logger.debug("WallClockScheduler %ss sleep elapsed.", wait_seconds)
        else:
            await asyncio.sleep(wait_seconds)
    return target
