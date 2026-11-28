# ==============================================================================
# File: scrapers/news/kitco_news.py
# ==============================================================================

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import logging
import re
from typing import Any, List, Optional
from zoneinfo import ZoneInfo

from dateutil import parser as dateutil_parser
import lxml.etree as lxml_etree
import lxml.html as lxml_html

from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import SSRFViolationError
from monika.infrastructure.data_ingestion.scrapers.models import ScrapedNews, ScraperFetchError
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.KitcoNewsScraper")

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
_RELATIVE_TIME_RE = re.compile(r"(\d+)\s*(hour|min|minute|day|sec|second)s?\s*ago", re.IGNORECASE)
_EASTERN_TZ = ZoneInfo("America/New_York")


def _parse_kitco_timestamp(raw_time_str: str, now_utc: datetime) -> str:
    if not raw_time_str:
        return now_utc.isoformat()
    match = _RELATIVE_TIME_RE.search(raw_time_str)
    if match:
        val, unit = int(match.group(1)), match.group(2).lower()
        if "min" in unit:
            return (now_utc - timedelta(minutes=val)).isoformat()
        if "hour" in unit:
            return (now_utc - timedelta(hours=val)).isoformat()
        if "day" in unit:
            return (now_utc - timedelta(days=val)).isoformat()
        return (now_utc - timedelta(seconds=val)).isoformat()
    try:
        parsed = dateutil_parser.parse(raw_time_str)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_EASTERN_TZ)
        return parsed.astimezone(timezone.utc).isoformat()
    except Exception:
        return now_utc.isoformat()


