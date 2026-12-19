# ==============================================================================
# File: data_sources/web_search.py
# ==============================================================================

"""
Web Search Service with Multi-Key Rotation, Failover, and In-Memory TTL Cache.

Mendukung:
1. Tavily Finance Search API dengan rotasi multi-kunci (TRAVILY_API_KEYS / TAVILY_API_KEYS)
   dan automatic failover/retry pada HTTP 429 / 401 / 403.
2. Brave Search API fallback jika pool kunci Tavily habis.
3. DuckDuckGo HTML parser fallback via aiohttp jika semua API keys tidak tersedia/gagal.
4. In-memory TTL cache (default 15 menit).
"""

import asyncio
import hashlib
import logging
import os
import re
from collections import OrderedDict
from datetime import datetime, timedelta
import json
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, unquote, urlencode

import aiohttp

import monika.core.primitives.clock as clock
from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import async_validate_request_url
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.WebSearch")

_MAX_SEARCH_BODY_BYTES = 2 * 1024 * 1024
_SUPPORTED_TOPICS = ("general", "finance", "news")
_SUPPORTED_TIME_RANGES = ("day", "week", "month", "year")
_DDG_ANTIBOT_MARKERS = (
    "anomaly.js",
    "are you a robot",
    "verify you are human",
    "cf-turnstile",
    "unusual traffic",
    "please enable javascript",
)


async def _read_bounded_text(resp: aiohttp.ClientResponse, max_bytes: int = _MAX_SEARCH_BODY_BYTES) -> str:
    content = getattr(resp, "content", None)
    if content is not None and hasattr(content, "iter_chunked"):
        buf = bytearray()
        async for chunk in content.iter_chunked(65536):
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ValueError(f"Search response exceeded {max_bytes} bytes cap")
        return bytes(buf).decode("utf-8", errors="replace")
    raw_text = await resp.text()
    if len(raw_text.encode("utf-8", errors="replace")) > max_bytes:
        raise ValueError(f"Search response exceeded {max_bytes} bytes cap")
    return raw_text


class SearchMemo:
    """
    Single-flight coalescing per-query mutex to prevent thundering-herd duplicate web searches.
    Ensures that concurrent identical queries share a single in-flight network request.
    """

    def __init__(self):
        self._inflight: Dict[str, asyncio.Future] = {}
        self._lock = asyncio.Lock()

    async def execute_coalesced(
        self,
        cache_key: str,
        coro_factory: Any,
    ) -> Dict[str, Any]:
        async with self._lock:
            if cache_key in self._inflight:
                fut = self._inflight[cache_key]
                is_leader = False
            else:
                loop = asyncio.get_running_loop()
                fut = loop.create_future()
                self._inflight[cache_key] = fut
                is_leader = True

        if not is_leader:
            result = await asyncio.shield(fut)
            res_copy = dict(result)
            res_copy["coalesced"] = True
            return res_copy

        try:
            res = await coro_factory()
            fut.set_result(res)
            return res
        except BaseException as exc:
            fut.set_exception(exc)
            raise
        finally:
            async with self._lock:
                self._inflight.pop(cache_key, None)


