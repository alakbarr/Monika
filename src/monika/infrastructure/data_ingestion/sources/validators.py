"""Backward-compatible re-export facade delegating to `monika.domain.market.feed_validators`."""

from monika.domain.market.feed_validators import (
    logger,
    MAX_OHLCV_STALE_DAYS,
    INTRADAY_CACHE_TTL_SECONDS,
    NoMarketDataError,
    StaleDataError,
    NonMonotonicDataError,
    _parse_timestamp,
    validate_ohlcv_freshness,
    is_intraday_cache_expired,
)

__all__ = [
    "logger",
    "MAX_OHLCV_STALE_DAYS",
    "INTRADAY_CACHE_TTL_SECONDS",
    "NoMarketDataError",
    "StaleDataError",
    "NonMonotonicDataError",
    "_parse_timestamp",
    "validate_ohlcv_freshness",
    "is_intraday_cache_expired",
]
