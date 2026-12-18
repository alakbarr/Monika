"""SQLAlchemy helpers for equity earnings blackout checks and per-ticker news persistence."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.market.instrument_identity import equity_lookup_aliases, strip_broker_affixes
from monika.infrastructure.database.models import EconomicCalendar, NewsItem


def normalize_utc_ts(val: Any) -> datetime:
    """Normalize date/datetime/ISO input to timezone-aware UTC datetime."""
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc) if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day, 23, 59, 59, 999999, tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(val))
    return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


async def query_active_earnings_blackout(
    session: AsyncSession,
    symbol: str,
    now_utc: datetime,
    window_hours: float = 24.0,
) -> bool:
    """Return True when ``symbol`` has an EQ_EARN event inside ``[now_utc - window_hours, now_utc + window_hours]``."""
    aliases = equity_lookup_aliases(symbol)
    if not aliases or window_hours <= 0.0:
        return False
    ref_now = normalize_utc_ts(now_utc)
    delta = timedelta(hours=float(window_hours))
    stmt = (
        select(EconomicCalendar.id)
        .where(func.upper(EconomicCalendar.currency) == "EQ_EARN")
        .where(func.upper(EconomicCalendar.country).in_(sorted(aliases)))
        .where(EconomicCalendar.event_time >= ref_now - delta)
        .where(EconomicCalendar.event_time <= ref_now + delta)
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def upsert_equity_earnings(
    session: AsyncSession,
    events: Sequence[Dict[str, Any]],
    now_utc: Optional[datetime] = None,
) -> int:
    """Idempotently persist EQ_EARN rows and prune stale shifted future earnings dates."""
    if not events:
        return 0
    eff_now = normalize_utc_ts(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    normalized: dict[tuple[str, str, datetime], Dict[str, Any]] = {}
    symbols_seen: set[str] = set()
    for ev in events:
        sym = strip_broker_affixes(str(ev.get("symbol") or "")).upper()
        raw_dt = ev.get("event_time")
        if not sym or raw_dt is None:
            continue
        ev_dt = normalize_utc_ts(raw_dt)
        ev_name = str(ev.get("event_name") or f"EARNINGS:{sym}")[:200]
        symbols_seen.add(sym)
        normalized[(sym, ev_name, ev_dt)] = {
            "symbol": sym,
            "event_name": ev_name,
            "event_time": ev_dt,
            "impact": str(ev.get("impact") or "high").lower()[:10],
            "fetched_at": normalize_utc_ts(ev["fetched_at"]) if ev.get("fetched_at") else eff_now,
        }
    if not normalized:
        return 0

    existing_rows = (
        (
            await session.execute(
                select(EconomicCalendar)
                .where(func.upper(EconomicCalendar.currency) == "EQ_EARN")
                .where(func.upper(EconomicCalendar.country).in_(sorted(symbols_seen)))
            )
        )
        .scalars()
        .all()
    )
    cutoff = eff_now - timedelta(days=2)
    matched_keys: set[tuple[str, str, datetime]] = set()
    updated = 0
    for row in existing_rows:
        row_sym = str(getattr(row, "country", "") or "").upper()
        row_dt = normalize_utc_ts(row.event_time) if row.event_time is not None else None
        key = (row_sym, str(row.event_name), row_dt) if row_dt is not None else None
        if key is not None and key in normalized:
            spec = normalized[key]
            row.fetched_at = spec["fetched_at"]
            row.impact = spec["impact"]
            matched_keys.add(key)
            updated += 1
        elif row_dt is not None and row_dt >= cutoff:
            await session.delete(row)

    added = 0
    for key, spec in normalized.items():
        if key in matched_keys:
            continue
        session.add(
            EconomicCalendar(
                event_name=spec["event_name"],
                country=spec["symbol"],
                currency="EQ_EARN",
                impact=spec["impact"],
                event_time=spec["event_time"],
                fetched_at=spec["fetched_at"],
            )
        )
        added += 1

    await session.commit()
    return added + updated


async def persist_ticker_news_items(
    session: AsyncSession,
    items: Sequence[Dict[str, Any]],
) -> int:
    """Persist unique per-ticker news items keyed by URL."""
    if not items:
        return 0
    deduped: dict[str, Dict[str, Any]] = {}
    for item in items:
        url = str(item.get("url") or "").strip()[:1000]
        title = str(item.get("title") or "").strip()[:500]
        if url and title and url not in deduped:
            deduped[url] = {
                "source": str(item.get("source") or "yahoo_ticker_rss")[:50],
                "title": title,
                "summary": item.get("summary"),
                "url": url,
                "published_at": normalize_utc_ts(item["published_at"]) if item.get("published_at") else None,
                "currency_tags": str(item.get("currency_tags") or "USD")[:100],
                "impact": str(item.get("impact") or "MEDIUM")[:20],
                "metadata_json": item.get("metadata_json"),
                "fetched_at": normalize_utc_ts(item["fetched_at"])
                if item.get("fetched_at")
                else datetime.now(timezone.utc),
            }
    if not deduped:
        return 0

    existing_urls = set(
        (await session.execute(select(NewsItem.url).where(NewsItem.url.in_(list(deduped.keys()))))).scalars().all()
    )
    added = 0
    for url, payload in deduped.items():
        if url in existing_urls:
            continue
        session.add(NewsItem(**payload))
        added += 1
    if added:
        await session.commit()
    return added
