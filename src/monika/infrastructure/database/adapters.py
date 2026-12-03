# ==============================================================================
# File: database/adapters.py
# ==============================================================================

"""
Adapter: Mengonversi dataclass scraper menjadi model SQLAlchemy ORM.

Menjembatani layer scraper (dataclass sederhana) dengan layer database (model SQLAlchemy).
"""

import datetime
import json
import logging
import re
from typing import List, Optional

from dateutil import parser as dateutil_parser

from monika.infrastructure.data_ingestion.scrapers.models import CalendarEvent, FedMeeting, ScrapedNews, ScrapedTweet
from monika.infrastructure.database.models import EconomicCalendar, FedWatchProbability, NewsItem, SystemConfig
from monika.infrastructure.database.safe_ops import safe_commit

logger = logging.getLogger("TradingAgent.Adapters")


# =============================================================================
# Ekstraksi tag mata uang (berbasis keyword) — canonical implementation in core
# =============================================================================

from monika.core.primitives.currency_tags import (
    CURRENCY_KEYWORDS,
    CURRENCY_PATTERNS,
    extract_currency_tags,
)


# =============================================================================
# Parsing timestamp
# =============================================================================


def parse_timestamp(ts) -> Optional[datetime.datetime]:
    """
    Parsing berbagai format timestamp menjadi UTC datetime (timezone-aware).

    Mendukung string ISO, offset timezone (+07:00, Z), dan objek datetime. Mengembalikan None jika gagal.
    """
    if ts is None:
        return None
    if isinstance(ts, datetime.datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=datetime.timezone.utc)
        return ts.astimezone(datetime.timezone.utc)
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        clean = ts.strip()
        # Handle Unix epoch numeric string (e.g. "1724812345.678" or "1724812345678")
        if re.match(r"^\d+(\.\d+)?$", clean):
            epoch_val = float(clean)
            if epoch_val > 1e11:  # milliseconds
                epoch_val /= 1000.0
            return datetime.datetime.fromtimestamp(epoch_val, tz=datetime.timezone.utc)

        # Tangani akhiran 'Z'
        if clean.endswith("Z"):
            clean = clean[:-1] + "+00:00"
        dt = dateutil_parser.parse(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        else:
            dt = dt.astimezone(datetime.timezone.utc)
        return dt
    except (ValueError, TypeError) as e:
        logger.debug(f"Failed to parse timestamp '{ts}': {e}")
        return None


def _now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


# =============================================================================
# Fungsi adapter individual
# =============================================================================


def _merge_currency_tags(text_tags: Optional[str], hint_tags: Optional[str]) -> str:
    """Gabungkan tag mata uang hasil ekstraksi teks dan hint tanpa duplikasi."""
    seen: list[str] = []
    for raw in (text_tags, hint_tags):
        if not raw:
            continue
        for token in raw.split(","):
            cleaned = token.strip().upper()
            if cleaned and cleaned not in seen:
                seen.append(cleaned)
    return ",".join(seen)


def scraped_news_to_model(news: ScrapedNews) -> NewsItem:
    """Konversi dataclass ScrapedNews menjadi model ORM NewsItem."""
    text_for_tags = f"{news.title} {news.summary or ''}"
    merged_tags = _merge_currency_tags(
        extract_currency_tags(text_for_tags),
        getattr(news, "currency_tags_hint", None),
    )
    return NewsItem(
        source=news.source[:50] if news.source else "unknown",
        title=news.title[:500] if news.title else "No Title",
        summary=news.summary,
        full_content=getattr(news, "full_content", None),
        metadata_json=getattr(news, "metadata_json", None),
        url=news.url[:1000] if news.url else "",
        published_at=parse_timestamp(news.timestamp),
        currency_tags=merged_tags,
        fetched_at=_now_utc(),
        impact=getattr(news, "impact", None),
        sentiment=getattr(news, "sentiment", None),
        key_data_point=getattr(news, "key_data_point", None),
    )


def calendar_event_to_model(event: CalendarEvent) -> EconomicCalendar:
    """Konversi dataclass CalendarEvent menjadi model ORM EconomicCalendar."""
    return EconomicCalendar(
        event_name=event.event_name[:200] if event.event_name else "Unknown Event",
        country=getattr(event, "country", None) or "",
        currency=event.currency[:10] if event.currency else "",
        impact=event.impact.lower() if event.impact else "low",
        actual=event.actual[:50] if event.actual else None,
        forecast=event.forecast[:50] if event.forecast else None,
        previous=event.previous[:50] if event.previous else None,
        event_time=parse_timestamp(event.time),
        fetched_at=_now_utc(),
        surprise_score=getattr(event, "surprise_score", None),
    )


_TWEET_STATUS_ID_RE = re.compile(r"/status/(\d+)")


def _extract_tweet_id(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    match = _TWEET_STATUS_ID_RE.search(url)
    return match.group(1) if match else None


def scraped_tweet_to_model(tweet: ScrapedTweet) -> NewsItem:
    """Konversi dataclass ScrapedTweet menjadi model ORM NewsItem (sumber='twitter')."""
    title = tweet.content[:250] + "..." if len(tweet.content) > 250 else tweet.content
    text_for_tags = tweet.content or ""
    metadata = {
        "handle": tweet.username,
        "tweet_id": getattr(tweet, "tweet_id", None) or _extract_tweet_id(tweet.url) or tweet.id,
        "is_repost": bool(tweet.is_retweet),
        "retweet_context": tweet.retweet_context,
        "is_pinned": bool(getattr(tweet, "is_pinned", False)),
        "media_urls": list(tweet.media_urls or []),
        "permalink": tweet.url or "",
    }
    return NewsItem(
        source="twitter",
        title=f"@{tweet.username}: {title}",
        summary=tweet.content,
        full_content=tweet.content,
        metadata_json=json.dumps(metadata, ensure_ascii=False),
        url=tweet.url[:1000] if tweet.url else "",
        published_at=parse_timestamp(tweet.timestamp),
        currency_tags=extract_currency_tags(text_for_tags),
        fetched_at=_now_utc(),
    )


def fed_meeting_to_models(meeting: FedMeeting) -> List[FedWatchProbability]:
    """
    Konversi dataclass FedMeeting menjadi model ORM FedWatchProbability.

    Menyimpan semua probabilitas untuk 1 meeting ke dalam satu baris (format JSON).
    """
    probs_dict = {}
    for prob in meeting.probabilities:
        item = {
            "probability": prob.probability,
            "action": prob.action,
        }
        if getattr(prob, "prior_1d", None) is not None:
            item["prior_1d"] = prob.prior_1d
        if getattr(prob, "prior_1w", None) is not None:
            item["prior_1w"] = prob.prior_1w
        if getattr(prob, "prior_1m", None) is not None:
            item["prior_1m"] = prob.prior_1m
        probs_dict[prob.target_range] = item

    model = FedWatchProbability(
        meeting_date=meeting.meeting_date,
        probabilities_json=json.dumps(
            {
                "current_rate_ref": meeting.current_rate_ref,
                "most_likely": meeting.most_likely,
                "probabilities": probs_dict,
            }
        ),
        fetched_at=_now_utc(),
    )
    return [model]


# =============================================================================
# Utilitas penyimpanan batch asinkron
# =============================================================================


async def batch_save_news(session, news_list: List[ScrapedNews]) -> int:
    """Konversi dan simpan berita secara batch, lewati duplikat berdasarkan URL."""
    from sqlalchemy import select

    from monika.infrastructure.database.models import VIXData

    # Ambil VIX terbaru
    vix_row = (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()

    is_high_vix = False
    if vix_row and vix_row.close > 30.0:
        is_high_vix = True

    # Bulk deduplikasi URL untuk menghindari N+1 query (chunked IN <= 500)
    candidate_urls = [n.url[:1000] for n in news_list if getattr(n, "url", None)]
    existing_urls: set[str] = set()
    for start in range(0, len(candidate_urls), 500):
        chunk = candidate_urls[start : start + 500]
        existing_rows = (await session.execute(select(NewsItem.url).where(NewsItem.url.in_(chunk)))).scalars().all()
        existing_urls.update(existing_rows)

    saved = 0
    for news in news_list:
        # Cek duplikat URL dari in-memory set sebelum konversi
        if news.url and news.url[:1000] in existing_urls:
            continue
        if news.url:
            existing_urls.add(news.url[:1000])

        model = scraped_news_to_model(news)
        if is_high_vix and "[HIGH_VIX_WARNING]" not in model.title:
            model.title = f"[HIGH_VIX_WARNING] {model.title}"[:500]
        session.add(model)
        saved += 1

    if saved > 0:
        committed = await safe_commit(session, label="batch_save_news")
        if not committed:
            logger.warning(f"Failed to commit batch of {saved} news items; rolled back.")
            return 0
        logger.info(f"Saved {saved} news items (skipped {len(news_list) - saved} duplicates)")

    return saved


async def batch_save_calendar(
    session,
    events: List[CalendarEvent],
    *,
    record_fetch_heartbeat: bool = False,
) -> int:
    """Konversi dan simpan event kalender secara batch dengan deduplikasi (mata uang, event, waktu)."""
    from contextlib import nullcontext
    from datetime import timedelta

    from sqlalchemy import select

    saved = 0
    updated = 0
    now_utc = _now_utc()

    # 1. Konversi dan deduplikasi event dalam batch memori
    deduped_items: list[tuple[EconomicCalendar, datetime.datetime]] = []
    seen_batch_keys: set[tuple] = set()

    for event in events:
        model = calendar_event_to_model(event)
        m_time = model.event_time
        if m_time is None or not model.currency or not model.event_name:
            continue
        event_key = (model.currency, model.event_name, m_time)
        if event_key in seen_batch_keys:
            continue
        seen_batch_keys.add(event_key)
        deduped_items.append((model, m_time))

    # 2. Bulk preload baris yang sudah ada jika batch > 1 untuk eliminasi N+1 query
    existing_lookup: dict[tuple[str, str], list[EconomicCalendar]] = {}
    valid_times = [m_time for _, m_time in deduped_items]
    use_bulk_preload = len(deduped_items) > 1

    if use_bulk_preload:
        min_time = min(valid_times) - timedelta(days=1)
        max_time = max(valid_times) + timedelta(days=1)
        bulk_stmt = (
            select(EconomicCalendar)
            .where(EconomicCalendar.event_time >= min_time)
            .where(EconomicCalendar.event_time <= max_time)
        )
        res = await session.execute(bulk_stmt)
        all_existing = list(res.scalars().all())
        for row in all_existing:
            if row.currency and row.event_name and row.event_time is not None:
                key = (row.currency, row.event_name)
                existing_lookup.setdefault(key, []).append(row)

    # 3. Pencocokan dan mutasi di bawah no_autoflush agar tidak memicu flush berulang
    no_autoflush_ctx = getattr(session, "no_autoflush", nullcontext())
    with no_autoflush_ctx:
        for model, m_time in deduped_items:
            existing: Optional[EconomicCalendar] = None

            if use_bulk_preload:
                candidates = existing_lookup.get((model.currency, model.event_name), [])
                # Cek rentang 30 menit (normalisasi UTC agar aman terhadap SQLite naive datetime)
                for cand in candidates:
                    cand_time = parse_timestamp(cand.event_time)
                    if cand_time is not None and abs(cand_time - m_time) <= timedelta(minutes=30):
                        existing = cand
                        break
                # Self-healing: jika tidak ada di 30m, cari di hari yang sama
                if existing is None:
                    day_min = m_time.replace(hour=0, minute=0, second=0, microsecond=0)
                    day_max = day_min + timedelta(days=1)
                    for cand in candidates:
                        cand_time = parse_timestamp(cand.event_time)
                        if cand_time is not None and day_min <= cand_time < day_max:
                            if cand.event_time is None or (cand.actual is None and model.actual is not None):
                                cand.event_time = m_time
                            existing = cand
                            break
            else:
                # Targeted query untuk single-event batch (kompatibel penuh dengan mock test lama)
                time_min = m_time - timedelta(minutes=30)
                time_max = m_time + timedelta(minutes=30)
                existing = (
                    await session.execute(
                        select(EconomicCalendar)
                        .where(EconomicCalendar.currency == model.currency)
                        .where(EconomicCalendar.event_name == model.event_name)
                        .where(EconomicCalendar.event_time >= time_min)
                        .where(EconomicCalendar.event_time <= time_max)
                        .limit(1)
                    )
                ).scalar_one_or_none()

                if existing is None:
                    day_min = m_time.replace(hour=0, minute=0, second=0, microsecond=0)
                    day_max = day_min + timedelta(days=1)
                    same_day_corrupt = (
                        await session.execute(
                            select(EconomicCalendar)
                            .where(EconomicCalendar.currency == model.currency)
                            .where(EconomicCalendar.event_name == model.event_name)
                            .where(EconomicCalendar.event_time >= day_min)
                            .where(EconomicCalendar.event_time < day_max)
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if same_day_corrupt is not None:
                        if same_day_corrupt.event_time is None or (
                            same_day_corrupt.actual is None and model.actual is not None
                        ):
                            same_day_corrupt.event_time = m_time
                        existing = same_day_corrupt

            if existing is None:
                session.add(model)
                if use_bulk_preload:
                    existing_lookup.setdefault((model.currency, model.event_name), []).append(model)
                saved += 1
            else:
                changed = False
                if model.actual and model.actual != existing.actual:
                    existing.actual = model.actual
                    changed = True
                if model.forecast and model.forecast != existing.forecast:
                    existing.forecast = model.forecast
                    changed = True
                if model.previous and model.previous != existing.previous:
                    existing.previous = model.previous
                    changed = True
                if changed:
                    existing.fetched_at = now_utc
                    updated += 1

    # Catat metadata timestamp scraping kalender terakhir ke SystemConfig bila ada mutasi
    # atau bila dipanggil dengan record_fetch_heartbeat=True pada feed valid non-kosong.
    if saved > 0 or updated > 0 or (record_fetch_heartbeat and len(deduped_items) > 0):
        cfg = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
        ).scalar_one_or_none()
        if cfg:
            cfg.value = now_utc.isoformat()
        else:
            session.add(SystemConfig(key="last_calendar_fetch_at", value=now_utc.isoformat()))

        committed = await safe_commit(session, label="batch_save_calendar")
        if not committed:
            logger.warning(f"Failed to commit calendar batch (saved={saved}, updated={updated}); rolled back.")
            return 0
        logger.info(
            f"Saved {saved} new calendar events (skipped/refreshed {len(events) - saved - updated} duplicates, updated {updated})"
        )

    return saved


async def batch_save_tweets(session, tweets: List[ScrapedTweet]) -> int:
    """Konversi dan simpan tweet secara batch sebagai berita, lewati duplikat."""
    from sqlalchemy import select

    candidate_urls = [t.url[:1000] for t in tweets if getattr(t, "url", None)]
    existing_urls: set[str] = set()

    for start in range(0, len(candidate_urls), 500):
        chunk = candidate_urls[start : start + 500]
        res = await session.execute(select(NewsItem.url).where(NewsItem.url.in_(chunk)))
        scalars_fn = getattr(res, "scalars", None)
        chunk_found = False
        if callable(scalars_fn):
            scalars_res = scalars_fn()
            all_fn = getattr(scalars_res, "all", None)
            if callable(all_fn):
                fetched = all_fn()
                if isinstance(fetched, (list, tuple, set)):
                    existing_urls.update(str(u) for u in fetched)
                    chunk_found = True
        if not chunk_found and len(chunk) == 1:
            one_fn = getattr(res, "scalar_one_or_none", None)
            if callable(one_fn) and one_fn() is not None:
                existing_urls.add(chunk[0])

    saved = 0
    for tweet in tweets:
        if tweet.url and tweet.url[:1000] in existing_urls:
            continue
        if tweet.url:
            existing_urls.add(tweet.url[:1000])

        model = scraped_tweet_to_model(tweet)
        session.add(model)
        saved += 1

    if saved > 0:
        committed = await safe_commit(session, label="batch_save_tweets")
        if not committed:
            logger.warning(f"Failed to commit {saved} tweets; rolled back.")
            return 0
        logger.info(f"Saved {saved} tweets (skipped {len(tweets) - saved} duplicates)")

    return saved


async def batch_save_fedwatch(session, meetings: List[FedMeeting]) -> int:
    """Konversi dan simpan data probabilitas FedWatch secara batch (dedup per meeting_date + payload)."""
    from sqlalchemy import select

    from monika.infrastructure.database.models import FedWatchProbability

    latest_by_date: dict[str, str] = {}
    meeting_dates = list({getattr(m, "meeting_date", None) for m in meetings if getattr(m, "meeting_date", None)})
    if meeting_dates:
        res = await session.execute(
            select(FedWatchProbability)
            .where(FedWatchProbability.meeting_date.in_(meeting_dates))
            .order_by(FedWatchProbability.fetched_at.desc(), FedWatchProbability.id.desc())
        )
        rows = res.scalars().all()
        if isinstance(rows, (list, tuple)):
            for row in rows:
                m_date = getattr(row, "meeting_date", None)
                if isinstance(m_date, str) and m_date not in latest_by_date:
                    latest_by_date[m_date] = str(getattr(row, "probabilities_json", "") or "")

    saved = 0
    for meeting in meetings:
        models = fed_meeting_to_models(meeting)
        for model in models:
            m_date = str(getattr(model, "meeting_date", "") or "")
            p_json = str(getattr(model, "probabilities_json", "") or "")
            if m_date and latest_by_date.get(m_date) == p_json:
                continue
            if m_date:
                latest_by_date[m_date] = p_json
            session.add(model)
            saved += 1

    if saved > 0:
        committed = await safe_commit(session, label="batch_save_fedwatch")
        if not committed:
            logger.warning(f"Failed to commit {saved} FedWatch records; rolled back.")
            return 0
        logger.info(f"Saved {saved} FedWatch records")

    return saved
