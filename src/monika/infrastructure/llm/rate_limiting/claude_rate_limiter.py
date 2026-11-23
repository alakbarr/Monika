import asyncio
import hashlib
import logging
import threading
import time
from typing import ClassVar
import weakref

logger = logging.getLogger("TradingAgent.ClaudeRateLimiter")


class ClaudeRateLimiter:
    """Sliding-window monotonic rate limiter for Claude API calls, partitioned by credential hash."""

    _sync_lock: ClassVar[threading.RLock] = threading.RLock()
    _locks: ClassVar[weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]] = weakref.WeakKeyDictionary()
    _call_times: ClassVar[dict[str, list[float]]] = {}
    _token_history: ClassVar[dict[str, list[tuple[float, int]]]] = {}
    _last_session_start: ClassVar[dict[str, float]] = {}

    # Conservative limits: 50 calls/minute max (Sonnet tier has higher limits)
    MAX_CALLS_PER_MINUTE: ClassVar[int] = 50
    MAX_TOKENS_PER_MINUTE: ClassVar[int] = 100_000
    MIN_DELAY_BETWEEN_SESSIONS: ClassVar[float] = 2.0  # seconds between new sessions

    @classmethod
    def _bucket_for_key(cls, key_id: str = "") -> str:
        raw = str(key_id or "").strip()
        if not raw:
            return "default"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    @classmethod
    def _get_lock(cls) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with cls._sync_lock:
            lock = cls._locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                cls._locks[loop] = lock
            return lock

    @classmethod
    async def acquire_session_slot(
        cls,
        model_name: str = "",
        estimated_tokens: int = 0,
        provider_name: str = "",
        key_id: str = "",
    ) -> None:
        """Wait until it's safe to start a new Claude session without holding locks during sleep."""
        # Only rate-limit direct Anthropic API calls; OpenCode/Claude Agent have independent limits
        if provider_name and provider_name.lower() != "anthropic":
            return
        if model_name and "claude" not in model_name.lower():
            return

        bucket = cls._bucket_for_key(key_id)

        while True:
            wait_time = 0.0
            async with cls._get_lock():
                with cls._sync_lock:
                    now = time.monotonic()

                    call_times = [t for t in cls._call_times.get(bucket, []) if 0.0 <= (now - t) < 60.0]
                    token_history = [
                        item for item in cls._token_history.get(bucket, []) if 0.0 <= (now - item[0]) < 60.0
                    ]
                    cls._call_times[bucket] = call_times
                    cls._token_history[bucket] = token_history
                    last_start = cls._last_session_start.get(bucket, 0.0)

                    # Guard against monotonic clock comparisons before first recorded session
                    if len(call_times) >= cls.MAX_CALLS_PER_MINUTE:
                        oldest = call_times[0]
                        wait_time = max(wait_time, 60.0 - (now - oldest) + 0.1)

                    if estimated_tokens > 0:
                        current_tokens = sum(tokens for _, tokens in token_history)
                        if current_tokens + estimated_tokens > cls.MAX_TOKENS_PER_MINUTE:
                            oldest_item = token_history[0] if token_history else (now, 0)
                            wait_time = max(wait_time, 60.0 - (now - oldest_item[0]) + 0.1)

                    if 0.0 < last_start <= now:
                        time_since_last = now - last_start
                        if time_since_last < cls.MIN_DELAY_BETWEEN_SESSIONS:
                            wait_time = max(wait_time, cls.MIN_DELAY_BETWEEN_SESSIONS - time_since_last)
                    elif last_start > now:
                        cls._last_session_start.pop(bucket, None)

                    if wait_time <= 0.0:
                        ts = time.monotonic()
                        call_times.append(ts)
                        if estimated_tokens > 0:
                            token_history.append((ts, estimated_tokens))
                        cls._last_session_start[bucket] = ts
                        return

            # Sleep outside both locks so other coroutines/buckets are not blocked
            if wait_time >= 3.0:
                logger.warning(f"Claude rate limiter throttled: waiting {wait_time:.1f}s")
            else:
                logger.info(f"Claude rate limiter throttled: waiting {wait_time:.1f}s")
            await asyncio.sleep(wait_time)

    @classmethod
    def reset(cls) -> None:
        """Reset recorded call/token windows and session timestamps (for test isolation)."""
        with cls._sync_lock:
            cls._call_times.clear()
            cls._token_history.clear()
            cls._last_session_start.clear()

    @classmethod
    def get_current_rpm(cls, key_id: str = "") -> int:
        bucket = cls._bucket_for_key(key_id)
        with cls._sync_lock:
            now = time.monotonic()
            return len([t for t in cls._call_times.get(bucket, []) if 0.0 <= (now - t) < 60.0])

    @classmethod
    def get_current_tpm(cls, key_id: str = "") -> int:
        bucket = cls._bucket_for_key(key_id)
        with cls._sync_lock:
            now = time.monotonic()
            return sum(tokens for t, tokens in cls._token_history.get(bucket, []) if 0.0 <= (now - t) < 60.0)
