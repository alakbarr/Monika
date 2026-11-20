# ==============================================================================
# File: scrapers/news/rss_base.py
# ==============================================================================

from __future__ import annotations

from collections.abc import Iterable
from datetime import timezone
import logging
import re
from typing import List, Optional
import urllib.request

from bs4 import BeautifulSoup
from dateutil import parser as dateutil_parser
import lxml.etree as lxml_etree

from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import SSRFViolationError, validate_request_url
from monika.infrastructure.data_ingestion.scrapers.models import ScrapedNews, ScraperFetchError
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.RssNewsScraper")

_DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0"
_FALLBACK_UA = "curl/7.88.1"


class _TimeoutHandler(urllib.request.BaseHandler):
    """Enforces connection and read timeout on feedparser urllib opener."""

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout

    def http_request(self, req):
        req.timeout = self.timeout
        return req

    def https_request(self, req):
        req.timeout = self.timeout
        return req


def _normalize_published_ts(raw_published: str) -> str:
    if not raw_published:
        return ""
    try:
        parsed_dt = dateutil_parser.parse(str(raw_published))
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
        if ":" in str(raw_published):
            return parsed_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return str(raw_published)
    except Exception:
        return str(raw_published)


def _strip_html(raw_text: str) -> str:
    if not raw_text:
        return ""
    return BeautifulSoup(str(raw_text), "html.parser").get_text(" ", strip=True)[:1000]


def _local_tag(elem: object) -> str:
    tag = getattr(elem, "tag", "")
    if isinstance(tag, str) and "}" in tag:
        return tag.split("}", 1)[1]
    return str(tag)


def _find_child_text(parent: object, names: tuple[str, ...]) -> str:
    if not isinstance(parent, Iterable):
        return ""
    for child in parent:
        if not isinstance(child.tag, str):
            continue
        if _local_tag(child) in names:
            if _local_tag(child) == "link":
                href = child.attrib.get("href")
                if href:
                    return str(href).strip()
            txt = "".join(child.itertext()).strip()
            if txt:
                return txt
    return ""


