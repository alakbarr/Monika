# ==============================================================================
# File: scrapers/news/tradingview_news.py
# ==============================================================================

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
import threading
from typing import Any, List, Optional

import lxml.html as lxml_html

from monika.core.paths import get_data_dir
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import SSRFViolationError, async_validate_request_url
from monika.core.serialization import fast_json
from monika.infrastructure.browser.playwright_controller import DEFAULT_BLOCK_TYPES, get_playwright_browser_controller
from monika.infrastructure.browser.stealth_helpers import normalize_playwright_cookies, run_coro_sync
from monika.infrastructure.data_ingestion.scrapers.models import ScrapedNews, ScraperFetchError
from monika.infrastructure.network.http_client_factory import HttpClientFactory, fetch_public_url_sync

logger = logging.getLogger("TradingAgent.TradingViewNewsScraper")

_MAX_API_BYTES = 2 * 1024 * 1024
_TV_BROWSER_WAIT_SEL = (
    '[data-qa-id="news-headline-card"], [data-name="news-headline-card"], '
    'a[href*="/news/"], article, [data-qa-id="empty-state-cards"]'
)


def _parse_tv_browser_html(html: str, limit: int) -> list[dict[str, str]]:
    """Extract and sanitize TradingView headline cards from rendered HTML via hardened lxml."""
    if not html or not str(html).strip() or limit <= 0:
        return []
    try:
        parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
        doc = lxml_html.fromstring(str(html), parser=parser)
    except Exception:
        return []

    articles = doc.xpath(
        './/*[@data-qa-id="news-headline-card" or @data-name="news-headline-card"] '
        '| .//a[contains(@href, "/news/")] | .//article'
    )
    now_iso = datetime.now(timezone.utc).isoformat()
    out: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for art in articles:
        if len(out) >= limit:
            break
        href = (art.get("href") or "").strip()
        if not href:
            anc = art.xpath("./ancestor::a[@href][1] | .//a[@href][1]")
            if anc:
                href = (anc[0].get("href") or "").strip()
        title_els = art.xpath('.//*[@data-qa-id="news-headline-title"]')
        raw_title = (
            " ".join(" ".join(t.split()) for t in title_els[0].itertext() if t.strip())
            if title_els
            else " ".join(" ".join(t.split()) for t in art.itertext() if t.strip())
        )
        if not href or len(raw_title) <= 15:
            continue
        full_url = href if href.startswith("http") else f"https://www.tradingview.com{href}"
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        time_els = art.xpath(".//relative-time[@event-time]")
        ts = (time_els[0].get("event-time") or now_iso) if time_els else now_iso

        body_els = art.xpath(
            './/*[@data-qa-id="news-headline-description" or @data-qa-id="news-headline-body"] | .//p | .//span'
        )
        raw_snippet = " ".join(" ".join(t.split()) for t in body_els[0].itertext() if t.strip()) if body_els else ""
        clean_title = PromptInjectionScanner.sanitize_or_block(raw_title, source="tradingview_news")
        clean_snippet = (
            PromptInjectionScanner.sanitize_or_block(raw_snippet, source="tradingview_news")
            if raw_snippet
            else clean_title
        )
        out.append({"title": clean_title, "url": full_url, "timestamp": ts, "snippet": clean_snippet})
    return out


def _extract_tv_article_paragraphs(html: str) -> str:
    """Extract and sanitize article paragraphs from fetched TradingView news HTML."""
    if not html or not str(html).strip():
        return ""
    try:
        parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
        doc = lxml_html.fromstring(str(html), parser=parser)
    except Exception:
        return ""
    paragraphs = [
        txt
        for p in doc.xpath(".//p")
        if len(txt := " ".join(" ".join(c.split()) for c in p.itertext() if c.strip())) > 20
    ]
    if not paragraphs:
        return ""
    return PromptInjectionScanner.sanitize_or_block("\n\n".join(paragraphs), source="tradingview_news")


