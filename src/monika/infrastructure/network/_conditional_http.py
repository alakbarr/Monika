"""In-memory ETag / Last-Modified conditional header cache for HttpClientFactory."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Optional

from monika.core.primitives.bounded_lru_cache import BoundedLRUCache


class ConditionalHeaderCache:
    """Bounded in-memory ETag / Last-Modified cache (never persisted to SQLite WAL)."""

    def __init__(self, maxsize: int = 256, ttl_seconds: float = 86400.0) -> None:
        self._cache: BoundedLRUCache[str, tuple[Optional[str], Optional[str]]] = BoundedLRUCache(
            maxsize=maxsize,
            default_ttl_seconds=ttl_seconds,
        )

    def apply_headers(self, url: str, headers: dict[str, str]) -> None:
        """Attach cached conditional validators when not already supplied by caller."""
        entry = self._cache.get(url)
        if entry is None:
            return
        etag, last_modified = entry
        lowered = {k.lower() for k in headers}
        if etag and "if-none-match" not in lowered:
            headers["If-None-Match"] = etag
        if last_modified and "if-modified-since" not in lowered:
            headers["If-Modified-Since"] = last_modified

    def store_from_response(self, url: str, resp_headers: Mapping[str, str]) -> None:
        """Persist response ETag / Last-Modified validators strictly in memory."""
        raw_etag = resp_headers.get("ETag") or resp_headers.get("etag")
        raw_lm = resp_headers.get("Last-Modified") or resp_headers.get("last-modified")
        etag = raw_etag.strip() if isinstance(raw_etag, str) and raw_etag.strip() else None
        lm = raw_lm.strip() if isinstance(raw_lm, str) and raw_lm.strip() else None
        if etag is not None or lm is not None:
            self._cache.put(url, (etag, lm))
