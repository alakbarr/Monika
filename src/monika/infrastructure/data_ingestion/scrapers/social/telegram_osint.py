# ==============================================================================
# File: scrapers/social/telegram_osint.py
# ==============================================================================

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import inspect
import logging
import re
from typing import AbstractSet, Any, Awaitable, Callable, Optional, Sequence

import lxml.html as lxml_html

from monika.core.primitives import clock
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.infrastructure.browser.stealth_helpers import run_coro_sync
from monika.infrastructure.data_ingestion.scrapers.models import ScrapedNews, ScraperFetchError
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.TelegramOsintScraper")

_CHANNEL_NAME_RE = re.compile(r"^[A-Za-z0-9_]{3,64}$")
_MAX_TELEGRAM_HTML_BYTES = 2 * 1024 * 1024
DEFAULT_TELEGRAM_OSINT_CHANNELS: tuple[str, ...] = (
    "clashreport",
    "OSINTdefender",
    "WatcherGuru",
)
_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _normalize_channels(channels: Optional[list[str] | tuple[str, ...]]) -> tuple[str, ...]:
    raw_list = channels if channels is not None else DEFAULT_TELEGRAM_OSINT_CHANNELS
    cleaned: list[str] = []
    for ch in raw_list:
        name = str(ch).strip().lstrip("@")
        if _CHANNEL_NAME_RE.match(name) and name not in cleaned:
            cleaned.append(name)
    return tuple(cleaned)


