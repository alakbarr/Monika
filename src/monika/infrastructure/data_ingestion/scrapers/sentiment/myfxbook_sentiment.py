# ==============================================================================
# File: scrapers/sentiment/myfxbook_sentiment.py
# ==============================================================================

"""
MyFxBook Community Outlook — Data posisi trader ritel untuk Forex & Metals.
Menggunakan TTL DB cache 6h, SSRF-safe curl_cffi HTTP-first tier, dan dormant browser fallback.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import re
import threading
from typing import Any, Optional

import lxml.html as lxml_html
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives import clock
from monika.core.security.ssrf_guard import SSRFViolationError
from monika.core.serialization import fast_json
from monika.infrastructure.data_ingestion.scrapers.base_scraper import BaseScraper, kill_process_tree
from monika.infrastructure.database.models import SystemConfig
from monika.infrastructure.database.safe_ops import safe_commit
from monika.infrastructure.network.curl_cffi_client import CurlCffiClient

logger = logging.getLogger("TradingAgent.MyFxBookSentiment")

_MAX_DB_CACHE_AGE_SECONDS = 6 * 3600

SYMBOL_ALIASES = {
    "EURUSD": ["EURUSD", "EUR/USD"],
    "GBPUSD": ["GBPUSD", "GBP/USD"],
    "USDJPY": ["USDJPY", "USD/JPY"],
    "AUDUSD": ["AUDUSD", "AUD/USD"],
    "XAUUSD": ["XAUUSD", "XAU/USD", "GOLD"],
}


def _is_cache_fresh(fetched_at_raw: Any, now_dt: datetime, max_age_sec: int = _MAX_DB_CACHE_AGE_SECONDS) -> bool:
    if not isinstance(fetched_at_raw, str) or not fetched_at_raw.strip():
        return False
    try:
        ts = datetime.fromisoformat(fetched_at_raw.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        now_utc = now_dt.replace(tzinfo=timezone.utc) if now_dt.tzinfo is None else now_dt.astimezone(timezone.utc)
        age = (now_utc - ts.astimezone(timezone.utc)).total_seconds()
        return 0 <= age <= max_age_sec
    except Exception:
        return False


class MyFxBookSentimentFetcher:
    def __init__(self, session: Optional[AsyncSession], headless=True, lazy: bool = True):
        self.headless = headless
        self.lazy = lazy
        self.session = session
        self.url = "https://www.myfxbook.com/community/outlook"
        self.symbols = list(SYMBOL_ALIASES.keys())
        self._scraper_lock = threading.Lock()
        self._active_scraper: Optional[BaseScraper] = None

    async def _read_fresh_cached_sentiment(self, cfg_key: str) -> Optional[dict]:
        if not self.session:
            return None
        try:
            cached = (
                await self.session.execute(select(SystemConfig).where(SystemConfig.key == cfg_key))
            ).scalar_one_or_none()
            if cached and cached.value:
                cached_data = fast_json.loads(cached.value)
                if (
                    isinstance(cached_data, dict)
                    and cached_data.get("ratios")
                    and _is_cache_fresh(cached_data.get("fetched_at"), clock.now())
                ):
                    return cached_data
        except Exception as cache_err:
            logger.debug(f"MyFxBook cache check failed: {cache_err}")
        return None

    def _cleanup_active_scraper(self) -> None:
        with self._scraper_lock:
            scraper = self._active_scraper
            self._active_scraper = None
        if scraper is None:
            return
        try:
            pid = getattr(scraper, "browser_pid", None)
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                kill_process_tree(pid)
            scraper.close()
        except Exception as err:
            logger.debug(f"MyFxBook active scraper cleanup note: {err}")

    def _parse_html(self, html: str) -> dict:
        if not html or not str(html).strip():
            return {}
        try:
            parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
            doc = lxml_html.fromstring(str(html), parser=parser)
        except Exception:
            return {}

        results = {}
        for row in doc.xpath(".//tr"):
            text = " ".join(" ".join(chunk.split()) for chunk in row.itertext() if chunk.strip()).upper()
            matched_asset = None
            for standard_sym, aliases in SYMBOL_ALIASES.items():
                if any(alias in text for alias in aliases):
                    matched_asset = standard_sym
                    break

            if matched_asset and matched_asset not in results:
                short_match = re.search(r"SHORT.*?(\d+(?:\.\d+)?)%", text, re.IGNORECASE)
                long_match = re.search(r"LONG.*?(\d+(?:\.\d+)?)%", text, re.IGNORECASE)
                if short_match and long_match:
                    results[matched_asset] = {
                        "short_percent": float(short_match.group(1)),
                        "long_percent": float(long_match.group(1)),
                        "long_short_ratio": round(
                            float(long_match.group(1)) / max(float(short_match.group(1)), 0.1), 4
                        ),
                    }
                else:
                    pcts = re.findall(r"(\d+(?:\.\d+)?)\s*%", text)
                    if len(pcts) >= 2:
                        results[matched_asset] = {
                            "short_percent": float(pcts[-2]),
                            "long_percent": float(pcts[-1]),
                            "long_short_ratio": round(float(pcts[-1]) / max(float(pcts[-2]), 0.1), 4),
                        }
        return results

    async def _fetch_via_curl_cffi(self) -> Optional[dict]:
        """Try SSRF-safe curl_cffi HTTP-first extraction before booting dormant Chromium."""
        async with CurlCffiClient(impersonate="chrome") as client:
            status, _, body = await client.fetch_public_url(
                self.url,
                headers={
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
                timeout_seconds=15.0,
            )
        if status != 200 or not body:
            logger.info(
                f"MyFxBook curl_cffi returned status={status} bytes={len(body)}; falling back to dormant browser."
            )
            return None
        html = body.decode("utf-8", errors="replace")
        ratios = await asyncio.to_thread(self._parse_html, html)
        if not ratios:
            logger.info("MyFxBook curl_cffi returned empty ratios (WAF/JS challenge); falling back to dormant browser.")
            return None
        return {"source": "myfxbook", "ratios": ratios, "fetched_at": clock.now().isoformat()}

    def fetch_sync(self) -> dict:
        result: dict[str, Any] = {"error": "Failed to extract MyFxBook data"}
        ratios = {}
        scraper = None

        try:
            logger.info("Fetching MyFxBook Sentiment via DrissionPage BaseScraper...")
            scraper = BaseScraper(headless=self.headless, profile_name="myfxbook", lazy=self.lazy)
            with self._scraper_lock:
                self._active_scraper = scraper
            if scraper and getattr(scraper, "page", None) is None and hasattr(scraper, "ensure_browser"):
                scraper.ensure_browser()
            if not scraper or not scraper.page:
                return {"error": "Failed to initialize scraper browser"}

            success = scraper.navigate_with_fallback(
                self.url, wait_selector="css:table.tooltip-bg, table.table-bordered, table", timeout=25
            )
            if success and scraper.page:
                page_obj: Any = scraper.page
                page_obj.wait(3)
                html = page_obj.html
                ratios = self._parse_html(html)

            if ratios:
                result = {"source": "myfxbook", "ratios": ratios, "fetched_at": clock.now().isoformat()}
            else:
                result = {"error": "All MyFxBook extraction methods failed or returned empty"}
                logger.warning("All MyFxBook extraction methods failed or returned empty")

        except Exception as e:
            logger.warning(f"Error fetching MyFxBook Sentiment: {e}")
            result = {"error": str(e)}
        finally:
            with self._scraper_lock:
                if self._active_scraper is scraper:
                    self._active_scraper = None
            if scraper:
                scraper.close()

        return result

    async def fetch(self) -> dict:
        if clock.is_simulated():
            now_dt = clock.now()
            if self.session is None:
                return {"error": "No database session available", "source": "myfxbook", "ratios": {}}
            from monika.infrastructure.database.domain_models.market import PriceOHLCV

            ratios = {}
            for sym in self.symbols:
                bars = (
                    await self.session.execute(
                        select(PriceOHLCV.close, PriceOHLCV.open)
                        .where(PriceOHLCV.symbol == sym)
                        .where(PriceOHLCV.timeframe == "H4")
                        .where(PriceOHLCV.timestamp <= now_dt)
                        .order_by(PriceOHLCV.timestamp.desc())
                        .limit(6)
                    )
                ).all()
                if bars:
                    bull_count = sum(1 for c, o in bars if float(c) >= float(o))
                    retail_long_pct = round(max(20.0, min(80.0, 50.0 - (bull_count - 3) * 6.0)), 1)
                    retail_short_pct = round(100.0 - retail_long_pct, 1)
                    ls_ratio = round(retail_long_pct / max(0.1, retail_short_pct), 4)
                else:
                    retail_long_pct = 50.0
                    retail_short_pct = 50.0
                    ls_ratio = 1.0

                ratios[sym] = {
                    "long_percent": retail_long_pct,
                    "short_percent": retail_short_pct,
                    "long_short_ratio": ls_ratio,
                }

            return {
                "source": "myfxbook",
                "ratios": ratios,
                "fetched_at": now_dt.isoformat(),
            }

        cfg_key = "myfxbook_sentiment_latest"
        pre_cached = await self._read_fresh_cached_sentiment(cfg_key)
        if pre_cached is not None:
            pre_cached["cached"] = True
            logger.info("MyFxBook DB cache fresh (<6h); skipping HTTP and browser scrape.")
            return pre_cached

        try:
            curl_res = await self._fetch_via_curl_cffi()
        except SSRFViolationError as ssrf_err:
            logger.warning(f"MyFxBook curl_cffi blocked by SSRF guard: {ssrf_err}")
            return {"error": f"SSRF blocked: {ssrf_err}"}
        except asyncio.CancelledError:
            raise
        except Exception as curl_err:
            logger.info(f"MyFxBook curl_cffi failed ({curl_err}); falling back to dormant browser.")
            curl_res = None

        if curl_res is not None:
            result = curl_res
        else:
            try:
                async with asyncio.timeout(30.0):
                    result = await asyncio.to_thread(self.fetch_sync)
            except TimeoutError, asyncio.TimeoutError:
                self._cleanup_active_scraper()
                logger.warning("MyFxBook sentiment scrape timed out (30s budget exceeded)")
                result = {"error": "Scrape timed out after 30s"}
            except asyncio.CancelledError:
                self._cleanup_active_scraper()
                raise

        if self.session and "ratios" in result and result["ratios"]:
            existing = (
                await self.session.execute(select(SystemConfig).where(SystemConfig.key == cfg_key))
            ).scalar_one_or_none()

            serialized = fast_json.dumps(result)
            if existing:
                existing.value = serialized
            else:
                self.session.add(SystemConfig(key=cfg_key, value=serialized))
            await safe_commit(self.session, label="MyfxbookSentiment")
        elif self.session and ("error" in result or not result.get("ratios")):
            fallback_data = await self._read_fresh_cached_sentiment(cfg_key)
            if fallback_data is not None:
                fallback_data["fallback"] = True
                logger.info("MyFxBook scrape failed/timed out, serving fresh (<6h) sentiment from DB cache.")
                return fallback_data
            logger.info("MyFxBook DB cache expired (>6h), missing, or invalid; failing closed without stale sentiment.")

        return result