class RssBaseScraper:
    """RSS/Atom scraper with SSRF protection, XXE-disabled XML parsing, and async pooled fetching."""

    def __init__(self, source_name: str, feed_url: str, headless: bool = True, timeout: float = 15.0):
        self.source_name = source_name
        self.feed_url = feed_url
        self.timeout = timeout

    def _sanitize_text(self, value: str) -> str:
        if not value:
            return ""
        return PromptInjectionScanner.sanitize_or_block(value, source=f"rss:{self.source_name}")

    def _build_news_item(self, title: str, url: str, raw_ts: str, summary_raw: str) -> ScrapedNews:
        clean_title = self._sanitize_text(str(title).strip())
        clean_summary = self._sanitize_text(_strip_html(summary_raw)) if summary_raw else ""
        return ScrapedNews(
            title=clean_title,
            url=str(url).strip(),
            source=f"RSS ({self.source_name})",
            timestamp=_normalize_published_ts(str(raw_ts)),
            summary=clean_summary,
        )

    def parse_xml_bytes(self, body: bytes, limit: int = 30) -> List[ScrapedNews]:
        """Parse RSS 2.0 or Atom XML bytes strictly with entity resolution and network disabled."""
        parser = lxml_etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        try:
            root = lxml_etree.fromstring(body, parser=parser)
        except lxml_etree.XMLSyntaxError as exc:
            raise ScraperFetchError(f"RSS {self.source_name} invalid XML payload: {exc}") from exc

        items_or_entries: list[object] = []
        root_name = _local_tag(root).lower()
        if root_name == "rss":
            for child in root:
                if isinstance(child.tag, str) and _local_tag(child) == "channel":
                    items_or_entries.extend(c for c in child if isinstance(c.tag, str) and _local_tag(c) == "item")
        elif root_name == "feed":
            items_or_entries.extend(c for c in root if isinstance(c.tag, str) and _local_tag(c) == "entry")
        else:
            items_or_entries.extend(
                el for el in root.iter() if isinstance(el.tag, str) and _local_tag(el) in ("item", "entry")
            )

        news_list: List[ScrapedNews] = []
        seen_urls: set[str] = set()
        for entry in items_or_entries:
            if len(news_list) >= limit:
                break
            url = _find_child_text(entry, ("link", "id"))
            title = _find_child_text(entry, ("title",))
            if not url or not title or url in seen_urls:
                continue
            seen_urls.add(url)
            raw_ts = _find_child_text(entry, ("published", "pubDate", "updated", "date"))
            summary_raw = _find_child_text(entry, ("summary", "description", "content"))
            news_list.append(self._build_news_item(title=title, url=url, raw_ts=raw_ts, summary_raw=summary_raw))
        return news_list

    async def afetch_news(
        self,
        limit: int = 30,
        fetch_full_text: bool = False,
        feed_url: Optional[str] = None,
    ) -> List[ScrapedNews]:
        """Fetch RSS/Atom feed asynchronously via Zero-Trust HttpClientFactory pool and XXE-safe XMLParser."""
        target_url = feed_url or self.feed_url
        if not target_url.startswith(("http://", "https://")):
            raise ScraperFetchError(f"Invalid RSS feed URL scheme: {target_url}")

        factory = HttpClientFactory.get_instance()
        try:
            status, _, body = await factory.fetch_public_url(
                target_url,
                headers={"User-Agent": _DEFAULT_UA, "Accept": "*/*"},
                timeout_seconds=self.timeout,
            )
            if status == 403:
                logger.info(f"RSS {self.source_name} got 403, retrying with fallback UA...")
                status, _, body = await factory.fetch_public_url(
                    target_url,
                    headers={"User-Agent": _FALLBACK_UA, "Accept": "*/*"},
                    timeout_seconds=self.timeout,
                )
        except SSRFViolationError as exc:
            raise ScraperFetchError(f"RSS {self.source_name} blocked by SSRF guard: {exc}") from exc
        except ScraperFetchError:
            raise
        except Exception as exc:
            raise ScraperFetchError(f"RSS {self.source_name} fetch failed: {exc}") from exc

        if status >= 400:
            raise ScraperFetchError(f"RSS {self.source_name} returned HTTP {status}")

        return self.parse_xml_bytes(body, limit=limit)

    def fetch_news(
        self,
        limit: int = 30,
        fetch_full_text: bool = False,
        feed_url: Optional[str] = None,
    ) -> List[ScrapedNews]:
        """Fetch news dari RSS feed secara sinkron dengan validasi SSRF."""
        target_url = feed_url or self.feed_url
        news_list: List[ScrapedNews] = []
        if not target_url.startswith(("http://", "https://")):
            logger.error(f"Invalid RSS feed URL scheme: {target_url}")
            return news_list

        try:
            validated_url = validate_request_url(target_url)
        except SSRFViolationError as exc:
            logger.error(f"RSS {self.source_name} blocked by SSRF policy: {exc}")
            return news_list

        try:
            import feedparser
        except ImportError:
            logger.error("feedparser is not installed. Run: pip install feedparser")
            return news_list

        try:
            logger.info(f"Fetching RSS feed from {self.source_name}...")
            feed = feedparser.parse(
                validated_url,
                agent=_DEFAULT_UA,
                request_headers={"User-Agent": _DEFAULT_UA, "Accept": "*/*"},
                handlers=[_TimeoutHandler(self.timeout)],
            )
            status = getattr(feed, "status", None)
            if isinstance(status, int) and status == 403:
                logger.info(f"RSS {self.source_name} got 403, retrying with fallback UA...")
                feed = feedparser.parse(
                    validated_url,
                    agent=_FALLBACK_UA,
                    request_headers={"User-Agent": _FALLBACK_UA, "Accept": "*/*"},
                    handlers=[_TimeoutHandler(self.timeout)],
                )
                status = getattr(feed, "status", None)

            if isinstance(status, int) and status >= 400:
                logger.warning(f"RSS {self.source_name} returned HTTP {status}")
                return news_list

            bozo_exc = getattr(feed, "bozo_exception", None)
            if getattr(feed, "bozo", 0) == 1 and bozo_exc is not None:
                exc_name = type(bozo_exc).__name__
                exc_str = str(bozo_exc).lower()
                is_benign_encoding_notice = (
                    exc_name in ("CharacterEncodingOverride", "NonXMLContentType")
                    or "declared as us-ascii, but parsed as utf-8" in exc_str
                )
                if is_benign_encoding_notice and getattr(feed, "entries", None):
                    logger.debug(f"RSS {self.source_name} benign feed parser notice: {bozo_exc}")
                else:
                    logger.warning(f"RSS {self.source_name} feed parser bozo exception: {bozo_exc}")

            seen_urls: set[str] = set()
            for entry in feed.entries:
                if len(news_list) >= limit:
                    break

                url = entry.get("link", "")
                title = entry.get("title", "")
                if not url or not title or url in seen_urls:
                    continue
                seen_urls.add(url)

                raw_published = entry.get(
                    "published", entry.get("pubDate", entry.get("updated", entry.get("date", "")))
                )
                summary = ""
                for field in ("summary", "description", "content"):
                    val = entry.get(field, "")
                    if isinstance(val, list):
                        val = val[0].get("value", "") if val else ""
                    if val:
                        summary = re.sub(r"<[^>]+>", "", str(val)).strip()[:1000]
                        break

                clean_title = self._sanitize_text(str(title).strip())
                clean_summary = self._sanitize_text(summary) if summary else ""
                news_list.append(
                    ScrapedNews(
                        title=clean_title,
                        url=str(url),
                        source=f"RSS ({self.source_name})",
                        timestamp=_normalize_published_ts(str(raw_published)),
                        summary=clean_summary,
                    )
                )

        except Exception as e:
            logger.error(f"Error parsing RSS feed {self.source_name}: {e}")
            return news_list

        return news_list

    def close(self):
        """No-op: RSS scraper tidak membuka resource yang perlu di-close."""
        pass
