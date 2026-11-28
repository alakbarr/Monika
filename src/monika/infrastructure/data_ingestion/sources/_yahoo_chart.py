"""Shared Yahoo Finance Chart v8 async and isolated-sync HTTP helpers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
import logging
import math
from typing import Any, Optional
import urllib.parse

from monika.core.serialization import fast_json
from monika.infrastructure.llm.rate_limiting.http_retry import fetch_with_retry
from monika.infrastructure.network.http_client_factory import fetch_public_url_sync

logger = logging.getLogger("TradingAgent.YahooChart")

DEFAULT_YAHOO_CHART_URLS: tuple[str, ...] = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
    "https://query2.finance.yahoo.com/v8/finance/chart/{ticker}",
)
DEFAULT_YAHOO_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}


def _finite_pos_float(val: object) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(str(val))
    except ValueError, TypeError:
        return None
    return f if (math.isfinite(f) and f > 0.0) else None


def extract_yahoo_price_and_prev_close(result_item: dict[str, Any]) -> Optional[tuple[float, float]]:
    """Extract `(current_price, previous_close)` from a Yahoo Finance v8 chart result dict."""
    meta = result_item.get("meta")
    if not isinstance(meta, dict):
        return None
    curr_price = _finite_pos_float(meta.get("regularMarketPrice"))
    if curr_price is None:
        return None
    prev_close = _finite_pos_float(meta.get("previousClose"))
    if prev_close is None:
        indicators = result_item.get("indicators")
        quotes = indicators.get("quote") if isinstance(indicators, dict) else None
        raw_closes = (
            quotes[0].get("close") if (isinstance(quotes, list) and quotes and isinstance(quotes[0], dict)) else None
        )
        if isinstance(raw_closes, list):
            valid_closes = [c for raw in raw_closes if (c := _finite_pos_float(raw)) is not None]
            if len(valid_closes) >= 2:
                prev_close = valid_closes[-2]
    if prev_close is None:
        prev_close = _finite_pos_float(meta.get("chartPreviousClose")) or curr_price
    return curr_price, prev_close


def _extract_first_result(payload: object) -> Optional[dict[str, Any]]:
    if not isinstance(payload, dict):
        return None
    chart = payload.get("chart")
    if not isinstance(chart, dict):
        return None
    results = chart.get("result")
    if isinstance(results, list) and results and isinstance(results[0], dict):
        return results[0]
    return None


async def fetch_yahoo_chart_result(
    ticker: str,
    *,
    range_param: str = "5d",
    interval: str = "1d",
    timeout_seconds: int = 10,
    max_retries: int = 2,
    base_urls: Sequence[str] = DEFAULT_YAHOO_CHART_URLS,
    fetch_fn: Optional[Callable[..., Awaitable[Any]]] = None,
    require_closes: bool = False,
) -> Optional[dict[str, Any]]:
    """Fetch first Yahoo Chart v8 result dict via pooled async `fetch_with_retry`."""
    encoded_ticker = urllib.parse.quote(ticker)
    caller = fetch_fn if fetch_fn is not None else fetch_with_retry
    for base_url in base_urls:
        url = f"{base_url.format(ticker=encoded_ticker)}?interval={interval}&range={range_param}"
        try:
            payload = await caller(
                url,
                headers=dict(DEFAULT_YAHOO_HEADERS),
                timeout=timeout_seconds,
                max_retries=max_retries,
                base_delay=0.5,
                response_type="json",
            )
            first = _extract_first_result(payload)
            if first is not None and (not require_closes or chart_result_to_close_records(first)):
                return first
        except Exception as exc:
            logger.debug(f"Yahoo chart async fetch failed for {ticker} ({url}): {exc}")
    return None


def fetch_yahoo_chart_result_sync(
    ticker: str,
    *,
    range_param: str = "5d",
    interval: str = "1d",
    timeout_seconds: float = 6.0,
) -> Optional[dict[str, Any]]:
    """Fetch first Yahoo Chart v8 result dict synchronously via isolated SSRF-safe pool."""
    encoded_ticker = urllib.parse.quote(ticker)
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded_ticker}?interval={interval}&range={range_param}"
    try:
        status, _, body = fetch_public_url_sync(
            url,
            headers=dict(DEFAULT_YAHOO_HEADERS),
            timeout_seconds=timeout_seconds,
        )
        if status == 200 and body:
            return _extract_first_result(fast_json.loads(body))
    except Exception as exc:
        logger.debug(f"Yahoo chart sync fetch failed for {ticker}: {exc}")
    return None


def chart_result_to_close_records(result_item: dict[str, Any]) -> list[tuple[int, float]]:
    """Extract non-null `(timestamp_sec, close)` tuples from a Yahoo Chart v8 result dict."""
    timestamps = result_item.get("timestamp", [])
    indicators = result_item.get("indicators", {})
    quotes = indicators.get("quote", [{}]) if isinstance(indicators, dict) else [{}]
    quote_obj = quotes[0] if (isinstance(quotes, list) and quotes and isinstance(quotes[0], dict)) else {}
    closes = quote_obj.get("close", [])
    if not isinstance(timestamps, list) or not isinstance(closes, list) or not timestamps or not closes:
        return []
    records: list[tuple[int, float]] = []
    for ts, close_val in zip(timestamps, closes):
        if close_val is not None:
            records.append((int(ts), float(close_val)))
    return records


async def fetch_yahoo_latest_close(
    ticker: str,
    *,
    range_param: str = "5d",
    timeout_seconds: int = 10,
    fetch_fn: Optional[Callable[..., Awaitable[Any]]] = None,
) -> Optional[float]:
    """Return latest positive close price from Yahoo Chart v8 without spawning threads."""
    result_item = await fetch_yahoo_chart_result(
        ticker,
        range_param=range_param,
        interval="1d",
        timeout_seconds=timeout_seconds,
        fetch_fn=fetch_fn,
    )
    if result_item is None:
        return None
    records = chart_result_to_close_records(result_item)
    if records and records[-1][1] > 0.0:
        return records[-1][1]
    parsed = extract_yahoo_price_and_prev_close(result_item)
    return parsed[0] if parsed is not None else None
