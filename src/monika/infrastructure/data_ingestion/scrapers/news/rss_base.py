# ==============================================================================
# File: scrapers/news/rss_base.py
# ==============================================================================

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Sequence, Set as AbstractSet
from datetime import datetime, timezone
import logging
import re
from typing import Any, List, Optional
import urllib.request

from dateutil import parser as dateutil_parser
import lxml.etree as lxml_etree
import lxml.html as lxml_html

from monika.core.native.rust_bridge import strip_html_utf8
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import SSRFViolationError, validate_request_url
from monika.infrastructure.data_ingestion.scrapers.models import ScrapedNews, ScraperFetchError, ScraperRateLimitError
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.RssNewsScraper")

_DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0"
_FALLBACK_UA = "curl/7.88.1"
_TRANSIENT_HTTP_STATUSES = frozenset({500, 502, 503, 504})
_ANTIBOT_BODY_MARKERS: tuple[str, ...] = (
    "vercel security checkpoint",
    "cf-challenge",
    "challenge-platform",
    "just a moment...",
    "attention required! | cloudflare",
    "ddos-guard",
    "perimeterx",
    "px-captcha",
    "are you a robot",
    "verify you are human",
)
_TZINFOS: dict[str, int] = {
    "UTC": 0,
    "GMT": 0,
    "EST": -18000,
    "EDT": -14400,
    "CST": -21600,
    "CDT": -18000,
    "MST": -25200,
    "MDT": -21600,
    "PST": -28800,
    "PDT": -25200,
}


