# ==============================================================================
# File: scrapers/news/kitco_news.py
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Any, List

from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.infrastructure.data_ingestion.scrapers.base_scraper import BaseScraper
from monika.infrastructure.data_ingestion.scrapers.models import ScrapedNews, ScraperFetchError

logger = logging.getLogger("TradingAgent.KitcoNewsScraper")


class KitcoNewsScraper(BaseScraper):
    def __init__(self, headless=True, lazy=True):
        super().__init__(headless, lazy=lazy)
        self.target_url = "https://www.kitco.com/news/category/commodities"

    def fetch_news(self, limit: int = 30, raise_on_error: bool = False) -> List[ScrapedNews]:
        news_list: List[ScrapedNews] = []
        try:
            logger.info(f"Navigating to Kitco News: {self.target_url}")
            self.ensure_browser()
            success = self.navigate_with_fallback(self.target_url, 'css:a[href*="/news/article/"]')
            if not success or not self.page:
                msg = "Failed to load Kitco news page or locate articles (anti-bot challenge or slow CDN)."
                logger.warning(msg)
                if raise_on_error:
                    raise ScraperFetchError(msg)
                return news_list

            page_obj: Any = self.page
            count = 0
            articles = page_obj.eles('css:a[href*="/news/article/"]')

            seen_urls: set[str] = set()

            for link in articles:
                if getattr(self, "is_closed", False) or count >= limit:
                    break

                try:
                    href = link.attr("href")
                    title = link.text

                    if not href or len(title) <= 20:
                        continue

                    full_url = href if href.startswith("http") else f"https://www.kitco.com{href}"

                    if full_url in seen_urls:
                        continue
                    seen_urls.add(full_url)

                    parts = [p.strip() for p in title.split("\n") if p.strip()]
                    raw_title = parts[0] if parts else title
                    raw_summary = parts[1] if len(parts) > 1 else ""
                    raw_time_str = parts[-1] if len(parts) > 2 else ""

                    actual_title = PromptInjectionScanner.sanitize_or_block(raw_title.strip(), source="kitco_news")
                    summary = (
                        PromptInjectionScanner.sanitize_or_block(raw_summary, source="kitco_news")
                        if raw_summary
                        else ""
                    )

                    now_utc = datetime.now(timezone.utc)
                    time_str = now_utc.isoformat()
                    if raw_time_str:
                        match = re.search(
                            r"(\d+)\s*(hour|min|minute|day|sec|second)s?\s*ago", raw_time_str, re.IGNORECASE
                        )
                        if match:
                            val, unit = int(match.group(1)), match.group(2).lower()
                            if "min" in unit:
                                time_str = (now_utc - timedelta(minutes=val)).isoformat()
                            elif "hour" in unit:
                                time_str = (now_utc - timedelta(hours=val)).isoformat()
                            elif "day" in unit:
                                time_str = (now_utc - timedelta(days=val)).isoformat()
                        else:
                            try:
                                from zoneinfo import ZoneInfo
                                from dateutil import parser as dateutil_parser

                                eastern_tz = ZoneInfo("America/New_York")
                                parsed = dateutil_parser.parse(raw_time_str)
                                if parsed.tzinfo is None:
                                    parsed = parsed.replace(tzinfo=eastern_tz)
                                time_str = parsed.astimezone(timezone.utc).isoformat()
                            except Exception:
                                time_str = now_utc.isoformat()

                    news_list.append(
                        ScrapedNews(
                            title=actual_title,
                            url=full_url,
                            source="Kitco News",
                            timestamp=time_str,
                            summary=summary,
                        )
                    )
                    count += 1
                except Exception as e:
                    logger.debug(f"Error parsing article: {e}")

        except ScraperFetchError:
            raise
        except Exception as e:
            logger.warning(f"Error fetching Kitco news: {e}")
            if raise_on_error:
                raise ScraperFetchError(f"Kitco news fetch failed: {e}") from e

        logger.info(f"Fetched {len(news_list)} news from Kitco.")
        return news_list