class TradingViewNewsScraper:
    """TradingView financial news scraper: HTTP-API first with gated dormant stealth Playwright fallback."""

    _HTTP_FAILURE_LOCK = threading.Lock()
    _CONSECUTIVE_HTTP_FAILURES: int = 0
    _BROWSER_FALLBACK_FAILURE_THRESHOLD: int = 3

    def __init__(
        self,
        headless=True,
        profile_name="tradingview",
        watchlist_id: Optional[str] = None,
        settings: Optional[dict] = None,
        lazy: bool = True,
    ):
        self.headless = headless
        self.profile_name = profile_name
        self.lazy = lazy
        self.is_closed = False
        self.browser_pid: Optional[int] = None
        wl_id = watchlist_id
        if not wl_id and settings:
            wl_id = settings.get("scraping", {}).get("tradingview_watchlist_id") or settings.get("scrapers", {}).get(
                "tradingview_watchlist_id"
            )
        if not wl_id:
            wl_id = os.getenv("TRADINGVIEW_WATCHLIST_ID", "336110995")

        self.watchlist_id = str(wl_id).strip() if wl_id else ""
        if self.watchlist_id:
            self.target_url = f"https://www.tradingview.com/news-flow/?watchlist={self.watchlist_id}"
        else:
            self.target_url = "https://www.tradingview.com/news-flow/"
        self._cookies_injected = False

    def __enter__(self) -> "TradingViewNewsScraper":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        self.is_closed = True

    @classmethod
    def reset_http_failure_count(cls) -> None:
        """Reset consecutive HTTP API failure counter."""
        with cls._HTTP_FAILURE_LOCK:
            cls._CONSECUTIVE_HTTP_FAILURES = 0

    @classmethod
    def _record_http_failure(cls) -> int:
        with cls._HTTP_FAILURE_LOCK:
            cls._CONSECUTIVE_HTTP_FAILURES += 1
            return cls._CONSECUTIVE_HTTP_FAILURES

    def _find_session_file(self) -> Optional[str]:
        candidate_paths = [
            str(get_data_dir() / "sessions" / "tv_session.json"),
            os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                "data",
                "sessions",
                "tv_session.json",
            ),
        ]
        try:
            return next((p for p in candidate_paths if os.path.exists(p)), None)
        except Exception as e:
            logger.debug(f"Session file lookup exception: {e}")
            return None

    def _requires_authenticated_browser(self) -> bool:
        return bool(self.watchlist_id) and (self._cookies_injected or self._find_session_file() is not None)

    def _load_tradingview_cookies(self) -> list[dict[str, Any]]:
        """Load and normalize TradingView session cookies with strict English locale cookies."""
        session_file = self._find_session_file()
        if session_file is None:
            return []
        try:
            with open(session_file, "rb") as f:
                raw_cookies = fast_json.loads(f.read())
            norm = normalize_playwright_cookies(raw_cookies, default_domain=".tradingview.com")
            norm.extend(
                [
                    {"name": "locale", "value": "en", "domain": ".tradingview.com", "path": "/", "secure": True},
                    {"name": "lang", "value": "en", "domain": ".tradingview.com", "path": "/", "secure": True},
                ]
            )
            self._cookies_injected = True
            logger.info("TradingView cookies prepared cleanly (en enforced).")
            return norm
        except Exception as e:
            logger.warning(f"Failed to load TradingView cookies: {e}")
            return []

    def _save_to_jsonl(self, news_items: list[dict[str, Any]]) -> None:
        """Menyimpan item berita ke file jsonl di DATA_DIR secara inkremental."""
        if not news_items:
            return
        try:
            out_dir = get_data_dir() / "news"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_file = out_dir / "tradingview.jsonl"
            with open(out_file, "a", encoding="utf-8") as f:
                for item in news_items:
                    f.write(fast_json.dumps(item) + "\n")
        except Exception as e:
            logger.debug(f"Failed to append TradingView news to jsonl: {e}")

    @staticmethod
    def _map_related_symbols_to_tags(raw_symbols: Any) -> Optional[str]:
        """Map TradingView relatedSymbols payload to canonical comma-separated currency/asset tags."""
        if not isinstance(raw_symbols, list) or not raw_symbols:
            return None
        fiat_codes = {"USD", "EUR", "GBP", "JPY", "AUD", "CHF", "CAD", "NZD"}
        tags: list[str] = []

        def _add_tag(tag: str) -> None:
            if tag not in tags:
                tags.append(tag)

        for sym_entry in raw_symbols:
            sym_val = sym_entry.get("symbol", "") if isinstance(sym_entry, dict) else sym_entry
            if not isinstance(sym_val, str) or not sym_val.strip():
                continue
            ticker = sym_val.strip().upper().split(":")[-1]
            if any(tok in ticker for tok in ("XAU", "GOLD", "GC1!")):
                _add_tag("XAU")
            if any(tok in ticker for tok in ("USOIL", "UKOIL", "CL1!", "WTI", "BRENT", "XTI", "XBR")):
                _add_tag("XTI")
            if any(tok in ticker for tok in ("BTC", "ETH", "SOL", "CRYPTO")):
                _add_tag("BTC")
            if "DXY" in ticker:
                _add_tag("USD")
            if len(ticker) == 6 and ticker[:3] in fiat_codes and ticker[3:] in fiat_codes:
                _add_tag(ticker[:3])
                _add_tag(ticker[3:])
        return ",".join(tags) if tags else None

    @staticmethod
    def _dedup_raw_items(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Deduplicate raw TradingView API item dicts by story URL/path and sort newest-first."""
        seen: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            story_path = str(it.get("storyPath") or it.get("url") or "").strip()
            full_url = (
                story_path
                if story_path.startswith("http")
                else (f"https://www.tradingview.com{story_path}" if story_path else "")
            )
            key = full_url or str(it.get("id") or it.get("title") or it.get("headline") or "").strip()
            if not key or key in seen:
                continue
            seen.add(key)
            deduped.append(it)
        deduped.sort(
            key=lambda x: float(x["published"]) if isinstance(x.get("published"), (int, float)) else 0.0, reverse=True
        )
        return deduped

    @staticmethod
    def _parse_api_items(payload: Any) -> list[dict[str, Any]]:
        raw_items = payload.get("items", []) if isinstance(payload, dict) else []
        if not isinstance(raw_items, list) or not raw_items:
            return []

        news_items: list[dict[str, Any]] = []
        now_iso = datetime.now(timezone.utc).isoformat()
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            raw_title = (it.get("title") or it.get("headline") or "").strip()
            if not raw_title:
                continue
            title = PromptInjectionScanner.sanitize_or_block(raw_title, source="tradingview_news")
            story_path = it.get("storyPath") or it.get("url") or ""
            full_url = story_path if story_path.startswith("http") else f"https://www.tradingview.com{story_path}"
            pub = it.get("published")
            if isinstance(pub, (int, float)):
                ts_str = datetime.fromtimestamp(pub, tz=timezone.utc).isoformat()
            elif isinstance(pub, str) and pub:
                ts_str = pub
            else:
                ts_str = now_iso

            provider_val = it.get("provider") or it.get("source")
            if isinstance(provider_val, dict):
                source = str(provider_val.get("name") or "TradingView")
            elif provider_val:
                source = str(provider_val)
            else:
                source = "TradingView"

            raw_summary_val = it.get("summary") or it.get("description")
            raw_summary = str(raw_summary_val).strip() if raw_summary_val else ""
            if raw_summary and raw_summary != raw_title:
                summary = PromptInjectionScanner.sanitize_or_block(raw_summary, source="tradingview_news")
            else:
                summary = title

            currency_tags_hint = TradingViewNewsScraper._map_related_symbols_to_tags(it.get("relatedSymbols"))
            item_dict: dict[str, Any] = {
                "headline": title,
                "url": full_url,
                "source": source,
                "timestamp": ts_str,
                "summary": summary,
                "scraped_at": now_iso,
            }
            if currency_tags_hint:
                item_dict["currency_tags_hint"] = currency_tags_hint
            if it.get("urgency") is not None:
                item_dict["urgency"] = it.get("urgency")
            news_items.append(item_dict)
        return news_items

    @staticmethod
    def _build_scraped_news(api_items: list[dict[str, Any]], limit: int) -> List[ScrapedNews]:
        return [
            ScrapedNews(
                title=str(it.get("headline") or it.get("title") or ""),
                url=str(it.get("url", "")),
                source=str(it.get("source", "TradingView")),
                timestamp=str(it.get("timestamp", "")),
                summary=str(it.get("summary") or it.get("headline") or it.get("title") or ""),
                currency_tags_hint=it.get("currency_tags_hint"),
            )
            for it in api_items[:limit]
        ]

    _PRIMARY_API_ENDPOINTS: tuple[str, ...] = (
        "https://news-mediator.tradingview.com/news-flow/v2/news?filter=lang:en&filter=market:forex&client=screener&streaming=false",
        "https://news-mediator.tradingview.com/news-flow/v2/news?filter=lang:en&filter=symbol:OANDA:XAUUSD&client=screener&streaming=false",
        "https://news-mediator.tradingview.com/news-flow/v2/news?filter=lang:en&filter=symbol:TVC:USOIL&client=screener&streaming=false",
        "https://news-mediator.tradingview.com/news-flow/v2/news?filter=lang:en&filter=symbol:BINANCE:BTCUSDT&client=screener&streaming=false",
    )
    _FALLBACK_API_ENDPOINTS: tuple[str, ...] = (
        "https://news-mediator.tradingview.com/news-flow/v2/news?filter=lang:en&filter=category:forex&client=screener&streaming=false",
        "https://news-headlines.tradingview.com/v2/headlines?client=web&lang=en",
    )
    _API_ENDPOINTS: tuple[str, ...] = _PRIMARY_API_ENDPOINTS + _FALLBACK_API_ENDPOINTS
    _API_HEADERS: dict[str, str] = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
    }

    def _fetch_via_http_api(self) -> list[dict[str, Any]]:
        """Fetching berita TradingView multi-asset melalui isolated SSRF-safe HTTP pool."""
        collected_raw: list[dict[str, Any]] = []
        for url in self._PRIMARY_API_ENDPOINTS:
            try:
                status, _, body = fetch_public_url_sync(
                    url,
                    headers=self._API_HEADERS,
                    max_bytes=_MAX_API_BYTES,
                    timeout_seconds=10.0,
                )
                if status != 200 or len(body) > _MAX_API_BYTES:
                    continue
                payload = fast_json.loads(body)
                items = payload.get("items", []) if isinstance(payload, dict) else []
                if isinstance(items, list) and items:
                    collected_raw.extend(it for it in items if isinstance(it, dict))
            except Exception as ep_err:
                logger.debug(f"TradingView news API endpoint {url} failed: {ep_err}")
                continue

        if not collected_raw:
            for url in self._FALLBACK_API_ENDPOINTS:
                try:
                    status, _, body = fetch_public_url_sync(
                        url,
                        headers=self._API_HEADERS,
                        max_bytes=_MAX_API_BYTES,
                        timeout_seconds=10.0,
                    )
                    if status != 200 or len(body) > _MAX_API_BYTES:
                        continue
                    payload = fast_json.loads(body)
                    items = payload.get("items", []) if isinstance(payload, dict) else []
                    if isinstance(items, list) and items:
                        collected_raw.extend(it for it in items if isinstance(it, dict))
                        break
                except Exception as ep_err:
                    logger.debug(f"TradingView news fallback endpoint {url} failed: {ep_err}")
                    continue

        deduped_raw = self._dedup_raw_items(collected_raw)
        news_items = self._parse_api_items({"items": deduped_raw}) if deduped_raw else []
        if news_items:
            self._save_to_jsonl(news_items)
            logger.info(f"Fetched {len(news_items)} news items from TradingView public HTTP API.")

        return news_items

    async def _afetch_via_http_api(self) -> list[dict[str, Any]]:
        """Async TradingView public news API fetch across asset endpoints with dedup before scan."""
        factory = HttpClientFactory.get_instance()

        async def _pull(url: str) -> list[dict[str, Any]]:
            try:
                status, _, body = await factory.fetch_public_url(
                    url,
                    headers=self._API_HEADERS,
                    max_bytes=_MAX_API_BYTES,
                    timeout_seconds=10.0,
                )
                if status != 200 or len(body) > _MAX_API_BYTES:
                    return []
                payload = await asyncio.to_thread(fast_json.loads, body)
                items = payload.get("items", []) if isinstance(payload, dict) else []
                return [it for it in items if isinstance(it, dict)] if isinstance(items, list) else []
            except Exception as ep_err:
                logger.debug(f"TradingView async news API endpoint {url} failed: {ep_err}")
                return []

        collected_raw: list[dict[str, Any]] = []
        primary_batches = await asyncio.gather(*(_pull(url) for url in self._PRIMARY_API_ENDPOINTS))
        for batch in primary_batches:
            collected_raw.extend(batch)

        if not collected_raw:
            for url in self._FALLBACK_API_ENDPOINTS:
                fallback_batch = await _pull(url)
                if fallback_batch:
                    collected_raw.extend(fallback_batch)
                    break

        deduped_raw = self._dedup_raw_items(collected_raw)
        news_items = await asyncio.to_thread(self._parse_api_items, {"items": deduped_raw}) if deduped_raw else []
        if news_items:
            await asyncio.to_thread(self._save_to_jsonl, news_items)
            logger.info(f"Fetched {len(news_items)} news items from TradingView public HTTP API (async).")

        return news_items

    async def _afetch_via_browser(self, limit: int, fetch_full_content: bool) -> tuple[List[ScrapedNews], bool]:
        """Dormant stealth Playwright fallback for authenticated watchlist access."""
        news_list: List[ScrapedNews] = []
        browser_failed = False
        try:
            cookies: list[dict[str, Any]] = []
            target_url = self.target_url
            if self.watchlist_id and "watchlist=" in target_url:
                cookies = self._load_tradingview_cookies()
                if not cookies:
                    logger.info("No TradingView session cookies found; using public news-flow.")
                    target_url = "https://www.tradingview.com/news-flow/"
                    self.target_url = target_url

            controller = get_playwright_browser_controller()
            logger.info(f"Navigating to TradingView News via Playwright: {target_url}")
            html = await controller.fetch_page(
                target_url,
                wait_selector=_TV_BROWSER_WAIT_SEL,
                cookies=cookies or None,
                block_types=DEFAULT_BLOCK_TYPES,
                timeout_ms=20000,
                default_cookie_domain=".tradingview.com",
            )
            if not html:
                return [], True

            if "watchlist=" in target_url and 'data-qa-id="empty-state-cards"' in html:
                logger.info("Watchlist empty state rendered; falling back to public TradingView news flow...")
                html = await controller.fetch_page(
                    "https://www.tradingview.com/news-flow/",
                    wait_selector=_TV_BROWSER_WAIT_SEL,
                    cookies=cookies or None,
                    block_types=DEFAULT_BLOCK_TYPES,
                    timeout_ms=15000,
                    default_cookie_domain=".tradingview.com",
                )

            article_data_list = await asyncio.to_thread(_parse_tv_browser_html, html, limit)
            if fetch_full_content:
                factory = HttpClientFactory.get_instance()
                for data in article_data_list:
                    if getattr(self, "is_closed", False):
                        break
                    try:
                        safe_url = await async_validate_request_url(data["url"])
                        status, _, body = await factory.fetch_public_url(safe_url, timeout_seconds=10.0)
                        full_text = data["snippet"]
                        if status == 200 and body:
                            extracted = await asyncio.to_thread(
                                _extract_tv_article_paragraphs, body.decode("utf-8", errors="replace")
                            )
                            if extracted:
                                full_text = extracted
                        news_list.append(
                            ScrapedNews(
                                title=data["title"],
                                url=data["url"],
                                source="TradingView",
                                timestamp=data["timestamp"],
                                summary=full_text,
                            )
                        )
                    except SSRFViolationError as ssrf_err:
                        logger.warning(f"Blocked unsafe TradingView article URL {data['url']}: {ssrf_err}")
                    except Exception as e:
                        logger.debug(f"Error fetching full article {data['url']}: {e}")
            else:
                for data in article_data_list:
                    news_list.append(
                        ScrapedNews(
                            title=data["title"],
                            url=data["url"],
                            source="TradingView",
                            timestamp=data["timestamp"],
                            summary=data["snippet"],
                        )
                    )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            browser_failed = True
            logger.warning(f"Error fetching TradingView news via browser: {e}")

        return news_list, browser_failed

    def fetch_news(
        self,
        limit: int = 30,
        fetch_full_content: bool = False,
        raise_on_error: bool = False,
    ) -> List[ScrapedNews]:
        if getattr(self, "is_closed", False):
            return []

        api_items = self._fetch_via_http_api()

        if api_items:
            self.reset_http_failure_count()
            news_list = self._build_scraped_news(api_items, limit)
            logger.info(f"Fetched {len(news_list)} news from TradingView.")
            return news_list

        failures = self._record_http_failure()
        if not (self._requires_authenticated_browser() and failures >= self._BROWSER_FALLBACK_FAILURE_THRESHOLD):
            msg = (
                f"TradingView HTTP API returned 0 items "
                f"(failures={failures}/{self._BROWSER_FALLBACK_FAILURE_THRESHOLD})"
            )
            logger.warning(msg)
            if raise_on_error:
                raise ScraperFetchError(msg)
            return []

        logger.info(
            "TradingView HTTP API failed %d consecutive times with authenticated watchlist; launching dormant browser.",
            failures,
        )
        news_list, browser_failed = run_coro_sync(
            lambda: self._afetch_via_browser(limit=limit, fetch_full_content=fetch_full_content)
        )
        if not news_list and browser_failed and raise_on_error:
            raise ScraperFetchError("TradingView news browser fallback failed and HTTP API returned 0 items")

        logger.info(f"Fetched {len(news_list)} news from TradingView.")
        return news_list

    async def afetch_news(
        self,
        limit: int = 30,
        fetch_full_content: bool = False,
        raise_on_error: bool = False,
    ) -> List[ScrapedNews]:
        """Async TradingView news fetch using pooled HTTP-API first and gated dormant browser fallback."""
        if getattr(self, "is_closed", False):
            return []

        api_items = await self._afetch_via_http_api()

        if api_items:
            self.reset_http_failure_count()
            news_list = self._build_scraped_news(api_items, limit)
            logger.info(f"Fetched {len(news_list)} news from TradingView.")
            return news_list

        failures = self._record_http_failure()
        if not (self._requires_authenticated_browser() and failures >= self._BROWSER_FALLBACK_FAILURE_THRESHOLD):
            msg = (
                f"TradingView HTTP API returned 0 items "
                f"(failures={failures}/{self._BROWSER_FALLBACK_FAILURE_THRESHOLD})"
            )
            logger.warning(msg)
            if raise_on_error:
                raise ScraperFetchError(msg)
            return []

        logger.info(
            "TradingView HTTP API failed %d consecutive times with authenticated watchlist; launching dormant browser.",
            failures,
        )
        news_list, browser_failed = await self._afetch_via_browser(limit=limit, fetch_full_content=fetch_full_content)
        if not news_list and browser_failed and raise_on_error:
            raise ScraperFetchError("TradingView news browser fallback failed and HTTP API returned 0 items")

        logger.info(f"Fetched {len(news_list)} news from TradingView.")
        return news_list
