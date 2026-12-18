# ==============================================================================
# File: infrastructure/data_ingestion/sources/equity_earnings_calendar.py
# ==============================================================================

"""US Equity CFD earnings calendar & per-ticker Yahoo RSS catalyst ingestion."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Optional
import urllib.parse

import feedparser
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.paths import load_curated_equity_universe_file
from monika.core.primitives import clock
from monika.domain.market.instrument_identity import (
    is_equity_cfd_symbol,
    strip_broker_affixes,
    to_yfinance_equity_ticker,
)
from monika.infrastructure.database.models import EconomicCalendar
from monika.infrastructure.database.repositories.macro_data_repository import (
    SqlAlchemyMacroDataRepository,
)
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.EquityEarningsCalendar")

_YAHOO_TICKER_RSS_URL = "https://feeds.finance.yahoo.com/rss/2.0/headline?s={ticker}&region=US&lang=en-US"
_DEFAULT_COOLDOWN_HOURS = 12.0
_HIGH_IMPACT_KEYWORDS: tuple[str, ...] = (
    "earnings",
    "eps",
    "guidance",
    "revenue",
    "fda",
    "sec ",
    "merger",
    "acquisition",
    "lawsuit",
    "recall",
    "split",
    "dividend",
    "downgrade",
    "upgrade",
    "ceo",
    "cfo",
    "bankrupt",
    "investigation",
)


def _canonical_equity_ticker(raw_symbol: str) -> str:
    """Normalize broker equity CFD ticker to clean uppercase ticker."""
    return strip_broker_affixes(raw_symbol).upper()


def _to_utc_datetime(val: Any) -> Optional[datetime]:
    """Convert date/datetime/Timestamp-like value to timezone-aware UTC datetime."""
    if val is None:
        return None
    if hasattr(val, "to_pydatetime"):
        val = val.to_pydatetime()
    if isinstance(val, datetime):
        return val.astimezone(UTC) if val.tzinfo is not None else val.replace(tzinfo=UTC)
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day, 14, 30, tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(val).strip())
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _parse_earnings_timestamps(cal_obj: Any) -> list[datetime]:
    """Extract deduplicated sorted UTC earnings timestamps from yfinance calendar object."""
    if not isinstance(cal_obj, dict):
        return []
    raw_dates = cal_obj.get("Earnings Date")
    if raw_dates is None:
        return []
    candidates: Iterable[Any]
    if isinstance(raw_dates, (list, tuple, set)):
        candidates = raw_dates
    else:
        candidates = (raw_dates,)
    parsed: set[datetime] = set()
    for item in candidates:
        dt = _to_utc_datetime(item)
        if dt is not None:
            parsed.add(dt)
    return sorted(parsed)


def _classify_headline_impact(title: str, summary: str = "") -> str:
    """Classify per-ticker RSS headline into HIGH or MEDIUM catalyst tier."""
    blob = f"{title} {summary}".lower()
    if any(kw in blob for kw in _HIGH_IMPACT_KEYWORDS):
        return "HIGH"
    return "MEDIUM"


def _parse_entry_published_utc(entry: Any, fallback_utc: datetime) -> datetime:
    """Convert feedparser published_parsed tuple to UTC datetime with fallback."""
    pp = entry.get("published_parsed") if hasattr(entry, "get") else None
    if isinstance(pp, tuple) and len(pp) >= 6:
        try:
            return datetime(int(pp[0]), int(pp[1]), int(pp[2]), int(pp[3]), int(pp[4]), int(pp[5]), tzinfo=UTC)
        except ValueError, TypeError:
            return fallback_utc
    return fallback_utc


def _extract_yf_earnings_sync(ticker: str) -> list[datetime]:
    """Synchronous yfinance calendar lookup meant to run inside asyncio.to_thread."""
    yf_ticker = to_yfinance_equity_ticker(ticker)
    try:
        import yfinance as yf

        cal = getattr(yf.Ticker(yf_ticker), "calendar", None)
        return _parse_earnings_timestamps(cal)
    except Exception as exc:
        logger.debug(f"[EquityEarnings] yfinance calendar lookup failed for {ticker} ({yf_ticker}): {exc}")
        return []


class EquityEarningsCalendarFetcher:
    """Async US Equity CFD earnings blackout & per-ticker Yahoo RSS catalyst ingestor."""

    def __init__(
        self,
        session: AsyncSession,
        settings: Optional[dict[str, Any]] = None,
        *,
        earnings_fn: Optional[Callable[[str], Awaitable[list[datetime]]]] = None,
        rss_fetch_fn: Optional[Callable[[str], Awaitable[Optional[str]]]] = None,
    ) -> None:
        self.session = session
        self.settings = settings or {}
        self._earnings_fn = earnings_fn
        self._rss_fetch_fn = rss_fetch_fn

    def _resolve_target_symbols(
        self,
        explicit_symbols: Optional[Sequence[str]],
        *,
        max_earnings_tickers: int,
        max_rss_tickers: int,
    ) -> tuple[list[str], list[str]]:
        active_eq: list[str] = []
        seen: set[str] = set()

        def _push(raw: str, target: list[str]) -> None:
            canon = _canonical_equity_ticker(raw)
            if canon and canon not in seen:
                seen.add(canon)
                target.append(canon)

        if explicit_symbols is not None:
            for sym in explicit_symbols:
                _push(str(sym), active_eq)
            return active_eq[:max_earnings_tickers], active_eq[:max_rss_tickers]

        trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings.get("trading"), dict) else {}
        assets_cfg = self.settings.get("assets", {}) if isinstance(self.settings.get("assets"), dict) else {}
        candidate_lists = (
            trading_cfg.get("asset_universe"),
            trading_cfg.get("symbols"),
            trading_cfg.get("quant_universe"),
            assets_cfg.get("active_symbols"),
            assets_cfg.get("watchlist"),
        )
        for raw_list in candidate_lists:
            for raw in raw_list or []:
                raw_str = str(raw)
                if is_equity_cfd_symbol(raw_str):
                    _push(raw_str, active_eq)

        rss_list = list(active_eq)
        _, curated_canonical = load_curated_equity_universe_file()
        curated_tail: list[str] = []
        for sym in sorted(curated_canonical):
            _push(sym, curated_tail)

        all_earnings = (active_eq + curated_tail)[:max_earnings_tickers]
        if len(rss_list) < max_rss_tickers:
            needed = max_rss_tickers - len(rss_list)
            rss_list.extend(curated_tail[:needed])
        return all_earnings, rss_list[:max_rss_tickers]

    async def is_stale(
        self, *, now_utc: Optional[datetime] = None, max_age_hours: float = _DEFAULT_COOLDOWN_HOURS
    ) -> bool:
        """Return True when no EQ_EARN record was fetched within ``max_age_hours``."""
        now = now_utc or clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        latest = (
            await self.session.execute(
                select(func.max(EconomicCalendar.fetched_at)).where(func.upper(EconomicCalendar.currency) == "EQ_EARN")
            )
        ).scalar_one_or_none()
        if latest is None:
            return True
        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=UTC)
        return (now - latest) >= timedelta(hours=float(max_age_hours))

    async def _fetch_ticker_earnings(self, ticker: str, sem: asyncio.Semaphore) -> list[datetime]:
        async with sem:
            if self._earnings_fn is not None:
                try:
                    return await self._earnings_fn(ticker)
                except Exception as exc:
                    logger.debug(f"[EquityEarnings] Custom earnings_fn failed for {ticker}: {exc}")
                    return []
            try:
                async with asyncio.timeout(6.0):
                    return await asyncio.to_thread(_extract_yf_earnings_sync, ticker)
            except Exception as exc:
                logger.debug(f"[EquityEarnings] Timeout/error fetching earnings for {ticker}: {exc}")
                return []

    async def _fetch_ticker_rss_xml(self, ticker: str, sem: asyncio.Semaphore) -> Optional[str]:
        async with sem:
            if self._rss_fetch_fn is not None:
                try:
                    return await self._rss_fetch_fn(ticker)
                except Exception as exc:
                    logger.debug(f"[EquityEarnings] Custom rss_fetch_fn failed for {ticker}: {exc}")
                    return None
            yf_ticker = to_yfinance_equity_ticker(ticker)
            url = _YAHOO_TICKER_RSS_URL.format(ticker=urllib.parse.quote(yf_ticker))
            try:
                http_session = await HttpClientFactory.get_instance().get_public_session()
                async with asyncio.timeout(6.0):
                    async with http_session.get(url) as resp:
                        if resp.status == 200:
                            return await resp.text()
                        return None
            except Exception as exc:
                logger.debug(f"[EquityEarnings] Yahoo RSS fetch failed for {ticker}: {exc}")
                return None

    async def fetch_all(
        self,
        *,
        symbols: Optional[Sequence[str]] = None,
        force: bool = False,
        cooldown_hours: Optional[float] = None,
        max_earnings_tickers: Optional[int] = None,
        max_rss_tickers: Optional[int] = None,
        now_utc: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Refresh equity earnings dates and per-ticker Yahoo RSS catalyst news idempotently."""
        now = now_utc or clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)

        ds_cfg = self.settings.get("data_sources", {}) if isinstance(self.settings.get("data_sources"), dict) else {}
        eq_cfg = ds_cfg.get("equity_earnings", {}) if isinstance(ds_cfg.get("equity_earnings"), dict) else {}
        eff_cooldown = float(
            cooldown_hours if cooldown_hours is not None else eq_cfg.get("cooldown_hours", _DEFAULT_COOLDOWN_HOURS)
        )
        eff_max_earn = max(
            1,
            int(max_earnings_tickers if max_earnings_tickers is not None else eq_cfg.get("max_earnings_tickers", 303)),
        )
        eff_max_rss = max(0, int(max_rss_tickers if max_rss_tickers is not None else eq_cfg.get("max_rss_tickers", 30)))

        if not force and not await self.is_stale(now_utc=now, max_age_hours=eff_cooldown):
            return {"status": "cached_fresh_12h", "earnings_saved": 0, "news_saved": 0}

        earn_tickers, rss_tickers = self._resolve_target_symbols(
            symbols,
            max_earnings_tickers=eff_max_earn,
            max_rss_tickers=eff_max_rss,
        )
        if not earn_tickers:
            return {"status": "no_equity_symbols", "earnings_saved": 0, "news_saved": 0}

        earn_sem = asyncio.Semaphore(12)
        rss_sem = asyncio.Semaphore(8)

        unique_earn_yf = list(dict.fromkeys(to_yfinance_equity_ticker(t) for t in earn_tickers))
        earn_raw = await asyncio.gather(
            *(self._fetch_ticker_earnings(yf_t, earn_sem) for yf_t in unique_earn_yf),
        )
        earn_by_yf = dict(zip(unique_earn_yf, earn_raw, strict=True))

        unique_rss_yf = list(dict.fromkeys(to_yfinance_equity_ticker(t) for t in rss_tickers))
        rss_raw = (
            await asyncio.gather(*(self._fetch_ticker_rss_xml(yf_t, rss_sem) for yf_t in unique_rss_yf))
            if unique_rss_yf
            else []
        )
        rss_by_yf = dict(zip(unique_rss_yf, rss_raw, strict=True))

        earnings_events: list[dict[str, Any]] = []
        empty_earnings = 0
        for ticker in earn_tickers:
            dt_list = earn_by_yf[to_yfinance_equity_ticker(ticker)]
            if not dt_list:
                empty_earnings += 1
            for dt in dt_list:
                earnings_events.append(
                    {
                        "symbol": ticker,
                        "event_name": f"EARNINGS:{ticker}",
                        "event_time": dt,
                        "impact": "high",
                        "fetched_at": now,
                    }
                )

        news_items: list[dict[str, Any]] = []
        for ticker in rss_tickers:
            yf_t = to_yfinance_equity_ticker(ticker)
            xml_text = rss_by_yf[yf_t]
            if not xml_text:
                continue
            tags = f"USD,{ticker}" if yf_t == ticker else f"USD,{ticker},{yf_t}"
            meta = {"ticker": ticker} if yf_t == ticker else {"ticker": ticker, "yf_ticker": yf_t}
            parsed = feedparser.parse(xml_text)
            for entry in (parsed.entries or [])[:5]:
                title = str(entry.get("title") or "").strip()[:500]
                link = str(entry.get("link") or "").strip()[:1000]
                if not title or not link:
                    continue
                summary = str(entry.get("summary") or "").strip()
                pub_dt = _parse_entry_published_utc(entry, now)
                news_items.append(
                    {
                        "source": "yahoo_ticker_rss",
                        "title": title,
                        "summary": summary,
                        "url": link,
                        "published_at": pub_dt,
                        "currency_tags": tags,
                        "impact": _classify_headline_impact(title, summary),
                        "metadata_json": json.dumps(meta),
                        "fetched_at": now,
                    }
                )

        repo = SqlAlchemyMacroDataRepository(self.session)
        earnings_saved = await repo.upsert_equity_earnings_events(earnings_events, now_utc=now)
        news_saved = await repo.save_ticker_news_items(news_items)
        return {
            "status": "ok",
            "tickers_scanned": len(earn_tickers),
            "rss_scanned": len(rss_tickers),
            "empty_earnings_tickers": empty_earnings,
            "earnings_saved": earnings_saved,
            "news_saved": news_saved,
        }