class WebSearchService(metaclass=ContainerSingletonMeta):
    """Service pencarian web asinkron dengan rotasi kunci dan multi-tier fallback."""

    _singleton_key = "singleton:web_search_service"

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}
        search_cfg = self.settings.get("search", {})
        self._search_memo = SearchMemo()

        # 1. Parse Tavily keys pool
        def _is_valid_val(val: Any) -> bool:
            if not val:
                return False
            s = str(val).strip()
            return bool(s and not s.startswith("${"))

        candidates = [
            os.getenv("TRAVILY_API_KEYS"),
            os.getenv("TAVILY_API_KEYS"),
            os.getenv("TAVILY_API_KEY"),
            search_cfg.get("tavily_api_keys"),
            search_cfg.get("tavily_api_key"),
        ]

        self._tavily_keys: List[str] = []
        for candidate in candidates:
            if not _is_valid_val(candidate):
                continue
            if isinstance(candidate, str):
                for k in re.split(r"[,;\n\s]+", candidate.strip()):
                    k_clean = k.strip()
                    if _is_valid_val(k_clean) and k_clean not in self._tavily_keys:
                        self._tavily_keys.append(k_clean)
            elif isinstance(candidate, (list, tuple)):
                for k in candidate:
                    k_clean = str(k).strip()
                    if _is_valid_val(k_clean) and k_clean not in self._tavily_keys:
                        self._tavily_keys.append(k_clean)
            if self._tavily_keys:
                break

        self._current_key_index = 0
        self._lock = asyncio.Lock()

        # 2. Brave API Key
        brave_candidates = [
            os.getenv("BRAVE_SEARCH_API_KEY"),
            os.getenv("BRAVE_API_KEY"),
            search_cfg.get("brave_api_key"),
        ]
        self.brave_api_key = ""
        for b_cand in brave_candidates:
            if _is_valid_val(b_cand):
                self.brave_api_key = str(b_cand).strip()
                break

        # 3. Cache TTL & LRU Max Size
        ttl_min = search_cfg.get("cache_ttl_minutes", 15)
        try:
            self.cache_ttl = timedelta(minutes=float(ttl_min))
        except ValueError, TypeError:
            self.cache_ttl = timedelta(minutes=15)

        self._max_cache_size = int(search_cfg.get("max_cache_size", 500))
        self._cache: OrderedDict[str, tuple[datetime, dict]] = OrderedDict()
        self.default_provider = search_cfg.get("default_provider", "tavily")
        self.max_results_per_query = max(1, int(search_cfg.get("max_results_per_query", 5)))

    @property
    def tavily_keys(self) -> List[str]:
        return list(self._tavily_keys)

    @tavily_keys.setter
    def tavily_keys(self, keys: List[str]):
        self._tavily_keys = list(keys)

    def _get_next_tavily_key(self) -> Optional[str]:
        if not self._tavily_keys:
            return None
        key = self._tavily_keys[self._current_key_index % len(self._tavily_keys)]
        self._current_key_index = (self._current_key_index + 1) % len(self._tavily_keys)
        return key

    @property
    def key_count(self) -> int:
        return len(self._tavily_keys)

    def _get_cache_key(self, query: str, topic: str, time_range: str, max_results: int) -> str:
        raw = f"{query.strip().lower()}_{topic}_{time_range}_{max_results}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _put_cache(self, key: str, val: tuple[datetime, dict]) -> None:
        self._cache[key] = val
        self._cache.move_to_end(key)
        while len(self._cache) > self._max_cache_size:
            self._cache.popitem(last=False)

    async def search(
        self,
        query: str,
        topic: str = "general",
        search_depth: str = "advanced",
        time_range: str = "any",
        max_results: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Lakukan pencarian web dengan query yang diberikan.
        Mengembalikan dict hasil terstruktur dengan fallback berjenjang dan single-flight deduplication.
        """
        eff_max_results = int(max_results) if max_results is not None else self.max_results_per_query
        if not query or not query.strip():
            return {
                "query": "",
                "provider": "none",
                "answer": "",
                "results": [],
                "cached": False,
            }

        norm_topic = topic.strip().lower() if isinstance(topic, str) and topic.strip() else "general"
        norm_depth = (
            search_depth.strip().lower() if isinstance(search_depth, str) and search_depth.strip() else "advanced"
        )
        norm_range = time_range.strip().lower() if isinstance(time_range, str) and time_range.strip() else "any"
        cache_key = self._get_cache_key(query, norm_topic, norm_range, eff_max_results)

        # Check Cache
        async with self._lock:
            if cache_key in self._cache:
                cached_at, cached_result = self._cache[cache_key]
                if clock.now() - cached_at < self.cache_ttl:
                    logger.debug(f"[WebSearch] Cache hit for query: {query[:50]}")
                    self._cache.move_to_end(cache_key)
                    res = dict(cached_result)
                    res["cached"] = True
                    return res
                else:
                    del self._cache[cache_key]

        return await self._search_memo.execute_coalesced(
            cache_key,
            lambda: self._execute_search_pipeline(
                query=query,
                topic=norm_topic,
                search_depth=norm_depth,
                time_range=norm_range,
                max_results=eff_max_results,
                cache_key=cache_key,
            ),
        )

    async def _execute_search_pipeline(
        self,
        query: str,
        topic: str,
        search_depth: str,
        time_range: str,
        max_results: int,
        cache_key: str,
    ) -> Dict[str, Any]:
        """Eksekusi multi-tier fallback pencarian saat cache miss."""
        # Tier 1: Tavily API with multi-key round-robin rotation
        if self._tavily_keys:
            tavily_res = await self._search_tavily_with_rotation(
                query=query,
                topic=topic,
                search_depth=search_depth,
                time_range=time_range,
                max_results=max_results,
            )
            if tavily_res and tavily_res.get("results"):
                tavily_res["cached"] = False
                async with self._lock:
                    self._put_cache(cache_key, (clock.now(), tavily_res))
                return tavily_res

        # Tier 2: Brave Search API Fallback
        if self.brave_api_key:
            logger.info(f"[WebSearch] Attempting Brave Search fallback for: {query[:50]}")
            brave_res = await self._search_brave(query=query, max_results=max_results)
            if brave_res and brave_res.get("results"):
                brave_res["cached"] = False
                async with self._lock:
                    self._put_cache(cache_key, (clock.now(), brave_res))
                return brave_res

        # Tier 3: DuckDuckGo HTML Fallback (NEVER negative-cache empty/error/anti-bot results)
        logger.info(f"[WebSearch] Attempting DuckDuckGo HTML fallback for: {query[:50]}")
        ddg_res = await self._search_duckduckgo(query=query, max_results=max_results)
        ddg_res["cached"] = False
        if ddg_res.get("results") and not ddg_res.get("error") and not ddg_res.get("blocked_by_antibot"):
            async with self._lock:
                self._put_cache(cache_key, (clock.now(), ddg_res))
            return ddg_res

        # Tier 4: Lightweight Wikipedia MediaWiki fallback for evergreen factual queries
        wiki_res = await self._search_wikipedia(query=query, max_results=max_results)
        if wiki_res and wiki_res.get("results"):
            wiki_res["cached"] = False
            async with self._lock:
                self._put_cache(cache_key, (clock.now(), wiki_res))
            return wiki_res

        return ddg_res

    async def _search_tavily_with_rotation(
        self,
        query: str,
        topic: str,
        search_depth: str,
        time_range: str,
        max_results: int,
    ) -> Optional[Dict[str, Any]]:
        """Mengeksekusi request Tavily dengan failover rotasi kunci jika kena 429 atau 401/403."""
        total_keys = len(self._tavily_keys)
        if total_keys == 0:
            return None

        endpoint = "https://api.tavily.com/search"

        async with self._lock:
            start_idx = self._current_key_index

        for attempt in range(total_keys):
            key_idx = (start_idx + attempt) % total_keys
            api_key = self._tavily_keys[key_idx]

            payload: Dict[str, Any] = {
                "api_key": api_key,
                "query": query,
                "topic": topic if topic in _SUPPORTED_TOPICS else "general",
                "search_depth": search_depth if search_depth in ("basic", "advanced") else "advanced",
                "max_results": max(1, min(max_results, 10)),
                "include_answer": True,
                "include_raw_content": False,
            }
            if time_range in _SUPPORTED_TIME_RANGES:
                payload["time_range"] = time_range

            try:
                timeout = aiohttp.ClientTimeout(total=20)
                session = await HttpClientFactory.get_instance().get_public_session()
                async with session.post(endpoint, json=payload, timeout=timeout) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        results = []
                        for item in data.get("results", []):
                            results.append(
                                {
                                    "title": PromptInjectionScanner.sanitize_or_block(
                                        str(item.get("title", "")), source="web_search_tavily"
                                    ),
                                    "url": item.get("url", ""),
                                    "content": PromptInjectionScanner.sanitize_or_block(
                                        str(item.get("content", "")), source="web_search_tavily"
                                    ),
                                    "score": item.get("score"),
                                    "published_date": item.get("published_date"),
                                }
                            )
                        async with self._lock:
                            self._current_key_index = (key_idx + 1) % total_keys

                        return {
                            "query": query,
                            "provider": "tavily",
                            "source": "tavily",
                            "answer": data.get("answer", ""),
                            "results": results,
                            "total_results": len(results),
                        }
                    elif resp.status in (429, 401, 403):
                        logger.warning(
                            f"[WebSearch] Tavily key idx={key_idx} failed (HTTP {resp.status}). Rotating to next key..."
                        )
                        async with self._lock:
                            self._current_key_index = (key_idx + 1) % total_keys
                        continue
                    else:
                        text_err = await resp.text()
                        logger.warning(f"[WebSearch] Tavily request failed with HTTP {resp.status}: {text_err[:100]}")
                        async with self._lock:
                            self._current_key_index = (key_idx + 1) % total_keys
                        continue
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"[WebSearch] Exception connecting to Tavily (key idx={key_idx}): {e}")
                async with self._lock:
                    self._current_key_index = (key_idx + 1) % total_keys
                continue

        logger.error("[WebSearch] All Tavily API keys exhausted or rate-limited.")
        return None

    async def _search_brave(self, query: str, max_results: int = 5) -> Optional[Dict[str, Any]]:
        """Fallback pencarian via Brave Search API."""
        if not self.brave_api_key:
            return None

        endpoint = "https://api.search.brave.com/res/v1/web/search"
        headers = {
            "Accept": "application/json",
            "X-Subscription-Token": self.brave_api_key,
        }
        params = {
            "q": query,
            "count": max(1, min(max_results, 10)),
        }

        try:
            timeout = aiohttp.ClientTimeout(total=15)
            session = await HttpClientFactory.get_instance().get_public_session()
            async with session.get(endpoint, headers=headers, params=params, timeout=timeout) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    web_results = data.get("web", {}).get("results", [])
                    results = []
                    for item in web_results:
                        results.append(
                            {
                                "title": PromptInjectionScanner.sanitize_or_block(
                                    str(item.get("title", "")), source="web_search_brave"
                                ),
                                "url": item.get("url", ""),
                                "content": PromptInjectionScanner.sanitize_or_block(
                                    str(item.get("description", "")), source="web_search_brave"
                                ),
                                "score": None,
                                "published_date": item.get("page_age"),
                            }
                        )
                    return {
                        "query": query,
                        "provider": "brave",
                        "source": "brave",
                        "answer": "",
                        "results": results,
                        "total_results": len(results),
                    }
                else:
                    logger.warning(f"[WebSearch] Brave Search returned HTTP {resp.status}")
                    return None
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[WebSearch] Brave Search request failed: {e}")
            return None

    async def _search_duckduckgo(self, query: str, max_results: int = 5) -> Dict[str, Any]:
        """Fallback web scraping dari DuckDuckGo HTML via aiohttp & bs4."""
        endpoint = "https://html.duckduckgo.com/html/"
        data_payload = {"q": query}
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            )
        }

        results: List[Dict[str, Any]] = []
        error_msg: Optional[str] = None
        blocked_by_antibot = False
        blocked_reason: Optional[str] = None

        try:
            timeout = aiohttp.ClientTimeout(total=15)
            session = await HttpClientFactory.get_instance().get_public_session()
            async with session.post(endpoint, data=data_payload, headers=headers, timeout=timeout) as resp:
                if resp.status == 200:
                    html_text = await _read_bounded_text(resp, _MAX_SEARCH_BODY_BYTES)
                    from bs4 import BeautifulSoup

                    soup = BeautifulSoup(html_text, "html.parser")
                    result_blocks = soup.find_all("div", class_="result")

                    for block in result_blocks:
                        if len(results) >= max_results:
                            break
                        title_elem = block.find("a", class_="result__a")
                        snippet_elem = block.find("a", class_="result__snippet")
                        if title_elem:
                            raw_title = title_elem.get_text(strip=True)
                            raw_href = title_elem.get("href")
                            raw_link = str(raw_href[0] if isinstance(raw_href, list) else (raw_href or ""))
                            actual_url = raw_link
                            if "uddg=" in raw_link:
                                match = re.search(r"uddg=([^&]+)", raw_link)
                                if match:
                                    actual_url = unquote(match.group(1))

                            raw_snippet = snippet_elem.get_text(strip=True) if snippet_elem else ""
                            title = PromptInjectionScanner.sanitize_or_block(raw_title, source="web_search_ddg")
                            snippet = (
                                PromptInjectionScanner.sanitize_or_block(raw_snippet, source="web_search_ddg")
                                if raw_snippet
                                else ""
                            )
                            results.append(
                                {
                                    "title": title,
                                    "url": actual_url,
                                    "content": snippet,
                                    "score": None,
                                    "published_date": None,
                                }
                            )
                    if not results:
                        lower_html = html_text.lower()
                        if any(marker in lower_html for marker in _DDG_ANTIBOT_MARKERS):
                            blocked_by_antibot = True
                            blocked_reason = "antibot_challenge"
                            error_msg = "DuckDuckGo returned anti-bot challenge page"
                elif resp.status in (202, 403, 429, 503):
                    blocked_by_antibot = True
                    blocked_reason = "antibot_challenge"
                    error_msg = f"DuckDuckGo anti-bot/challenge HTTP {resp.status}"
                else:
                    error_msg = f"DuckDuckGo returned HTTP {resp.status}"
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[WebSearch] DuckDuckGo fallback scraping failed: {e}")
            error_msg = str(e)

        payload: Dict[str, Any] = {
            "query": query,
            "provider": "duckduckgo",
            "source": "duckduckgo",
            "answer": "",
            "results": results,
            "total_results": len(results),
        }
        if error_msg:
            payload["error"] = error_msg
        if blocked_by_antibot:
            payload["blocked_by_antibot"] = True
            payload["blocked_reason"] = blocked_reason
        return payload

    async def _search_wikipedia(self, query: str, max_results: int = 5) -> Optional[Dict[str, Any]]:
        """Evergreen public knowledge fallback via MediaWiki search API."""
        clean_query = (query or "").strip()
        if not clean_query:
            return None
        params = urlencode(
            {
                "action": "query",
                "list": "search",
                "srsearch": clean_query,
                "format": "json",
                "utf8": "1",
                "srlimit": str(max(1, min(max_results, 10))),
            }
        )
        endpoint = f"https://en.wikipedia.org/w/api.php?{params}"
        try:
            safe_url = await async_validate_request_url(endpoint)
            timeout = aiohttp.ClientTimeout(total=10)
            session = await HttpClientFactory.get_instance().get_public_session()
            async with session.get(safe_url, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                raw_text = await _read_bounded_text(resp, _MAX_SEARCH_BODY_BYTES)
                data = json.loads(raw_text)
                items = data.get("query", {}).get("search", []) if isinstance(data, dict) else []
                results: List[Dict[str, Any]] = []
                for item in items[:max_results]:
                    if not isinstance(item, dict):
                        continue
                    title_raw = str(item.get("title", "")).strip()
                    snippet_html = str(item.get("snippet", ""))
                    from monika.core.native.rust_bridge import strip_html_utf8

                    stripped = strip_html_utf8(snippet_html, max_chars=max(len(snippet_html), 1000))
                    if stripped is not None:
                        snippet_clean = stripped.strip()
                    else:
                        from bs4 import BeautifulSoup

                        snippet_clean = BeautifulSoup(snippet_html, "html.parser").get_text(" ", strip=True)
                    page_url = f"https://en.wikipedia.org/wiki/{quote_plus(title_raw.replace(' ', '_'))}"
                    results.append(
                        {
                            "title": PromptInjectionScanner.sanitize_or_block(title_raw, source="web_search_wikipedia"),
                            "url": page_url,
                            "content": PromptInjectionScanner.sanitize_or_block(
                                snippet_clean, source="web_search_wikipedia"
                            )
                            if snippet_clean
                            else "",
                            "score": None,
                            "published_date": item.get("timestamp"),
                        }
                    )
                if not results:
                    return None
                return {
                    "query": query,
                    "provider": "wikipedia",
                    "source": "wikipedia",
                    "answer": "",
                    "results": results,
                    "total_results": len(results),
                }
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"[WebSearch] Wikipedia fallback unavailable: {e}")
            return None

    @classmethod
    def get_instance(cls, settings: Optional[dict] = None) -> "WebSearchService":
        return resolve_container_singleton(
            cls._singleton_key,
            lambda: cls(settings=settings),
        )

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)


def get_web_search_service(settings: Optional[dict] = None) -> WebSearchService:
    if isinstance(WebSearchService, type):
        return WebSearchService.get_instance(settings) if settings is not None else WebSearchService.get_instance()
    return WebSearchService(settings=settings) if settings is not None else WebSearchService()


# Alias for backward compatibility and clean consumer usage
WebSearch = WebSearchService