def _parse_iso_datetime(raw_ts: str) -> Optional[datetime]:
    val = raw_ts.strip()
    if not val:
        return None
    if val.endswith("Z"):
        val = val[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(val)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _extract_title_and_summary(clean_text: str) -> tuple[str, str]:
    non_empty = [ln.strip() for ln in clean_text.splitlines() if ln.strip()]
    if not non_empty:
        return clean_text, clean_text[:800]
    first_line = non_empty[0]
    if len(first_line) <= 20 and len(non_empty) > 1:
        first_line = f"{first_line} {non_empty[1]}"
    return first_line[:240], clean_text[:800]


def _parse_telegram_channel_html(
    html: str,
    channel: str,
    *,
    max_age_minutes: int,
    now: Optional[datetime] = None,
) -> list[ScrapedNews]:
    """Parse public t.me/s/{channel} message cards using hardened lxml without network access."""
    if not html or not html.strip():
        return []
    try:
        parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
        doc = lxml_html.fromstring(html, parser=parser)
    except Exception:
        return []

    ref_now = now if now is not None else clock.now()
    cutoff = ref_now - timedelta(minutes=max(1, int(max_age_minutes)))
    cards = doc.xpath(
        'descendant-or-self::*[contains(concat(" ", normalize-space(@class), " "), " tgme_widget_message ") '
        'and not(contains(@class, "tgme_widget_message_service"))]'
    )
    out: list[ScrapedNews] = []
    seen_urls: set[str] = set()

    for card in cards:
        msg_nodes = card.xpath('.//*[contains(@class, "tgme_widget_message_text")]')
        if not msg_nodes:
            continue
        raw_text = "\n".join(line.strip() for line in msg_nodes[0].itertext() if line.strip()).strip()
        if len(raw_text) < 12:
            continue

        time_nodes = card.xpath(".//time[@datetime]")
        if not time_nodes:
            continue
        parsed_dt = _parse_iso_datetime(time_nodes[0].get("datetime") or "")
        if parsed_dt is None or parsed_dt < cutoff:
            continue

        link_nodes = card.xpath('.//a[contains(@class, "tgme_widget_message_date") and @href]')
        post_url = (link_nodes[0].get("href") or "").strip() if link_nodes else ""
        if not post_url.startswith("https://t.me/"):
            data_post = (card.get("data-post") or "").strip()
            if not data_post:
                continue
            post_url = f"https://t.me/{data_post}"

        if post_url in seen_urls:
            continue
        seen_urls.add(post_url)

        sanitized = PromptInjectionScanner.sanitize_or_block(raw_text, source="telegram_osint")
        title, summary = _extract_title_and_summary(sanitized)
        out.append(
            ScrapedNews(
                title=title,
                url=post_url,
                source=f"Telegram ({channel})",
                timestamp=parsed_dt.astimezone(timezone.utc).isoformat(),
                summary=summary,
            )
        )
    return out


class TelegramOsintScraper:
    """Pure-HTTP scraper for public Telegram OSINT channel web previews (t.me/s/{channel})."""

    def __init__(
        self,
        settings: Optional[dict[str, Any]] = None,
        *,
        channels: Optional[list[str] | tuple[str, ...]] = None,
        max_age_minutes: int = 360,
        decision_client: Any = None,
    ) -> None:
        self.settings = settings
        self.decision_client = decision_client
        cfg_channels = (settings or {}).get("scraping", {}).get("sources", {}).get("telegram_osint", {}).get("channels")
        resolved = channels if channels is not None else cfg_channels
        self.channels = _normalize_channels(resolved) or DEFAULT_TELEGRAM_OSINT_CHANNELS
        self.max_age_minutes = max(1, int(max_age_minutes))
        self.is_closed = False

    def close(self) -> None:
        """Mark scraper as closed so pending fetches abort cleanly."""
        self.is_closed = True

    def __enter__(self) -> "TelegramOsintScraper":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    async def _fetch_single_channel(
        self,
        factory: Any,
        channel: str,
    ) -> tuple[list[ScrapedNews], bool]:
        url = f"https://t.me/s/{channel}"
        try:
            status, _, body = await factory.fetch_public_url(
                url,
                headers=_HEADERS,
                max_bytes=_MAX_TELEGRAM_HTML_BYTES,
                timeout_seconds=12.0,
            )
        except Exception as err:
            logger.warning(f"Telegram OSINT fetch failed for @{channel}: {err}")
            return [], True

        if status != 200 or not body:
            logger.warning(f"Telegram OSINT HTTP {status} for @{channel}")
            return [], True

        html = body.decode("utf-8", errors="replace")
        items = await asyncio.to_thread(
            _parse_telegram_channel_html,
            html,
            channel,
            max_age_minutes=self.max_age_minutes,
        )
        return items, False

    async def afetch_news(
        self,
        *,
        limit: int = 30,
        url_dedup_fn: Optional[Callable[[Sequence[str]], Awaitable[AbstractSet[str]] | AbstractSet[str]]] = None,
        raise_on_error: bool = False,
    ) -> list[ScrapedNews]:
        """Fetch breaking news posts asynchronously from configured public Telegram OSINT channels."""
        if self.is_closed or limit <= 0:
            return []

        factory = HttpClientFactory.get_instance()
        results = await asyncio.gather(*(self._fetch_single_channel(factory, ch) for ch in self.channels))

        collected: list[ScrapedNews] = []
        failed_channels = 0
        for items, failed in results:
            if failed:
                failed_channels += 1
            else:
                collected.extend(items)

        if failed_channels == len(self.channels):
            if raise_on_error:
                raise ScraperFetchError(f"All {failed_channels} Telegram OSINT channels failed")
            return []

        collected.sort(key=lambda it: it.timestamp or "", reverse=True)
        if url_dedup_fn is not None and collected:
            raw_seen = url_dedup_fn([it.url for it in collected])
            seen = await raw_seen if inspect.isawaitable(raw_seen) else raw_seen
            collected = [it for it in collected if it.url not in seen]

        trimmed = collected[:limit]
        if (
            trimmed
            and (self.decision_client is not None or (isinstance(self.settings, dict) and self.settings.get("llm")))
            and PromptInjectionScanner.semantic_tier2_enabled(self.settings)
        ):
            from monika.domain.ports.runtime_ports import resolve_native_decision_client

            dec_client = resolve_native_decision_client(
                settings=self.settings,
                primary_client=self.decision_client,
                gateway_role="decision_news_realtime",
                task_role="decision_news_realtime",
            )
            if dec_client is not None:
                verdicts = await PromptInjectionScanner.ascan_semantic_batch(
                    [{"title": it.title, "summary": it.summary} for it in trimmed],
                    client=dec_client,
                    settings=self.settings,
                    source="social:telegram_osint",
                    include_catalyst_triage=True,
                    chunk_size=12,
                )
                filtered: list[ScrapedNews] = []
                for it, v in zip(trimmed, verdicts):
                    if not v["is_safe"]:
                        pats = ", ".join(v["detected_patterns"])
                        blocked = (
                            f"[BLOCKED: Data from 'social:telegram_osint' contained potential injection/manipulation "
                            f"patterns ({pats}). Content not loaded to protect execution safety.]"
                        )
                        filtered.append(
                            ScrapedNews(
                                title=blocked,
                                url=it.url,
                                source=it.source,
                                timestamp=it.timestamp,
                                summary=blocked,
                                full_content=blocked,
                            )
                        )
                    elif v["is_catalyst"] or float(v.get("urgency", 0.0)) >= 0.75:
                        filtered.append(it)
                trimmed = filtered
        logger.info(
            f"Telegram OSINT fetched {len(trimmed)} posts from {len(self.channels) - failed_channels}/{len(self.channels)} channels."
        )
        return trimmed

    def fetch_news(
        self,
        *,
        limit: int = 30,
        url_dedup_fn: Optional[Callable[[Sequence[str]], Awaitable[AbstractSet[str]] | AbstractSet[str]]] = None,
        raise_on_error: bool = False,
    ) -> list[ScrapedNews]:
        """Synchronous wrapper around afetch_news for scripts and compatibility callers."""
        if self.is_closed or limit <= 0:
            return []
        return run_coro_sync(
            lambda: self.afetch_news(
                limit=limit,
                url_dedup_fn=url_dedup_fn,
                raise_on_error=raise_on_error,
            )
        )
