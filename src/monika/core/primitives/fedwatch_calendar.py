"""FedWatch meeting date normalization, deduplication, and chronological sorting helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
import re
from typing import Any, Optional

_EXACT_DATE_FORMATS: tuple[str, ...] = (
    "%Y-%m-%d",
    "%b %d, %Y",
    "%B %d, %Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d %Y",
    "%B %d %Y",
    "%Y/%m/%d",
    "%m/%d/%Y",
)

_MONTH_YEAR_FORMATS: tuple[str, ...] = (
    "%Y-%m",
    "%b %Y",
    "%B %Y",
    "%Y %b",
    "%Y %B",
)

_ORDINAL_SUFFIX_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.IGNORECASE)


def parse_fedwatch_meeting_date(raw_value: object) -> tuple[Optional[date], Optional[date], str]:
    """Parse a CME FedWatch meeting label into ``(exact_date, sort_date, canonical_key)``.

    Exact day-level labels (e.g. ``'Dec 16, 2026'`` or ``'2026-12-16'``) populate
    both ``exact_date`` and ``sort_date`` and canonicalize to ISO ``YYYY-MM-DD``.
    Year-month labels (e.g. ``'2026-07'`` or ``'Jul 2026'``) set ``exact_date``
    to ``None`` while preserving ``sort_date`` for chronological sorting.
    """
    raw_clean = " ".join(str(raw_value or "").split()).strip()
    if not raw_clean:
        return None, None, ""
    normalized = _ORDINAL_SUFFIX_RE.sub(r"\1", raw_clean)
    for fmt in _EXACT_DATE_FORMATS:
        try:
            parsed = datetime.strptime(normalized, fmt).replace(tzinfo=timezone.utc).date()
            return parsed, parsed, parsed.isoformat()
        except ValueError:
            continue
    for fmt in _MONTH_YEAR_FORMATS:
        try:
            parsed_month = datetime.strptime(normalized, fmt).replace(tzinfo=timezone.utc).date()
            return None, parsed_month.replace(day=1), f"{parsed_month.year:04d}-{parsed_month.month:02d}"
        except ValueError:
            continue
    return None, None, raw_clean.lower()


def _parse_fetched_timestamp(raw_value: object) -> datetime:
    if isinstance(raw_value, datetime):
        return raw_value.astimezone(timezone.utc) if raw_value.tzinfo else raw_value.replace(tzinfo=timezone.utc)
    if isinstance(raw_value, str):
        text = raw_value.strip()
        if text:
            try:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
                return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return datetime.min.replace(tzinfo=timezone.utc)
    return datetime.min.replace(tzinfo=timezone.utc)


def _freshness_key(row: Mapping[str, Any]) -> tuple[datetime, int]:
    row_id = row.get("id")
    safe_id = row_id if isinstance(row_id, int) and not isinstance(row_id, bool) else 0
    return _parse_fetched_timestamp(row.get("fetched_at")), safe_id


def deduplicate_and_sort_fedwatch_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    today_utc: Optional[date] = None,
) -> list[dict[str, Any]]:
    """Deduplicate by latest ``fetched_at`` per meeting, drop expired days, and sort ascending."""
    cutoff_date = today_utc or datetime.now(timezone.utc).date()
    latest_by_key: dict[str, tuple[tuple[datetime, int], Optional[date], dict[str, Any]]] = {}

    for row in rows:
        exact_date, sort_date, canon_key = parse_fedwatch_meeting_date(row.get("meeting_date"))
        if not canon_key:
            continue
        if exact_date is not None and exact_date < cutoff_date:
            continue
        freshness = _freshness_key(row)
        existing = latest_by_key.get(canon_key)
        if existing is None or freshness > existing[0]:
            latest_by_key[canon_key] = (freshness, sort_date, dict(row))

    ordered = sorted(
        latest_by_key.values(),
        key=lambda entry: (
            0 if entry[1] is not None else 1,
            entry[1] or date.max,
            str(entry[2].get("meeting_date") or "").lower(),
        ),
    )
    return [entry[2] for entry in ordered]


def deduplicate_cb_expectation_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate central bank rate expectation rows keeping the freshest snapshot per bank/meeting."""
    latest_by_key: dict[tuple[str, str], tuple[tuple[datetime, int], dict[str, Any]]] = {}
    for row in rows:
        bank = str(row.get("bank") or "").strip().upper()
        meeting = " ".join(str(row.get("meeting_date") or "").split()).strip().lower()
        key = (bank, meeting)
        freshness = _freshness_key(row)
        existing = latest_by_key.get(key)
        if existing is None or freshness > existing[0]:
            latest_by_key[key] = (freshness, dict(row))
    ordered = sorted(
        latest_by_key.values(),
        key=lambda entry: (
            str(entry[1].get("bank") or "").upper(),
            parse_fedwatch_meeting_date(entry[1].get("meeting_date"))[1] or date.max,
            str(entry[1].get("meeting_date") or "").lower(),
        ),
    )
    return [entry[1] for entry in ordered]


__all__ = [
    "deduplicate_and_sort_fedwatch_rows",
    "deduplicate_cb_expectation_rows",
    "parse_fedwatch_meeting_date",
]
