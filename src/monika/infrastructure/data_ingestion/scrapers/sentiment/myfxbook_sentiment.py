# ==============================================================================
# File: scrapers/sentiment/myfxbook_sentiment.py
# ==============================================================================

"""
MyFxBook Community Outlook — Retail trader positioning for Forex & Metals.
Uses 3-tier sanctioned ingestion:
  Tier 0: Official MyFxBook JSON API (opt-in via MYFXBOOK_EMAIL/MYFXBOOK_PASSWORD)
  Tier 1: SSRF-safe curl_cffi HTTP-first with 3h proactive pre-expiry refresh (6h TTL)
  Tier 2: Dormant Playwright fallback (only for non-WAF client-rendered responses; never bypasses Cloudflare Turnstile)
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
import re
import time
from typing import Any, Optional
from urllib.parse import urlencode

import lxml.html as lxml_html
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.config.settings import is_placeholder_secret
from monika.core.primitives import clock
from monika.core.security.ssrf_guard import SSRFViolationError
from monika.core.serialization import fast_json
from monika.infrastructure.browser.playwright_controller import (
    BrowserMemoryDeferredError,
    get_playwright_browser_controller,
)
from monika.infrastructure.browser.stealth_helpers import run_coro_sync
from monika.infrastructure.database.models import SystemConfig
from monika.infrastructure.database.safe_ops import (
    rollback_if_unowned_tx,
    safe_commit,
    session_in_sync_transaction,
)
from monika.infrastructure.network.curl_cffi_client import CurlCffiClient
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.MyFxBookSentiment")

_MAX_DB_CACHE_AGE_SECONDS = 6 * 3600
_PROACTIVE_REFRESH_AGE_SECONDS = 3 * 3600
_API_SESSION_TTL_SECONDS = 25 * 24 * 3600
_MYFXBOOK_API_LOGIN_URL = "https://www.myfxbook.com/api/login.json"
_MYFXBOOK_API_OUTLOOK_URL = "https://www.myfxbook.com/api/get-community-outlook.json"
_CLOUDFLARE_CHALLENGE_MARKERS: tuple[str, ...] = (
    "challenges.cloudflare.com",
    "just a moment",
    "cf-turnstile",
    "__cf_chl",
    "cf_chl_opt",
    "checking your browser",
)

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


def _is_cloudflare_challenge(status: int, body: bytes) -> bool:
    """Detect Cloudflare anti-bot/Turnstile challenge payloads without attempting bypass."""
    if status not in (403, 503) or not body:
        return False
    snippet = body[:8192].decode("utf-8", errors="ignore").lower()
    return any(marker in snippet for marker in _CLOUDFLARE_CHALLENGE_MARKERS)


def _parse_api_outlook(payload: Any) -> dict[str, dict[str, float]]:
    """Parse official MyFxBook get-community-outlook.json payload into canonical ratio dicts."""
    if not isinstance(payload, dict) or payload.get("error"):
        return {}
    raw_symbols = payload.get("symbols")
    if not isinstance(raw_symbols, list):
        return {}
    results: dict[str, dict[str, float]] = {}
    for entry in raw_symbols:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip().upper().replace("/", "")
        if not name:
            continue
        raw_short = entry.get("shortPercentage")
        raw_long = entry.get("longPercentage")
        if not isinstance(raw_short, (int, float)) or not isinstance(raw_long, (int, float)):
            continue
        short_pct = float(raw_short)
        long_pct = float(raw_long)
        results[name] = {
            "short_percent": short_pct,
            "long_percent": long_pct,
            "long_short_ratio": round(long_pct / max(short_pct, 0.1), 4),
        }
    return results


class MyFxBookSentimentFetcher:
    _api_session_token: Optional[str] = None
    _api_session_ts: float = 0.0

    def __init__(self, session: Optional[AsyncSession], headless=True, lazy: bool = True):
        self.headless = headless
        self.lazy = lazy
        self.session = session
        self.url = "https://www.myfxbook.com/community/outlook"
        self.symbols = list(SYMBOL_ALIASES.keys())

    @classmethod
    def reset_api_session(cls) -> None:
        """Clear cached official MyFxBook API session token (test isolation / expiry recovery)."""
        cls._api_session_token = None
        cls._api_session_ts = 0.0

    @staticmethod
    def _resolve_api_credentials() -> Optional[tuple[str, str]]:
        email = (os.getenv("MYFXBOOK_EMAIL") or "").strip()
        password = (os.getenv("MYFXBOOK_PASSWORD") or "").strip()
        if not email or not password or is_placeholder_secret(email) or is_placeholder_secret(password):
            return None
        return email, password

    async def _get_or_login_api_session(self, email: str, password: str) -> Optional[str]:
        now_mono = time.monotonic()
        if (
            self._api_session_token
            and self._api_session_ts > 0.0
            and (now_mono - self._api_session_ts) < _API_SESSION_TTL_SECONDS
        ):
            return self._api_session_token

        login_url = f"{_MYFXBOOK_API_LOGIN_URL}?{urlencode({'email': email, 'password': password})}"
        status, _, body = await HttpClientFactory.get_instance().fetch_public_url(
            login_url,
            headers={"Accept": "application/json"},
            timeout_seconds=12.0,
        )
        if status != 200 or not body:
            return None
        data = fast_json.loads(body.decode("utf-8", errors="replace"))
        if not isinstance(data, dict) or data.get("error") or not data.get("session"):
            return None
        token = str(data["session"]).strip()
        type(self)._api_session_token = token
        type(self)._api_session_ts = now_mono
        return token

    async def _fetch_via_official_api(self) -> Optional[dict]:
        """Tier 0: Fetch community outlook via MyFxBook's official JSON API when credentials are configured."""
        creds = self._resolve_api_credentials()
        if creds is None:
            return None
        email, password = creds
        started = time.perf_counter()
        for attempt in range(2):
            token = await self._get_or_login_api_session(email, password)
            if not token:
                return None
            outlook_url = f"{_MYFXBOOK_API_OUTLOOK_URL}?{urlencode({'session': token})}"
            status, _, body = await HttpClientFactory.get_instance().fetch_public_url(
                outlook_url,
                headers={"Accept": "application/json"},
                timeout_seconds=12.0,
            )
            if status != 200 or not body:
                return None
            payload = fast_json.loads(body.decode("utf-8", errors="replace"))
            ratios = _parse_api_outlook(payload)
            if ratios:
                logger.info(
                    "MyFxBook sentiment fetched via official JSON API: %d pairs in %.2fs",
                    len(ratios),
                    time.perf_counter() - started,
                )
                return {
                    "source": "myfxbook",
                    "tier": "official_api",
                    "ratios": ratios,
                    "fetched_at": clock.now().isoformat(),
                }
            if isinstance(payload, dict) and payload.get("error"):
                self.reset_api_session()
                continue
            return None
        return None

    async def _read_fresh_cached_sentiment(self, cfg_key: str) -> Optional[dict]:
        if not self.session:
            return None
        was_in_tx = session_in_sync_transaction(self.session)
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
        finally:
            await rollback_if_unowned_tx(self.session, was_in_tx=was_in_tx)
        return None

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

    async def _fetch_via_curl_cffi(self) -> tuple[Optional[dict], bool]:
        """Try SSRF-safe curl_cffi HTTP-first extraction; returns (result, is_waf_challenge)."""
        started = time.perf_counter()
        async with CurlCffiClient(impersonate="chrome") as client:
            status, _, body = await client.fetch_public_url(
                self.url,
                headers={
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
                timeout_seconds=15.0,
            )
        if _is_cloudflare_challenge(status, body):
            logger.info(
                "MyFxBook public HTML gated by Cloudflare anti-bot challenge (status=%d, bytes=%d); "
                "skipping browser launch. Configure MYFXBOOK_EMAIL/MYFXBOOK_PASSWORD for official JSON API "
                "or rely on FXSSI fallback.",
                status,
                len(body),
            )
            return None, True
        if status != 200 or not body:
            logger.info(
                f"MyFxBook curl_cffi returned status={status} bytes={len(body)}; falling back to dormant browser."
            )
            return None, False
        html = body.decode("utf-8", errors="replace")
        ratios = await asyncio.to_thread(self._parse_html, html)
        if not ratios:
            logger.info("MyFxBook curl_cffi returned empty ratios (WAF/JS challenge); falling back to dormant browser.")
            return None, False
        logger.info(
            "MyFxBook sentiment fetched via curl_cffi: %d pairs in %.2fs", len(ratios), time.perf_counter() - started
        )
        return {"source": "myfxbook", "ratios": ratios, "fetched_at": clock.now().isoformat()}, False

    async def _afetch_via_browser(self) -> dict:
        """Fetch MyFxBook sentiment HTML via consolidated stealth Playwright controller."""
        try:
            started = time.perf_counter()
            logger.info("Fetching MyFxBook Sentiment via stealth Playwright fallback...")
            controller = get_playwright_browser_controller()
            html = await controller.fetch_page(
                self.url,
                wait_selector="table.tooltip-bg, table.table-bordered, table",
                timeout_ms=25000,
            )
            ratios = await asyncio.to_thread(self._parse_html, html)
            if ratios:
                logger.info(
                    "MyFxBook sentiment fetched via playwright: %d pairs in %.2fs",
                    len(ratios),
                    time.perf_counter() - started,
                )
                return {"source": "myfxbook", "ratios": ratios, "fetched_at": clock.now().isoformat()}
            logger.warning("All MyFxBook extraction methods failed or returned empty")
            return {"error": "All MyFxBook extraction methods failed or returned empty"}
        except asyncio.CancelledError:
            raise
        except BrowserMemoryDeferredError as mem_err:
            logger.info(f"MyFxBook browser fallback deferred under low host RAM: {mem_err}")
            return {"source": "myfxbook", "status": "deferred_low_ram", "ratios": {}}
        except Exception as exc:
            logger.warning(f"Error fetching MyFxBook Sentiment: {exc}")
            return {"error": str(exc)}

    def fetch_sync(self) -> dict:
        return run_coro_sync(self._afetch_via_browser)

    async def _persist_sentiment(self, cfg_key: str, result: dict) -> None:
        if not self.session:
            return
        existing = (
            await self.session.execute(select(SystemConfig).where(SystemConfig.key == cfg_key))
        ).scalar_one_or_none()
        serialized = fast_json.dumps(result)
        if existing:
            existing.value = serialized
        else:
            self.session.add(SystemConfig(key=cfg_key, value=serialized))
        await safe_commit(self.session, label="MyfxbookSentiment")

    async def _try_fast_http_tiers(self) -> tuple[Optional[dict], bool, Optional[dict]]:
        """Run Tier 0 (official JSON API) then Tier 1 (curl_cffi). Returns (result, waf_gated, fatal_error)."""
        try:
            api_res = await self._fetch_via_official_api()
            if api_res is not None:
                return api_res, False, None
        except asyncio.CancelledError:
            raise
        except Exception as api_err:
            logger.info(f"MyFxBook official API fetch unavailable ({api_err}); trying public HTTP tier.")

        try:
            curl_res, waf_gated = await self._fetch_via_curl_cffi()
            return curl_res, waf_gated, None
        except SSRFViolationError as ssrf_err:
            logger.warning(f"MyFxBook curl_cffi blocked by SSRF guard: {ssrf_err}")
            return None, False, {"error": f"SSRF blocked: {ssrf_err}"}
        except asyncio.CancelledError:
            raise
        except Exception as curl_err:
            logger.info(f"MyFxBook curl_cffi failed ({curl_err}); falling back to dormant browser.")
            return None, False, None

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
            if _is_cache_fresh(pre_cached.get("fetched_at"), clock.now(), max_age_sec=_PROACTIVE_REFRESH_AGE_SECONDS):
                pre_cached["cached"] = True
                logger.info("MyFxBook DB cache fresh (<6h); skipping HTTP and browser scrape.")
                return pre_cached
            # Proactive pre-expiry refresh (3h..6h): fast HTTP-only refresh; keep valid cache on failure/WAF.
            refreshed, _, _ = await self._try_fast_http_tiers()
            if refreshed is not None and refreshed.get("ratios"):
                await self._persist_sentiment(cfg_key, refreshed)
                return refreshed
            pre_cached["cached"] = True
            logger.info("MyFxBook proactive refresh deferred; continuing with fresh (<6h) DB cache.")
            return pre_cached

        fast_res, waf_gated, ssrf_error = await self._try_fast_http_tiers()
        if ssrf_error is not None:
            return ssrf_error

        if fast_res is not None:
            result = fast_res
        elif waf_gated:
            result = {"source": "myfxbook", "status": "waf_gated", "ratios": {}}
        else:
            try:
                async with asyncio.timeout(45.0):
                    result = await self._afetch_via_browser()
            except TimeoutError, asyncio.TimeoutError:
                logger.warning("MyFxBook sentiment scrape timed out (45s budget exceeded)")
                result = {"error": "Scrape timed out after 45s"}

        if self.session and "ratios" in result and result["ratios"]:
            await self._persist_sentiment(cfg_key, result)
        elif self.session and ("error" in result or not result.get("ratios")):
            fallback_data = await self._read_fresh_cached_sentiment(cfg_key)
            if fallback_data is not None:
                fallback_data["fallback"] = True
                logger.info("MyFxBook scrape failed/timed out, serving fresh (<6h) sentiment from DB cache.")
                return fallback_data
            logger.info("MyFxBook DB cache expired (>6h), missing, or invalid; failing closed without stale sentiment.")

        return result
