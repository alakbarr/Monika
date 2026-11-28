# ==============================================================================
# File: scrapers/sentiment/fxssi_sentiment.py
# ==============================================================================

"""
FXSSI Current Ratio — Data posisi trader ritel untuk aset seperti XTIUSD.
Menggunakan bounded SSRF-safe httpx HTTP fetch dan fallback DrissionPage melalui BaseScraper.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import re
import threading
import time
from typing import Any, Optional

import lxml.etree as lxml_etree
import lxml.html as lxml_html
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives import clock
from monika.core.serialization import fast_json as json
from monika.infrastructure.data_ingestion.scrapers.base_scraper import BaseScraper, kill_process_tree
from monika.infrastructure.database.models import SystemConfig
from monika.infrastructure.database.safe_ops import safe_commit
from monika.infrastructure.network.http_client_factory import HttpClientFactory, fetch_public_url_sync

logger = logging.getLogger("TradingAgent.FXSSISentiment")

_MAX_HTTP_BYTES = 2 * 1024 * 1024
_MAX_DB_CACHE_AGE_SECONDS = 6 * 3600  # 6-hour strict TTL on cached sentiment fallback

SYMBOL_ALIASES = {
    "EURUSD": ["EURUSD", "EUR/USD", "EUR / USD"],
    "GBPUSD": ["GBPUSD", "GBP/USD", "GBP / USD"],
    "USDJPY": ["USDJPY", "USD/JPY", "USD / JPY"],
    "AUDUSD": ["AUDUSD", "AUD/USD", "AUD / USD"],
    "XAUUSD": ["XAUUSD", "XAU/USD", "GOLD"],
    "XTIUSD": ["XTIUSD", "WTI", "OIL", "US OIL", "CRUDE OIL", "WTICRUDE"],
    "BTCUSD": ["BTCUSD", "BTC/USD", "BITCOIN"],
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


class FXSSISentimentFetcher:
    def __init__(self, session: Optional[AsyncSession], headless=True, lazy: bool = True):
        self.headless = headless
        self.lazy = lazy
        self.session = session
        self.url = "https://fxssi.com/tools/current-ratio"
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
                cached_data = json.loads(cached.value)
                if (
                    isinstance(cached_data, dict)
                    and cached_data.get("ratios")
                    and _is_cache_fresh(cached_data.get("fetched_at"), clock.now())
                ):
                    return cached_data
        except Exception as cache_err:
            logger.debug(f"FXSSI cache check failed: {cache_err}")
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
            logger.debug(f"FXSSI active scraper cleanup note: {err}")

    def _parse_html(self, html: str) -> dict:
        if not html or not str(html).strip():
            return {}
        try:
            parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
            doc = lxml_html.fromstring(str(html), parser=parser)
            if doc.tag.lower() not in ("html", "body"):
                wrapper = lxml_html.Element("body")
                wrapper.append(doc)
                doc = wrapper
        except lxml_etree.ParserError, ValueError:
            return {}

        results: dict[str, dict[str, float]] = {}

        pair_cards = doc.xpath(
            ".//*[contains(concat(' ', normalize-space(@class), ' '), ' cur-rat-cur-pair ') "
            "or contains(concat(' ', normalize-space(@class), ' '), ' cur-rat-pair ') "
            "or @data-filter]"
        )
        for card in pair_cards:
            filter_attr = card.get("data-filter")
            card_text = " ".join(" ".join(chunk.split()) for chunk in card.itertext() if chunk.strip())
            filter_raw = filter_attr if filter_attr is not None else card_text
            filter_val = filter_raw.upper().replace("/", "").replace(" ", "")
            matched_sym = None
            for standard_sym, aliases in SYMBOL_ALIASES.items():
                if any(alias.replace("/", "").replace(" ", "").upper() in filter_val for alias in aliases):
                    matched_sym = standard_sym
                    break

            if matched_sym and matched_sym not in results:
                avg_matches = card.xpath(
                    ".//*[contains(concat(' ', normalize-space(@class), ' '), ' broker-average ') "
                    "or (contains(concat(' ', normalize-space(@class), ' '), ' cur-rat-broker ') and @data-name='Average') "
                    "or contains(concat(' ', normalize-space(@class), ' '), ' average-line ') "
                    "or contains(concat(' ', normalize-space(@class), ' '), ' cur-rat-broker ')]"
                )
                target_ele = avg_matches[0] if avg_matches else card

                left_bars = target_ele.xpath(
                    ".//*[contains(concat(' ', normalize-space(@class), ' '), ' ratio-bar-left ')]"
                )
                right_bars = target_ele.xpath(
                    ".//*[contains(concat(' ', normalize-space(@class), ' '), ' ratio-bar-right ')]"
                )
                if left_bars and right_bars:
                    left_raw = "".join(left_bars[0].itertext())
                    right_raw = "".join(right_bars[0].itertext())
                    left_text = re.search(r"(\d+(?:\.\d+)?)", left_raw)
                    right_text = re.search(r"(\d+(?:\.\d+)?)", right_raw)
                    if left_text and right_text:
                        long_val = float(left_text.group(1))
                        short_val = float(right_text.group(1))
                        results[matched_sym] = {
                            "long_percent": long_val,
                            "short_percent": short_val,
                            "long_short_ratio": round(long_val / max(short_val, 0.1), 4),
                        }

        text = " ".join(" ".join(chunk.split()) for chunk in doc.itertext() if chunk.strip())
        for standard_sym, aliases in SYMBOL_ALIASES.items():
            if standard_sym in results:
                continue
            for alias in aliases:
                match = re.search(
                    rf"{re.escape(alias)}(?:(?!Buy Sell).)*?Average\s+(\d+(?:\.\d+)?)%\s+(\d+(?:\.\d+)?)%",
                    text,
                    re.IGNORECASE,
                )
                if match:
                    long_pct = float(match.group(1))
                    short_pct = float(match.group(2))
                    results[standard_sym] = {
                        "long_percent": long_pct,
                        "short_percent": short_pct,
                        "long_short_ratio": round(long_pct / max(short_pct, 0.1), 4),
                    }
                    break

                fallback_match = re.search(
                    rf"{re.escape(alias)}(?:(?!Buy Sell).)*?(\d+(?:\.\d+)?)%\s+(\d+(?:\.\d+)?)%", text, re.IGNORECASE
                )
                if fallback_match:
                    results[standard_sym] = {
                        "long_percent": float(fallback_match.group(1)),
                        "short_percent": float(fallback_match.group(2)),
                        "long_short_ratio": round(
                            float(fallback_match.group(1)) / max(float(fallback_match.group(2)), 0.1), 4
                        ),
                    }
                    break

        return results

    _HTTP_HEADERS: dict[str, str] = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    @staticmethod
    def _decode_http_body(status: int, body: bytes) -> str:
        if status != 200:
            raise RuntimeError(f"HTTP GET returned status {status}")
        if len(body) > _MAX_HTTP_BYTES:
            raise RuntimeError(f"FXSSI HTTP body exceeded {_MAX_HTTP_BYTES} bytes")
        return body.decode("utf-8", errors="replace")

    def _fetch_via_http(self) -> dict:
        """Pengambilan cepat HTML SSR langsung via isolated SSRF-safe HTTP pool."""
        status, _, body = fetch_public_url_sync(
            self.url,
            headers=self._HTTP_HEADERS,
            max_bytes=_MAX_HTTP_BYTES,
            timeout_seconds=12.0,
        )
        return self._parse_html(self._decode_http_body(status, body))

    async def afetch_via_http(self) -> dict:
        """Pengambilan HTML SSR async via pooled HttpClientFactory dan threaded lxml parse."""
        status, _, body = await HttpClientFactory.get_instance().fetch_public_url(
            self.url,
            headers=self._HTTP_HEADERS,
            max_bytes=_MAX_HTTP_BYTES,
            timeout_seconds=12.0,
        )
        html_text = self._decode_http_body(status, body)
        return await asyncio.to_thread(self._parse_html, html_text)

    def _fetch_via_browser_sync(self) -> dict:
        scraper = None
        try:
            logger.info("Fetching FXSSI Sentiment via browser fallback (load_mode=eager)...")
            scraper = BaseScraper(
                headless=self.headless, profile_name="fxssi", load_mode="eager", no_imgs=True, lazy=self.lazy
            )
            with self._scraper_lock:
                self._active_scraper = scraper

            scraper.navigate_with_fallback(
                self.url,
                wait_selector="css:.cur-rat-container, .sentiment-ratios, .cur-rat-pairs, #last-update",
                timeout=20,
            )
            ratios = {}
            if scraper.page:
                page_obj: Any = scraper.page
                try:
                    page_obj.wait(1.5)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
                html = getattr(page_obj, "html", "") or ""
                if html:
                    ratios = self._parse_html(html)

            if ratios:
                return {
                    "source": "fxssi",
                    "ratios": ratios,
                    "fetched_at": clock.now().isoformat(),
                }
            logger.warning("FXSSI Sentiment returned empty or failed to parse.")
            return {"error": "FXSSI returned empty or failed to parse."}

        except Exception as e:
            logger.warning(f"Error fetching FXSSI Sentiment: {e}")
            return {"error": str(e)}
        finally:
            with self._scraper_lock:
                if self._active_scraper is scraper:
                    self._active_scraper = None
            if scraper is not None:
                scraper.close()

    def fetch_sync(self) -> dict:
        # 1. Coba jalur cepat HTTP langsung (SSR HTML)
        t0 = time.monotonic()
        try:
            ratios = self._fetch_via_http()
            if ratios and len(ratios) >= 3:
                elapsed = time.monotonic() - t0
                logger.info(f"Fetched FXSSI Sentiment via direct HTTP in {elapsed:.2f}s ({len(ratios)} pairs).")
                return {
                    "source": "fxssi",
                    "ratios": ratios,
                    "fetched_at": clock.now().isoformat(),
                }
        except Exception as http_err:
            logger.debug(f"Direct HTTP fetch for FXSSI unviable ({http_err}); falling back to browser.")

        # 2. Fallback browser DrissionPage dengan tracked active ref agar timeout dapat kill process tree
        return self._fetch_via_browser_sync()

    async def fetch(self) -> dict:
        if clock.is_simulated():
            now_dt = clock.now()
            if self.session is None:
                return {"error": "No database session available", "source": "fxssi", "ratios": {}}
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
                "source": "fxssi",
                "ratios": ratios,
                "fetched_at": now_dt.isoformat(),
            }

        cfg_key = "fxssi_sentiment_latest"
        hist_key = "fxssi_sentiment_history"
        pre_cached = await self._read_fresh_cached_sentiment(cfg_key)
        if pre_cached is not None:
            pre_cached["cached"] = True
            logger.info("FXSSI DB cache fresh (<6h); skipping HTTP/browser scrape.")
            return pre_cached

        try:
            async with asyncio.timeout(30.0):
                t0 = time.monotonic()
                http_ratios: dict = {}
                try:
                    http_ratios = await self.afetch_via_http()
                except asyncio.CancelledError:
                    raise
                except Exception as http_err:
                    logger.debug(f"Async HTTP fetch for FXSSI unviable ({http_err}); falling back to browser.")
                if http_ratios and len(http_ratios) >= 3:
                    elapsed = time.monotonic() - t0
                    logger.info(f"Fetched FXSSI Sentiment via async HTTP in {elapsed:.2f}s ({len(http_ratios)} pairs).")
                    result = {
                        "source": "fxssi",
                        "ratios": http_ratios,
                        "fetched_at": clock.now().isoformat(),
                    }
                else:
                    result = await asyncio.to_thread(self._fetch_via_browser_sync)
        except TimeoutError, asyncio.TimeoutError:
            self._cleanup_active_scraper()
            logger.warning("FXSSI sentiment scrape timed out (30s budget exceeded)")
            result = {"error": "Scrape timed out after 30s"}
        except asyncio.CancelledError:
            self._cleanup_active_scraper()
            raise

        if self.session and "ratios" in result and result.get("ratios"):
            existing = (
                await self.session.execute(select(SystemConfig).where(SystemConfig.key == cfg_key))
            ).scalar_one_or_none()
            hist_row = (
                await self.session.execute(select(SystemConfig).where(SystemConfig.key == hist_key))
            ).scalar_one_or_none()

            if existing:
                existing.value = json.dumps(result)
            else:
                self.session.add(SystemConfig(key=cfg_key, value=json.dumps(result)))

            history_list = []
            if hist_row and hist_row.value:
                try:
                    history_list = json.loads(hist_row.value)
                    if not isinstance(history_list, list):
                        history_list = []
                except Exception:
                    history_list = []

            history_list.append(
                {
                    "timestamp": result.get("fetched_at") or datetime.now(timezone.utc).isoformat(),
                    "ratios": result["ratios"],
                }
            )
            if len(history_list) > 360:
                history_list = history_list[-360:]

            if hist_row:
                hist_row.value = json.dumps(history_list)
            else:
                self.session.add(SystemConfig(key=hist_key, value=json.dumps(history_list)))

            await safe_commit(self.session, label="FxssiSentiment")
        elif self.session and ("error" in result or not result.get("ratios")):
            fallback_data = await self._read_fresh_cached_sentiment(cfg_key)
            if fallback_data is not None:
                fallback_data["fallback"] = True
                logger.info("FXSSI scrape failed/timed out, serving fresh (<6h) DB sentiment cache.")
                return fallback_data
            logger.info("FXSSI DB cache expired (>6h), missing, or invalid; failing closed without stale sentiment.")

        return result