def _extract_error_snippet(body: bytes, max_len: int = 120) -> str:
    """Extract a concise, printable, single-line diagnostic snippet from an HTTP error body."""
    if not body:
        return ""
    text = body[:8192].decode("utf-8", errors="replace")
    text = re.sub(r"(?is)<(style|script)\b[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?is)<(style|script)\b[^>]*>.*$", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    cleaned = "".join(ch for ch in " ".join(text.split()) if ch.isprintable())
    return cleaned[:max_len]


def _is_antibot_challenge(status: int, content_type: str, body: bytes) -> bool:
    """Return True when HTTP 403/429/503 returns an HTML/JS anti-bot checkpoint page."""
    if status not in (403, 429, 503):
        return False
    sample = body[:4096].decode("utf-8", errors="replace").lower() if body else ""
    if any(marker in sample for marker in _ANTIBOT_BODY_MARKERS):
        return True
    return status == 429 and "text/html" in (content_type or "").lower()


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


def _parse_published_dt(raw_published: str) -> Optional[datetime]:
    """Parse an RSS/Atom timestamp string into a UTC-aware datetime, honoring US/GMT abbreviations."""
    if not raw_published:
        return None
    try:
        parsed_dt = dateutil_parser.parse(str(raw_published), tzinfos=_TZINFOS)
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
        return parsed_dt.astimezone(timezone.utc)
    except Exception:
        return None


def _normalize_published_ts(raw_published: str) -> str:
    if not raw_published:
        return ""
    parsed_dt = _parse_published_dt(str(raw_published))
    if parsed_dt is None:
        return str(raw_published)
    if ":" in str(raw_published):
        return parsed_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(raw_published)


def _strip_html(raw_text: str, max_chars: int = 1000) -> str:
    if not raw_text:
        return ""
    text = str(raw_text)
    if "<" not in text and "&" not in text:
        return " ".join(text.split())[:max_chars]
    native = strip_html_utf8(text, max_chars)
    if native is not None:
        return native
    try:
        parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
        doc = lxml_html.fromstring(f"<div>{text}</div>", parser=parser)
        cleaned = " ".join(" ".join(chunk.split()) for chunk in doc.itertext() if chunk.strip())
        return cleaned[:max_chars]
    except Exception:
        return " ".join(re.sub(r"<[^>]+>", " ", text).split())[:max_chars]


def _local_tag(elem: object) -> str:
    tag = getattr(elem, "tag", "")
    if isinstance(tag, str) and "}" in tag:
        return tag.split("}", 1)[1]
    return str(tag)


def _find_child_text(parent: object, names: tuple[str, ...], *, longest: bool = False) -> str:
    if not isinstance(parent, Iterable):
        return ""
    best = ""
    for child in parent:
        if not isinstance(child.tag, str):
            continue
        if _local_tag(child) in names:
            if not longest and _local_tag(child) == "link":
                href = child.attrib.get("href")
                if href:
                    return str(href).strip()
            txt = "".join(child.itertext()).strip()
            if txt:
                if not longest:
                    return txt
                if len(txt) > len(best):
                    best = txt
    return best


class RssBaseScraper:
    """RSS/Atom scraper with SSRF protection, XXE-disabled XML parsing, multi-feed support, and staleness tracking."""

    def __init__(
        self,
        source_name: str,
        feed_url: str,
        headless: bool = True,
        timeout: float = 15.0,
        user_agent: Optional[str] = None,
        fallback_urls: Sequence[str] = (),
        extra_feed_urls: Sequence[str] = (),
        stale_threshold_days: int = 14,
        settings: Optional[dict[str, Any]] = None,
        decision_client: Any = None,
    ):
        self.source_name = source_name
        self.feed_url = feed_url
        self.fallback_urls: tuple[str, ...] = tuple(fallback_urls)
        self.extra_feed_urls: tuple[str, ...] = tuple(extra_feed_urls)
        self.stale_threshold_days = max(1, int(stale_threshold_days))
        self.timeout = timeout
        self.primary_ua = user_agent or _DEFAULT_UA
        self.fallback_ua = _DEFAULT_UA if self.primary_ua == _FALLBACK_UA else _FALLBACK_UA
        self.last_newest_item_at: Optional[datetime] = None
        self.is_stale_feed: bool = False
        self.settings = settings
        self.decision_client = decision_client

    async def _apply_semantic_tier2_items(self, items: List[ScrapedNews]) -> List[ScrapedNews]:
        """Run optional Tier-2 semantic injection scan across async RSS items."""
        if not items:
            return items
        if self.decision_client is None and not (isinstance(self.settings, dict) and self.settings.get("llm")):
            return items
        if not PromptInjectionScanner.semantic_tier2_enabled(self.settings):
            return items
        from monika.domain.ports.runtime_ports import resolve_native_decision_client

        dec_client = resolve_native_decision_client(
            settings=self.settings,
            primary_client=self.decision_client,
            gateway_role="decision_news_realtime",
            task_role="decision_news_realtime",
        )
        if dec_client is None:
            return items
        source_tag = f"rss:{self.source_name}"
        verdicts = await PromptInjectionScanner.ascan_semantic_batch(
            [{"title": item.title, "summary": item.summary} for item in items],
            client=dec_client,
            settings=self.settings,
            source=source_tag,
            chunk_size=12,
        )
        scanned: List[ScrapedNews] = []
        for item, verdict in zip(items, verdicts):
            if not verdict["is_safe"]:
                names = ", ".join(verdict["detected_patterns"])
                blocked = (
                    f"[BLOCKED: Data from '{source_tag}' contained potential injection/manipulation "
                    f"patterns ({names}). Content not loaded to protect execution safety.]"
                )
                scanned.append(
                    ScrapedNews(
                        title=blocked,
                        url=item.url,
                        source=item.source,
                        timestamp=item.timestamp,
                        summary=blocked,
                        full_content=blocked,
                    )
                )
            else:
                scanned.append(item)
        return scanned

    def _record_feed_freshness(self, raw_timestamps: Iterable[str]) -> None:
        newest = self.last_newest_item_at
        for raw_ts in raw_timestamps:
            dt = _parse_published_dt(raw_ts)
            if dt is not None and (newest is None or dt > newest):
                newest = dt
        if newest is not None:
            self.last_newest_item_at = newest
            age_seconds = (datetime.now(timezone.utc) - newest).total_seconds()
            self.is_stale_feed = age_seconds > float(self.stale_threshold_days) * 86400.0

    def _sanitize_text(self, value: str) -> str:
        if not value:
            return ""
        return PromptInjectionScanner.sanitize_or_block(value, source=f"rss:{self.source_name}")

    def _build_news_item(self, title: str, url: str, raw_ts: str, summary_raw: str) -> ScrapedNews:
        clean_title = self._sanitize_text(str(title).strip())
        clean_full = self._sanitize_text(_strip_html(summary_raw, max_chars=20_000)) if summary_raw else ""
        clean_summary = clean_full[:1200]
        return ScrapedNews(
            title=clean_title,
            url=str(url).strip(),
            source=f"RSS ({self.source_name})",
            timestamp=_normalize_published_ts(str(raw_ts)),
            summary=clean_summary,
            full_content=clean_full or None,
        )

    def extract_xml_candidates(self, body: bytes, limit: int = 30) -> list[tuple[str, str, str, str]]:
        """Extract unique `(url, title, raw_ts, summary_raw)` entries via hardened XXE-safe XML parser."""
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

        candidates: list[tuple[str, str, str, str]] = []
        seen_urls: set[str] = set()
        for entry in items_or_entries:
            if len(candidates) >= limit:
                break
            url = _find_child_text(entry, ("link", "id"))
            title = _find_child_text(entry, ("title",))
            if not url or not title or url in seen_urls:
                continue
            seen_urls.add(url)
            raw_ts = _find_child_text(entry, ("published", "pubDate", "updated", "date"))
            summary_raw = _find_child_text(entry, ("encoded", "content", "description", "summary"), longest=True)
            candidates.append((url, title, raw_ts, summary_raw))
        return candidates

    def build_news_items(
        self,
        candidates: Sequence[tuple[str, str, str, str]],
        *,
        skip_urls: Optional[AbstractSet[str]] = None,
    ) -> List[ScrapedNews]:
        """Convert extracted RSS entries to `ScrapedNews`, discarding known URLs before HTML/NLP scanning."""
        news_list: List[ScrapedNews] = []
        for url, title, raw_ts, summary_raw in candidates:
            clean_url = str(url).strip()
            if skip_urls is not None and (url in skip_urls or clean_url in skip_urls):
                continue
            news_list.append(self._build_news_item(title=title, url=clean_url, raw_ts=raw_ts, summary_raw=summary_raw))
        return news_list

    def parse_xml_bytes(
        self,
        body: bytes,
        limit: int = 30,
        *,
        skip_urls: Optional[AbstractSet[str]] = None,
    ) -> List[ScrapedNews]:
        """Parse RSS 2.0 or Atom XML bytes strictly with entity resolution and network disabled."""
        candidates = self.extract_xml_candidates(body, limit=limit)
        self._record_feed_freshness(c[2] for c in candidates if c[2])
        return self.build_news_items(candidates, skip_urls=skip_urls)

    async def _afetch_single_url(
        self,
        factory: HttpClientFactory,
        target_url: str,
        *,
        limit: int,
        url_dedup_fn: Optional[Callable[[Sequence[str]], Awaitable[AbstractSet[str]]]],
    ) -> List[ScrapedNews]:
        if not target_url.startswith(("http://", "https://")):
            raise ScraperFetchError(f"Invalid RSS feed URL scheme: {target_url}")

        try:
            status, content_type, body = await factory.fetch_public_url(
                target_url,
                headers={"User-Agent": self.primary_ua, "Accept": "*/*"},
                timeout_seconds=self.timeout,
                use_conditional_cache=True,
            )
            is_antibot = _is_antibot_challenge(status, content_type, body)
            if status == 403 and not is_antibot:
                logger.info(f"RSS {self.source_name} got 403, retrying with fallback UA...")
                status, content_type, body = await factory.fetch_public_url(
                    target_url,
                    headers={"User-Agent": self.fallback_ua, "Accept": "*/*"},
                    timeout_seconds=self.timeout,
                    use_conditional_cache=True,
                )
                is_antibot = _is_antibot_challenge(status, content_type, body)
            elif status in _TRANSIENT_HTTP_STATUSES and not is_antibot:
                logger.info(f"RSS {self.source_name} got HTTP {status}, retrying once after brief backoff...")
                await asyncio.sleep(0.25)
                status, content_type, body = await factory.fetch_public_url(
                    target_url,
                    headers={"User-Agent": self.primary_ua, "Accept": "*/*"},
                    timeout_seconds=self.timeout,
                    use_conditional_cache=True,
                )
                is_antibot = _is_antibot_challenge(status, content_type, body)
        except SSRFViolationError as exc:
            raise ScraperFetchError(f"RSS {self.source_name} blocked by SSRF guard: {exc}") from exc
        except ScraperFetchError:
            raise
        except Exception as exc:
            exc_detail = f"{type(exc).__name__}: {exc}" if str(exc).strip() else type(exc).__name__
            raise ScraperFetchError(f"RSS {self.source_name} fetch failed: {exc_detail}") from exc

        if status == 304:
            logger.debug(f"RSS {self.source_name}: 304 Not Modified (in-memory conditional cache hit)")
            return []

        if status >= 400:
            snippet = _extract_error_snippet(body)
            detail = f" ({snippet})" if snippet else ""
            if status == 429 or is_antibot:
                raise ScraperRateLimitError(
                    f"RSS {self.source_name} returned HTTP {status}{detail}",
                    status_code=status,
                    is_antibot_challenge=is_antibot,
                )
            raise ScraperFetchError(f"RSS {self.source_name} returned HTTP {status}{detail}")

        candidates = await asyncio.to_thread(self.extract_xml_candidates, body, limit=limit)
        if not candidates:
            return []

        self._record_feed_freshness(c[2] for c in candidates if c[2])
        skip_urls = await url_dedup_fn([c[0] for c in candidates]) if url_dedup_fn is not None else None
        items = await asyncio.to_thread(self.build_news_items, candidates, skip_urls=skip_urls)
        return await self._apply_semantic_tier2_items(items)

    async def afetch_news(
        self,
        limit: int = 30,
        fetch_full_text: bool = False,
        feed_url: Optional[str] = None,
        *,
        url_dedup_fn: Optional[Callable[[Sequence[str]], Awaitable[AbstractSet[str]]]] = None,
    ) -> List[ScrapedNews]:
        """Fetch RSS/Atom feed(s) asynchronously via Zero-Trust HttpClientFactory pool, 304 cache, and lxml."""
        self.last_newest_item_at = None
        self.is_stale_feed = False
        urls = [feed_url] if feed_url else [self.feed_url, *self.extra_feed_urls]
        factory = HttpClientFactory.get_instance()

        if len(urls) == 1:
            fallbacks = () if feed_url else self.fallback_urls
            try:
                return await self._afetch_single_url(
                    factory,
                    urls[0],
                    limit=limit,
                    url_dedup_fn=url_dedup_fn,
                )
            except ScraperFetchError as primary_exc:
                if not fallbacks:
                    raise
                logger.warning(f"RSS {self.source_name} primary source failed ({primary_exc}), trying fallback URL...")
                last_exc = primary_exc
                for fb_url in fallbacks:
                    try:
                        return await self._afetch_single_url(
                            factory,
                            fb_url,
                            limit=limit,
                            url_dedup_fn=url_dedup_fn,
                        )
                    except ScraperFetchError as fb_exc:
                        last_exc = fb_exc
                raise last_exc from primary_exc

        per_feed_limit = max(5, limit // len(urls))
        all_news: List[ScrapedNews] = []
        seen_urls: set[str] = set()
        succeeded_any = False
        last_exc_multi: Optional[ScraperFetchError] = None
        for target_url in urls:
            try:
                items = await self._afetch_single_url(
                    factory,
                    target_url,
                    limit=per_feed_limit,
                    url_dedup_fn=url_dedup_fn,
                )
                succeeded_any = True
                for item in items:
                    if item.url not in seen_urls:
                        seen_urls.add(item.url)
                        all_news.append(item)
            except ScraperFetchError as exc:
                last_exc_multi = exc
                logger.warning(f"RSS {self.source_name} sub-feed {target_url} failed: {exc}")
        if not succeeded_any and last_exc_multi is not None:
            raise last_exc_multi
        return all_news[:limit]

    def _fetch_news_single(self, target_url: str, limit: int) -> tuple[bool, List[ScrapedNews]]:
        news_list: List[ScrapedNews] = []
        if not target_url.startswith(("http://", "https://")):
            logger.error(f"Invalid RSS feed URL scheme: {target_url}")
            return False, news_list

        try:
            validated_url = validate_request_url(target_url)
        except SSRFViolationError as exc:
            logger.error(f"RSS {self.source_name} blocked by SSRF policy: {exc}")
            return False, news_list

        try:
            import feedparser
        except ImportError:
            logger.error("feedparser is not installed. Run: pip install feedparser")
            return False, news_list

        try:
            logger.info(f"Fetching RSS feed from {self.source_name}...")
            feed = feedparser.parse(
                validated_url,
                agent=self.primary_ua,
                request_headers={"User-Agent": self.primary_ua, "Accept": "*/*"},
                handlers=[_TimeoutHandler(self.timeout)],
            )
            status = getattr(feed, "status", None)
            if isinstance(status, int) and status == 403:
                logger.info(f"RSS {self.source_name} got 403, retrying with fallback UA...")
                feed = feedparser.parse(
                    validated_url,
                    agent=self.fallback_ua,
                    request_headers={"User-Agent": self.fallback_ua, "Accept": "*/*"},
                    handlers=[_TimeoutHandler(self.timeout)],
                )
                status = getattr(feed, "status", None)

            if isinstance(status, int) and status >= 400:
                logger.warning(f"RSS {self.source_name} returned HTTP {status}")
                return False, news_list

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
            raw_timestamps: list[str] = []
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
                if raw_published:
                    raw_timestamps.append(str(raw_published))
                best_raw = ""
                for field in ("content", "summary", "description"):
                    val = entry.get(field, "")
                    if isinstance(val, list):
                        val = val[0].get("value", "") if val else ""
                    val_str = str(val) if val else ""
                    if len(val_str) > len(best_raw):
                        best_raw = val_str
                full_text = _strip_html(best_raw, max_chars=20_000) if best_raw else ""

                clean_title = self._sanitize_text(str(title).strip())
                clean_full = self._sanitize_text(full_text) if full_text else ""
                clean_summary = clean_full[:1200]
                news_list.append(
                    ScrapedNews(
                        title=clean_title,
                        url=str(url),
                        source=f"RSS ({self.source_name})",
                        timestamp=_normalize_published_ts(str(raw_published)),
                        summary=clean_summary,
                        full_content=clean_full or None,
                    )
                )
            if raw_timestamps:
                self._record_feed_freshness(raw_timestamps)

        except Exception as e:
            logger.error(f"Error parsing RSS feed {self.source_name}: {e}")
            return False, news_list

        return True, news_list

    def fetch_news(
        self,
        limit: int = 30,
        fetch_full_text: bool = False,
        feed_url: Optional[str] = None,
    ) -> List[ScrapedNews]:
        """Fetch news dari RSS feed secara sinkron dengan validasi SSRF."""
        self.last_newest_item_at = None
        self.is_stale_feed = False
        urls = [feed_url] if feed_url else [self.feed_url, *self.extra_feed_urls]
        if len(urls) == 1:
            fallbacks = () if feed_url else self.fallback_urls
            ok, items = self._fetch_news_single(urls[0], limit)
            if ok or not fallbacks:
                return items
            for fb_url in fallbacks:
                fb_ok, fb_items = self._fetch_news_single(fb_url, limit)
                if fb_ok:
                    return fb_items
            return []

        per_feed_limit = max(5, limit // len(urls))
        all_news: List[ScrapedNews] = []
        seen_urls: set[str] = set()
        for target_url in urls:
            ok, items = self._fetch_news_single(target_url, per_feed_limit)
            if not ok:
                continue
            for item in items:
                if item.url not in seen_urls:
                    seen_urls.add(item.url)
                    all_news.append(item)
        return all_news[:limit]

    def close(self):
        """No-op: RSS scraper tidak membuka resource yang perlu di-close."""
        pass