def _iter_article_dicts(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    stack: list[Any] = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            url_val = cur.get("url") or cur.get("urlAlias") or cur.get("href")
            title_val = cur.get("title") or cur.get("headline")
            if isinstance(url_val, str) and "/news/article/" in url_val and isinstance(title_val, str) and title_val:
                found.append(cur)
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return found


class KitcoNewsScraper:
    """HTTP-first Kitco Commodities News scraper powered by HttpClientFactory and lxml."""

    def __init__(self, headless: bool = True, lazy: bool = True, timeout: float = 15.0) -> None:
        self.headless = headless
        self.lazy = lazy
        self.timeout = timeout
        self.target_url = "https://www.kitco.com/news/category/commodities"
        self.is_closed = False

    def close(self) -> None:
        """Mark scraper closed (no browser process held)."""
        self.is_closed = True

    def _parse_html_bytes(self, body: bytes, limit: int = 30) -> List[ScrapedNews]:
        if not body or not body.strip():
            return []

        try:
            doc = lxml_html.fromstring(body)
        except (lxml_etree.ParserError, ValueError) as exc:
            logger.warning(f"Failed to parse Kitco HTML: {exc}")
            return []

        news_list: List[ScrapedNews] = []
        seen_urls: set[str] = set()
        now_utc = datetime.now(timezone.utc)

        for link in doc.xpath('//a[contains(@href, "/news/article/")]'):
            if getattr(self, "is_closed", False) or len(news_list) >= limit:
                break

            href = str(link.attrib.get("href") or "").strip()
            parts = [line.strip() for chunk in link.itertext() for line in chunk.splitlines() if line.strip()]
            joined_text = "\n".join(parts)
            if not href or len(joined_text) <= 20:
                continue

            full_url = href if href.startswith("http") else f"https://www.kitco.com{href}"
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)

            raw_title = parts[0]
            raw_summary = parts[1] if len(parts) > 1 else ""
            raw_time_str = parts[-1] if len(parts) > 2 else ""

            actual_title = PromptInjectionScanner.sanitize_or_block(raw_title, source="kitco_news")
            summary = PromptInjectionScanner.sanitize_or_block(raw_summary, source="kitco_news") if raw_summary else ""
            time_str = _parse_kitco_timestamp(raw_time_str, now_utc)

            news_list.append(
                ScrapedNews(
                    title=actual_title,
                    url=full_url,
                    source="Kitco News",
                    timestamp=time_str,
                    summary=summary,
                )
            )

        if not news_list and not getattr(self, "is_closed", False):
            news_list = self._extract_from_next_data(doc, seen_urls=seen_urls, limit=limit, now_utc=now_utc)

        return news_list

    def _extract_from_next_data(
        self,
        doc: Any,
        *,
        seen_urls: set[str],
        limit: int,
        now_utc: datetime,
    ) -> List[ScrapedNews]:
        scripts = doc.xpath('//script[@id="__NEXT_DATA__"]/text()')
        if not scripts:
            return []
        try:
            payload = json.loads(str(scripts[0]))
        except Exception:
            return []

        news_list: List[ScrapedNews] = []
        for item in _iter_article_dicts(payload):
            if getattr(self, "is_closed", False) or len(news_list) >= limit:
                break
            href = str(item.get("url") or item.get("urlAlias") or item.get("href") or "").strip()
            raw_title = str(item.get("title") or item.get("headline") or "").strip()
            if len(raw_title) <= 20:
                continue
            full_url = href if href.startswith("http") else f"https://www.kitco.com{href}"
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)

            raw_summary = str(item.get("summary") or item.get("teaser") or item.get("description") or "").strip()
            raw_time_str = str(item.get("createdAt") or item.get("updatedAt") or item.get("date") or "").strip()

            actual_title = PromptInjectionScanner.sanitize_or_block(raw_title, source="kitco_news")
            summary = PromptInjectionScanner.sanitize_or_block(raw_summary, source="kitco_news") if raw_summary else ""
            time_str = _parse_kitco_timestamp(raw_time_str, now_utc)

            news_list.append(
                ScrapedNews(
                    title=actual_title,
                    url=full_url,
                    source="Kitco News",
                    timestamp=time_str,
                    summary=summary,
                )
            )
        return news_list

    async def afetch_news(
        self,
        limit: int = 30,
        raise_on_error: bool = False,
        http_factory: Optional[HttpClientFactory] = None,
    ) -> List[ScrapedNews]:
        """Fetch Kitco commodities news asynchronously via SSRF-safe HttpClientFactory and lxml."""
        if getattr(self, "is_closed", False):
            return []

        factory = http_factory if http_factory is not None else HttpClientFactory.get_instance()
        try:
            status, _, body = await factory.fetch_public_url(
                self.target_url,
                headers=dict(_DEFAULT_HEADERS),
                timeout_seconds=self.timeout,
            )
        except SSRFViolationError as exc:
            msg = f"Kitco news blocked by SSRF guard: {exc}"
            logger.warning(msg)
            if raise_on_error:
                raise ScraperFetchError(msg) from exc
            return []
        except Exception as exc:
            msg = f"Kitco news fetch failed: {exc}"
            logger.warning(msg)
            if raise_on_error:
                raise ScraperFetchError(msg) from exc
            return []

        if status >= 400:
            msg = f"Kitco news returned HTTP {status}"
            logger.warning(msg)
            if raise_on_error:
                raise ScraperFetchError(msg)
            return []

        news_list = self._parse_html_bytes(body, limit=limit)
        logger.info(f"Fetched {len(news_list)} news from Kitco.")
        return news_list

    def fetch_news(self, limit: int = 30, raise_on_error: bool = False) -> List[ScrapedNews]:
        """Synchronous wrapper around `afetch_news` using an isolated local HttpClientFactory."""
        if getattr(self, "is_closed", False):
            return []

        async def _run_and_close() -> List[ScrapedNews]:
            local_factory = HttpClientFactory()
            try:
                return await self.afetch_news(
                    limit=limit,
                    raise_on_error=raise_on_error,
                    http_factory=local_factory,
                )
            finally:
                close_all = getattr(local_factory, "close_all", None)
                if callable(close_all):
                    res = close_all()
                    if asyncio.iscoroutine(res):
                        await res

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_run_and_close())

        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, _run_and_close()).result()
