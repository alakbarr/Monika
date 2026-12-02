"""Unified FRED API coordinator with pacing, shared TTL cache, singleflight, and retry hooks."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import time
from typing import Any, Optional
import weakref

import aiohttp

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.core.primitives.bounded_lru_cache import BoundedLRUCache
from monika.infrastructure.llm.rate_limiting.http_retry import fetch_with_retry

FRED_OBSERVATIONS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_DEFAULT_MAX_CONCURRENT = 2
FRED_DEFAULT_MIN_INTERVAL_SECONDS = 0.55
FRED_DEFAULT_MAX_RETRIES = 4
FRED_DEFAULT_BASE_DELAY_SECONDS = 1.0
FRED_DEFAULT_TIMEOUT_SECONDS = 15
FRED_DEFAULT_DAILY_TTL_SECONDS = 5400.0

SERIES_TTL_SECONDS: dict[str, float] = {
    # Quarterly series (6h)
    "A191RL1Q225SBEA": 21600.0,
    "CLVMNACSCAB1GQEA19": 21600.0,
    # Monthly series (4h)
    "FEDFUNDS": 14400.0,
    "CUSR0000SACL1E": 14400.0,
    "CPIAUCSL": 14400.0,
    "CPILFESL": 14400.0,
    "CUSR0000SEHA": 14400.0,
    "CUSR0000SASLE": 14400.0,
    "PAYEMS": 14400.0,
    "UNRATE": 14400.0,
    "CES0500000003": 14400.0,
    "CIVPART": 14400.0,
    "PCEPI": 14400.0,
    "PCEPILFE": 14400.0,
    "UMCSENT": 14400.0,
    "MICH": 14400.0,
    "IRLTLT01DEM156N": 14400.0,
    "IRLTLT01GBM156N": 14400.0,
    "IRLTLT01JPM156N": 14400.0,
    "IRLTLT01AUM156N": 14400.0,
    # Weekly series (2h)
    "WALCL": 7200.0,
    "WTREGEN": 7200.0,
    "ECBASSETSW": 7200.0,
}


def _consume_future_exc(fut: asyncio.Future[Any]) -> None:
    """Retrieve exception on abandoned singleflight futures so GC never logs warnings."""
    if not fut.cancelled():
        fut.exception()


class FREDClientCoordinator(metaclass=ContainerSingletonMeta):
    """Process-wide FRED HTTP coordinator preventing burst 500s and cross-fetcher duplication."""

    _singleton_key = "singleton:fred_client_coordinator"

    def __init__(
        self,
        *,
        max_concurrent: int = FRED_DEFAULT_MAX_CONCURRENT,
        min_interval_seconds: float = FRED_DEFAULT_MIN_INTERVAL_SECONDS,
    ) -> None:
        self.max_concurrent = max(1, int(max_concurrent))
        self.base_interval_seconds = max(0.0, float(min_interval_seconds))
        self.max_interval_seconds = max(self.base_interval_seconds * 4.0, self.base_interval_seconds)
        self.current_interval_seconds = self.base_interval_seconds

        self._next_allowed_ts: float = 0.0
        self._cooldown_until: float = 0.0
        self._semaphores: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
            weakref.WeakKeyDictionary()
        )
        self._pace_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )
        self._obs_cache: BoundedLRUCache[tuple[int, str], tuple[list[dict[str, Any]], int]] = BoundedLRUCache(
            maxsize=256,
            default_ttl_seconds=FRED_DEFAULT_DAILY_TTL_SECONDS,
        )
        self._in_flight: dict[tuple[int, str, int], asyncio.Future[Optional[list[dict[str, Any]]]]] = {}

    @classmethod
    def get_instance(cls) -> FREDClientCoordinator:
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)

    def configure(
        self,
        *,
        max_concurrent: Optional[int] = None,
        min_interval_seconds: Optional[float] = None,
    ) -> None:
        """Apply runtime tuning overrides from settings without clearing cached observations."""
        if max_concurrent is not None:
            new_conc = max(1, int(max_concurrent))
            if new_conc != self.max_concurrent:
                self.max_concurrent = new_conc
                self._semaphores.clear()
        if min_interval_seconds is not None:
            self.base_interval_seconds = max(0.0, float(min_interval_seconds))
            self.max_interval_seconds = max(self.base_interval_seconds * 4.0, self.base_interval_seconds)
            self.current_interval_seconds = self.base_interval_seconds

    @staticmethod
    def ttl_for(series_id: str) -> float:
        """Return release-cadence TTL with deterministic +-8% stagger to avoid synchronized expiry."""
        base = SERIES_TTL_SECONDS.get(series_id, FRED_DEFAULT_DAILY_TTL_SECONDS)
        stagger = ((sum(ord(ch) for ch in series_id) % 17) - 8) / 100.0
        return base * (1.0 + stagger)

    def _get_semaphore(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
        sem = self._semaphores.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(self.max_concurrent)
            self._semaphores[loop] = sem
        return sem

    def _get_pace_lock(self, loop: asyncio.AbstractEventLoop) -> asyncio.Lock:
        lock = self._pace_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._pace_locks[loop] = lock
        return lock

    def _on_congestion(self, _status: int, retry_after: Optional[float]) -> None:
        now = time.monotonic()
        if self.base_interval_seconds > 0.0:
            self.current_interval_seconds = min(
                self.max_interval_seconds,
                max(self.base_interval_seconds, self.current_interval_seconds * 1.5),
            )
            penalty = retry_after if retry_after is not None else self.current_interval_seconds
        else:
            penalty = retry_after if retry_after is not None else 0.0
        if penalty > 0.0:
            self._cooldown_until = max(self._cooldown_until, now + penalty)

    def _on_success(self) -> None:
        if self.current_interval_seconds > self.base_interval_seconds:
            self.current_interval_seconds = max(self.base_interval_seconds, self.current_interval_seconds * 0.85)

    async def _acquire_pacing_slot(self, loop: asyncio.AbstractEventLoop) -> None:
        if self.current_interval_seconds <= 0.0 and self._cooldown_until <= 0.0:
            return
        async with self._get_pace_lock(loop):
            now = time.monotonic()
            target = max(self._next_allowed_ts, self._cooldown_until)
            if target > now:
                await asyncio.sleep(target - now)
                now = time.monotonic()
            self._next_allowed_ts = now + self.current_interval_seconds

    async def fetch_observations(
        self,
        series_id: str,
        api_key: str,
        *,
        limit: int = 45,
        api_url: str = FRED_OBSERVATIONS_URL,
        session: Optional[aiohttp.ClientSession] = None,
        fetch_fn: Optional[Callable[..., Awaitable[Any]]] = None,
        max_retries: int = FRED_DEFAULT_MAX_RETRIES,
        base_delay: float = FRED_DEFAULT_BASE_DELAY_SECONDS,
        timeout: int = FRED_DEFAULT_TIMEOUT_SECONDS,
        use_cache: bool = True,
    ) -> Optional[list[dict[str, Any]]]:
        """Fetch FRED observations through shared cache, singleflight coalescing, and paced retries."""
        if not series_id or not api_key:
            return None

        scope_id = id(session) if session is not None else 0
        cache_key = (scope_id, series_id)
        if use_cache:
            cached = self._obs_cache.get(cache_key)
            if cached is not None:
                obs_list, fetched_limit = cached
                if fetched_limit >= limit:
                    return obs_list[:limit]

        sf_key = (scope_id, series_id, int(limit))
        existing_fut = self._in_flight.get(sf_key)
        if existing_fut is not None:
            return await asyncio.shield(existing_fut)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Optional[list[dict[str, Any]]]] = loop.create_future()
        fut.add_done_callback(_consume_future_exc)
        self._in_flight[sf_key] = fut

        caller = fetch_fn if fetch_fn is not None else fetch_with_retry

        async def _before_attempt(_attempt: int) -> None:
            await self._acquire_pacing_slot(loop)

        try:
            async with self._get_semaphore(loop):
                data = await caller(
                    api_url,
                    params={
                        "series_id": series_id,
                        "api_key": api_key,
                        "file_type": "json",
                        "sort_order": "desc",
                        "limit": str(limit),
                    },
                    timeout=timeout,
                    max_retries=max_retries,
                    base_delay=base_delay,
                    session=session,
                    before_attempt=_before_attempt,
                    on_retryable_status=self._on_congestion,
                    on_success=self._on_success,
                )

            result: Optional[list[dict[str, Any]]]
            if not data or not isinstance(data, dict):
                result = None
            else:
                observations = data.get("observations", [])
                if isinstance(observations, list):
                    if observations and use_cache:
                        self._obs_cache.put(cache_key, (observations, limit), ttl_seconds=self.ttl_for(series_id))
                    result = observations
                else:
                    result = []

            fut.set_result(result)
            return result
        except asyncio.CancelledError:
            fut.cancel()
            raise
        except Exception as exc:
            fut.set_exception(exc)
            raise
        finally:
            self._in_flight.pop(sf_key, None)


async def fetch_fred_observations(
    series_id: str,
    api_key: str,
    *,
    limit: int = 45,
    api_url: str = FRED_OBSERVATIONS_URL,
    session: Optional[aiohttp.ClientSession] = None,
    fetch_fn: Optional[Callable[..., Awaitable[Any]]] = None,
    max_retries: int = FRED_DEFAULT_MAX_RETRIES,
    base_delay: float = FRED_DEFAULT_BASE_DELAY_SECONDS,
    timeout: int = FRED_DEFAULT_TIMEOUT_SECONDS,
    use_cache: bool = True,
) -> Optional[list[dict[str, Any]]]:
    """Convenience wrapper delegating to the process-wide `FREDClientCoordinator`."""
    return await FREDClientCoordinator.get_instance().fetch_observations(
        series_id,
        api_key,
        limit=limit,
        api_url=api_url,
        session=session,
        fetch_fn=fetch_fn,
        max_retries=max_retries,
        base_delay=base_delay,
        timeout=timeout,
        use_cache=use_cache,
    )


__all__ = [
    "FREDClientCoordinator",
    "FRED_DEFAULT_BASE_DELAY_SECONDS",
    "FRED_DEFAULT_DAILY_TTL_SECONDS",
    "FRED_DEFAULT_MAX_CONCURRENT",
    "FRED_DEFAULT_MAX_RETRIES",
    "FRED_DEFAULT_MIN_INTERVAL_SECONDS",
    "FRED_DEFAULT_TIMEOUT_SECONDS",
    "FRED_OBSERVATIONS_URL",
    "SERIES_TTL_SECONDS",
    "fetch_fred_observations",
]
