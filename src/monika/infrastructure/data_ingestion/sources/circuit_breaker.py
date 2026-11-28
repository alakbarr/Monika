"""
File: data_sources/circuit_breaker.py
Data Feed Circuit Breaker & Freshness Sentinel.
Monitors freshness across MT5 ticks, FRED macro series, Finnhub news,
and Economic Calendar. Thread-safe across all state transitions and uses unified clock.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.core.primitives import clock
from monika.core.validation.market_calendar import is_forex_market_closed

logger = logging.getLogger("TradingAgent.DataSources.CircuitBreaker")


def _now_epoch() -> float:
    return clock.now().timestamp()


@dataclass
class FeedStatus:
    name: str
    last_heartbeat: Optional[float] = None
    ttl_seconds: float = 300.0
    is_critical: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)
    tripped: bool = False
    trip_reason: Optional[str] = None
    trip_timestamp: Optional[float] = None
    cooldown_seconds: float = 300.0

    @property
    def age_seconds(self) -> float:
        if self.last_heartbeat is None:
            return float("inf")
        return max(0.0, _now_epoch() - self.last_heartbeat)

    @property
    def is_stale(self) -> bool:
        return self.age_seconds > self.ttl_seconds


class DataFeedCircuitBreaker(metaclass=ContainerSingletonMeta):
    """
    Central circuit breaker for all incoming data feeds (MT5, FRED, Finnhub, Calendar, Sentiment).
    Prevents execution on stale/hallucinated macro data by tripping safety gates.
    """

    _singleton_key = "singleton:data_feed_circuit_breaker"
    DEFAULT_TTLS: Dict[str, float] = {
        "mt5_ticks": 120.0,
        "fred": 345600.0,
        "finnhub": 3600.0,
        "economic_calendar": 21600.0,
        "sentiment": 7200.0,
        "market_quotes": 300.0,
    }
    WEEKEND_EXEMPT_MARKET_FEEDS: frozenset[str] = frozenset({"mt5_ticks", "market_quotes", "sentiment"})

    @classmethod
    def _is_expected_market_closure(cls, feed_key: str, now_ts: float) -> bool:
        if feed_key not in cls.WEEKEND_EXEMPT_MARKET_FEEDS:
            return False
        return is_forex_market_closed(datetime.fromtimestamp(now_ts, tz=timezone.utc))

    def __init__(self, custom_ttls: Optional[Dict[str, float]] = None):
        self.ttls = dict(self.DEFAULT_TTLS)
        if custom_ttls:
            self.ttls.update(custom_ttls)

        self._lock = threading.RLock()
        self._feeds: Dict[str, FeedStatus] = {}
        for name, ttl in self.ttls.items():
            self._feeds[name] = FeedStatus(name=name, ttl_seconds=ttl)

    def record_feed_heartbeat(
        self,
        feed_name: str,
        timestamp: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Record fresh arrival of data for feed_name, resetting trip if previously stale."""
        key = feed_name.strip().lower()
        now_ts = timestamp if timestamp is not None else _now_epoch()

        with self._lock:
            if key not in self._feeds:
                ttl = self.ttls.get(key, 300.0)
                self._feeds[key] = FeedStatus(name=key, ttl_seconds=ttl)

            feed = self._feeds[key]
            feed.last_heartbeat = now_ts
            if metadata:
                feed.metadata.update(metadata)

            is_stale_trip = bool(feed.trip_reason and "stale" in feed.trip_reason.lower())
            is_cooldown_expired = feed.trip_timestamp is None or (now_ts - feed.trip_timestamp) >= feed.cooldown_seconds
            is_fresh = max(0.0, now_ts - feed.last_heartbeat) <= feed.ttl_seconds
            if feed.tripped and is_fresh and (is_stale_trip or is_cooldown_expired):
                self.reset(key, reason="Fresh data received")

    def check_feed(self, feed_name: str, now: Optional[float] = None) -> Dict[str, Any]:
        """Check status of a single feed."""
        key = feed_name.strip().lower()
        with self._lock:
            feed = self._feeds.get(key)
            if not feed:
                return {
                    "name": key,
                    "registered": False,
                    "stale": True,
                    "age_seconds": float("inf"),
                    "ttl_seconds": self.ttls.get(key, 300.0),
                    "tripped": False,
                }

            now_ts = now if now is not None else _now_epoch()
            age = max(0.0, now_ts - feed.last_heartbeat) if feed.last_heartbeat else float("inf")
            market_closed = self._is_expected_market_closure(key, now_ts)
            stale = False if market_closed else age > feed.ttl_seconds
            return {
                "name": key,
                "registered": True,
                "stale": stale,
                "market_closed": market_closed,
                "age_seconds": round(age, 2),
                "ttl_seconds": feed.ttl_seconds,
                "last_heartbeat": feed.last_heartbeat,
                "tripped": feed.tripped,
                "trip_reason": feed.trip_reason,
            }

    def is_feed_stale(
        self, feed_name: str, max_age_seconds: Optional[float] = None, now: Optional[float] = None
    ) -> bool:
        """Check if feed_name is older than its TTL or max_age_seconds."""
        key = feed_name.strip().lower()
        with self._lock:
            now_ts = now if now is not None else _now_epoch()
            if self._is_expected_market_closure(key, now_ts):
                return False
            feed = self._feeds.get(key)
            if not feed or feed.last_heartbeat is None:
                return True
            threshold = max_age_seconds if max_age_seconds is not None else feed.ttl_seconds
            return max(0.0, now_ts - feed.last_heartbeat) > threshold

    def trip(self, feed_name: str, reason: str, cooldown_seconds: float = 300.0) -> bool:
        """Trip circuit breaker for feed_name and emit CircuitBreakerEvent."""
        key = feed_name.strip().lower()
        with self._lock:
            if key not in self._feeds:
                self._feeds[key] = FeedStatus(name=key, ttl_seconds=self.ttls.get(key, 300.0))

            feed = self._feeds[key]
            feed.tripped = True
            feed.trip_reason = reason
            feed.trip_timestamp = _now_epoch()
            feed.cooldown_seconds = cooldown_seconds

        logger.critical(f"[DataFeedCircuitBreaker] TRIPPED on '{key}': {reason}")
        self._publish_event(component=f"DataFeed:{key}", reason=reason, is_active=True, cooldown=int(cooldown_seconds))
        return True

    def reset(self, feed_name: Optional[str] = None, reason: str = "Manual reset") -> bool:
        """Reset circuit breaker for a specific feed or all feeds."""
        reset_keys: List[str] = []
        with self._lock:
            if feed_name is not None:
                key = feed_name.strip().lower()
                if key in self._feeds and self._feeds[key].tripped:
                    self._feeds[key].tripped = False
                    self._feeds[key].trip_reason = None
                    self._feeds[key].trip_timestamp = None
                    reset_keys.append(key)
            else:
                for key, feed in self._feeds.items():
                    if feed.tripped:
                        feed.tripped = False
                        feed.trip_reason = None
                        feed.trip_timestamp = None
                        reset_keys.append(key)

        for key in reset_keys:
            if feed_name is not None:
                logger.info(f"[DataFeedCircuitBreaker] Reset feed '{key}': {reason}")
            self._publish_event(component=f"DataFeed:{key}", reason=reason, is_active=False)
        if feed_name is None and reset_keys:
            logger.info(f"[DataFeedCircuitBreaker] Reset all feeds: {reason}")
        return len(reset_keys) > 0

    def is_tripped(self, feed_name: Optional[str] = None) -> bool:
        """Check if any critical feed or a specific feed is currently tripped."""
        with self._lock:
            if feed_name is not None:
                key = feed_name.strip().lower()
                return self._feeds[key].tripped if key in self._feeds else False
            return any(feed.tripped for feed in self._feeds.values())

    def get_tripped_feeds(self) -> Dict[str, Dict[str, Any]]:
        """Return all currently tripped feeds and reasons."""
        tripped = {}
        with self._lock:
            for name, feed in self._feeds.items():
                if feed.tripped:
                    tripped[name] = {
                        "reason": feed.trip_reason,
                        "timestamp": feed.trip_timestamp,
                        "cooldown_seconds": feed.cooldown_seconds,
                        "age_seconds": feed.age_seconds,
                    }
        return tripped

    def evaluate_all_feeds(self, auto_trip: bool = True, now: Optional[float] = None) -> Dict[str, Any]:
        """Scan all registered feeds for staleness, auto-tripping circuit breakers if enabled."""
        now_ts = now if now is not None else _now_epoch()
        results: Dict[str, Any] = {}
        stale_critical: List[str] = []
        to_trip: List[tuple[str, str, float]] = []

        with self._lock:
            for name, feed in self._feeds.items():
                age = max(0.0, now_ts - feed.last_heartbeat) if feed.last_heartbeat else float("inf")
                market_closed = self._is_expected_market_closure(name, now_ts)
                is_stale = False if market_closed else age > feed.ttl_seconds
                results[name] = {
                    "stale": is_stale,
                    "market_closed": market_closed,
                    "age_seconds": round(age, 2),
                    "ttl_seconds": feed.ttl_seconds,
                    "tripped": feed.tripped,
                }
                if is_stale and feed.is_critical:
                    stale_critical.append(name)
                    if auto_trip and not feed.tripped:
                        to_trip.append(
                            (
                                name,
                                f"Feed stale: age {age:.1f}s exceeds TTL {feed.ttl_seconds:.1f}s",
                                feed.cooldown_seconds,
                            )
                        )

        for name, reason, cooldown in to_trip:
            self.trip(name, reason=reason, cooldown_seconds=cooldown)

        return {
            "all_healthy": len(stale_critical) == 0,
            "stale_critical": stale_critical,
            "feeds": results,
            "circuit_breaker_tripped": self.is_tripped(),
        }

    def get_health_report(self, now: Optional[float] = None) -> Dict[str, Any]:
        """Comprehensive health report for observability dashboard & diagnostics."""
        now_ts = now if now is not None else _now_epoch()
        with self._lock:
            feed_names = list(self._feeds.keys())
            report = {name: self.check_feed(name, now=now_ts) for name in feed_names}
            return {
                "is_tripped": self.is_tripped(),
                "tripped_feeds": self.get_tripped_feeds(),
                "feeds": report,
            }

    def _publish_event(self, component: str, reason: str, is_active: bool, cooldown: int = 0) -> None:
        """Best-effort async event emission to EventBus."""
        try:
            from monika.core.primitives.event_bus import CircuitBreakerEvent, get_event_bus

            bus = get_event_bus()
            event = CircuitBreakerEvent(
                component=component,
                reason=reason,
                is_active=is_active,
                cooldown_seconds=cooldown,
            )
            bus.publish_nowait(event)
        except Exception as e:
            logger.debug(f"[DataFeedCircuitBreaker] EventBus publish non-fatal error: {e}")

    @classmethod
    def get_instance(cls) -> DataFeedCircuitBreaker:
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset_instance(cls) -> None:
        clear_container_singleton(cls._singleton_key)


def get_data_feed_circuit_breaker() -> DataFeedCircuitBreaker:
    """Return the global DataFeedCircuitBreaker singleton."""
    return DataFeedCircuitBreaker.get_instance()


def record_feed_heartbeat(
    feed_name: str, timestamp: Optional[float] = None, metadata: Optional[Dict[str, Any]] = None
) -> None:
    """Convenience helper to record feed arrival."""
    get_data_feed_circuit_breaker().record_feed_heartbeat(feed_name, timestamp, metadata)
