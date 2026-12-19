"""Sentiment domain tool handlers (News, Fear/Greed, Retail Sentiment, Funding Rates)."""

import asyncio
import logging
from typing import Any, Dict, Optional

from monika.core.primitives.retry import retryable
from monika.domain.ports.tool_market_runtime_port import ToolMarketRuntimePort
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

logger = logging.getLogger("TradingAgent.SentimentHandlers")


def _market_store() -> ToolMarketStorePort:
    from monika.core.container import resolve_port

    return resolve_port("tool_market_store", ToolMarketStorePort)


def _runtime_port() -> ToolMarketRuntimePort:
    from monika.core.container import resolve_port

    return resolve_port("tool_market_runtime_port", ToolMarketRuntimePort)


@retryable(max_retries=2, base_delay=0.5)
async def _fetch_with_retry(fetcher: Any) -> Any:
    timeout_sec = 15.0 if hasattr(fetcher, "headless") else 6.0
    async with asyncio.timeout(timeout_sec):
        return await fetcher.fetch()


from monika.core.primitives.async_locks import LoopBoundAsyncLock

_MYFXBOOK_LOCK = LoopBoundAsyncLock()
_FXSSI_LOCK = LoopBoundAsyncLock()


def _extract_sentiment_from_cached_json(
    cached_data: dict[str, Any], target_symbol: str, default_source: str = "retail_sentiment"
) -> Optional[dict[str, Any]]:
    ts_str = cached_data.get("timestamp") or cached_data.get("updated_at") or cached_data.get("fetched_at")
    if not ts_str:
        return None
    age_seconds = 0.0
    is_stale = False
    try:
        from datetime import datetime, timezone

        import monika.core.primitives.clock as clock

        dt = datetime.fromisoformat(str(ts_str))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_seconds = (clock.now() - dt).total_seconds()
        if age_seconds < 0:
            return None
        if age_seconds >= 14400:  # > 4h
            is_stale = True
        if age_seconds >= 86400 * 7:  # > 7 days dead
            return None
    except Exception:
        return None

    ratios_map = cached_data.get("ratios") if isinstance(cached_data.get("ratios"), dict) else cached_data
    if target_symbol:
        if isinstance(ratios_map, dict) and target_symbol in ratios_map:
            entry = ratios_map[target_symbol]
            if isinstance(entry, dict):
                res = dict(entry)
                res["cached"] = True
                if is_stale:
                    res["stale"] = True
                    res["stale_hours"] = round(age_seconds / 3600, 1)
                return res
        elif cached_data.get("symbol") == target_symbol:
            res = dict(cached_data)
            res["cached"] = True
            if is_stale:
                res["stale"] = True
                res["stale_hours"] = round(age_seconds / 3600, 1)
            return res
    else:
        if isinstance(ratios_map, dict) and ratios_map:
            res = {
                "status": "success",
                "source": cached_data.get("source", default_source),
                "ratios": ratios_map,
                "fetched_at": ts_str,
                "cached": True,
            }
            if is_stale:
                res["stale"] = True
                res["stale_hours"] = round(age_seconds / 3600, 1)
            return res
    return None


async def _read_sentiment_cache(
    session: Any, cache_keys: list[str], target_symbol: str, default_source: str
) -> Optional[dict[str, Any]]:
    import json

    store = _market_store()
    for ck in cache_keys:
        try:
            cfg_val = await store.get_system_config_value(key=ck, tx=session)
            if cfg_val:
                cached_data = json.loads(cfg_val)
                res = _extract_sentiment_from_cached_json(cached_data, target_symbol, default_source=default_source)
                if res is not None:
                    return res
        except Exception as exc:
            logger.debug("Cached sentiment lookup skipped for %s: %s", target_symbol, exc)
    return None


class SentimentToolHandlers:
    """Handlers for sentiment and positioning queries."""

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}

    async def get_news_items(
        self, symbol: Optional[str] = None, limit: int = 10, session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        if session:
            try:
                from datetime import timedelta

                import monika.core.primitives.clock as clock

                query_str = (kwargs.get("query") or kwargs.get("keyword") or kwargs.get("search") or "").strip()
                currency = kwargs.get("currency") or kwargs.get("currency_filter") or None
                min_impact = kwargs.get("min_impact")
                source_filter = (kwargs.get("source_filter") or "").strip() or None
                raw_hours_back = kwargs.get("hours_back")
                hours_back = int(raw_hours_back) if raw_hours_back is not None else (168 if query_str else 24)

                if query_str or currency or min_impact or source_filter or symbol is None:
                    now = clock.now()
                    cutoff = now - timedelta(hours=hours_back)
                    allowed_impacts = None
                    if min_impact:
                        impact_ranks = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "BREAKING": 4}
                        min_rank = impact_ranks.get(str(min_impact).upper(), 0)
                        allowed_impacts = [k for k, v in impact_ranks.items() if v >= min_rank]
                    rows: Any = await _market_store().list_news_items(
                        cutoff=cutoff,
                        until=now,
                        query_text=query_str or None,
                        currency=str(currency).strip() if currency else None,
                        allowed_impacts=allowed_impacts,
                        source_filter=source_filter,
                        limit=limit,
                        tx=session,
                    )
                    items = [
                        {
                            "id": getattr(r, "id", None),
                            "title": r.title,
                            "summary": getattr(r, "summary", None),
                            "source": r.source,
                            "url": getattr(r, "url", None),
                            "published_at": r.published_at.isoformat() if r.published_at else None,
                            "sentiment_score": getattr(r, "sentiment_score", None),
                            "impact": getattr(r, "impact", None),
                        }
                        for r in rows
                    ]
                    return {
                        "news_items": items,
                        "items": items,
                        "count": len(items),
                        "hours_back": hours_back,
                    }

                since = clock.now() - timedelta(hours=hours_back)
                rows = await _market_store().list_recent_news_items_for_symbol(
                    since=since,
                    symbol=symbol,
                    limit=limit,
                    tx=session,
                )
                items = [
                    {
                        "title": r.title,
                        "source": r.source,
                        "url": r.url,
                        "published_at": r.published_at.isoformat() if r.published_at else None,
                    }
                    for r in rows
                ]
                return {"news_items": items, "count": len(items)}
            except Exception as e:
                logger.warning(f"Failed to fetch news items from DB: {e}")
        return {"news_items": [], "status": "unavailable"}

    async def get_fear_greed(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        if session:
            try:
                fetcher: Any = _runtime_port().create_data_fetcher("fear_greed", tx=session)
                return await _fetch_with_retry(fetcher)
            except Exception as e:
                logger.warning(f"Fear & Greed fetch failed: {e}")
        return {"status": "unavailable"}

    # Canonical alias for tool definition get_fear_greed_index
    get_fear_greed_index = get_fear_greed

    async def get_retail_sentiment(
        self, symbol: Optional[str] = None, session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        target_symbol = ""
        raw_sym = symbol if symbol is not None else kwargs.get("symbol", kwargs.get("asset"))
        if raw_sym and isinstance(raw_sym, str):
            target_symbol = raw_sym.strip().upper().replace("/", "")

        if session:
            crypto_prefixes = ("BTC", "ETH", "SOL", "XRP", "BNB")
            is_crypto_sym = target_symbol.startswith(crypto_prefixes)
            cache_keys = [f"sentiment_{target_symbol}"] if target_symbol else []
            if is_crypto_sym or not target_symbol:
                cache_keys.append("binance_sentiment_latest")
            cache_keys.extend(["myfxbook_sentiment_latest", "fxssi_sentiment_latest"])

            # 1. Try fast cache read from SystemConfig (< 4 hours)
            try:
                cached_res = await _read_sentiment_cache(session, cache_keys, target_symbol, default_source="myfxbook")
                if cached_res is not None:
                    return cached_res
            except Exception as cache_err:
                logger.debug(f"Sentiment cache check notice: {cache_err}")

            # 2. Live fetch fallback if cache missing/stale
            runtime = _runtime_port()
            try:
                if is_crypto_sym:
                    fetcher: Any = runtime.create_data_fetcher("binance_sentiment", tx=session)
                    return await _fetch_with_retry(fetcher)
                else:
                    async with _MYFXBOOK_LOCK:
                        # Re-check cache before launching browser
                        cached_res = await _read_sentiment_cache(
                            session, cache_keys, target_symbol, default_source="myfxbook"
                        )
                        if cached_res is not None:
                            return cached_res

                        fetcher = runtime.create_data_fetcher("myfxbook_sentiment", tx=session)
                        res = await _fetch_with_retry(fetcher)
                        if isinstance(res, dict) and "error" not in res and bool(res):
                            if target_symbol and isinstance(res.get("ratios"), dict) and target_symbol in res["ratios"]:
                                return dict(res["ratios"][target_symbol])
                            return res

                    # Graceful fallback to FXSSI if MyFxBook is blocked or unavailable
                    async with _FXSSI_LOCK:
                        # Re-check cache before launching browser
                        cached_res = await _read_sentiment_cache(
                            session, ["fxssi_sentiment_latest"], target_symbol, default_source="fxssi"
                        )
                        if cached_res is not None:
                            return cached_res

                        fxssi_fetcher: Any = runtime.create_data_fetcher("fxssi_sentiment", tx=session)
                        res = await _fetch_with_retry(fxssi_fetcher)
                        if isinstance(res, dict) and "error" not in res and bool(res):
                            if target_symbol and isinstance(res.get("ratios"), dict) and target_symbol in res["ratios"]:
                                return dict(res["ratios"][target_symbol])
                            return res
            except Exception as e:
                logger.warning(f"Retail sentiment fetch failed: {e}")
        return {"symbol": target_symbol, "status": "unavailable"} if target_symbol else {"status": "unavailable"}

    async def get_fxssi_sentiment(
        self, symbol: Optional[str] = None, session: Optional[Any] = None, **kwargs
    ) -> Dict[str, Any]:
        target_symbol = ""
        raw_sym = symbol if symbol is not None else kwargs.get("symbol", kwargs.get("asset"))
        if raw_sym and isinstance(raw_sym, str):
            target_symbol = raw_sym.strip().upper().replace("/", "")

        if session:
            cache_keys = [f"fxssi_{target_symbol}"] if target_symbol else []
            cache_keys.append("fxssi_sentiment_latest")

            # 1. Try fast cache read from SystemConfig (< 4 hours)
            try:
                cached_res = await _read_sentiment_cache(session, cache_keys, target_symbol, default_source="fxssi")
                if cached_res is not None:
                    return cached_res
            except Exception as cache_err:
                logger.debug(f"FXSSI sentiment cache check notice: {cache_err}")

            # 2. Live fetch fallback if cache missing/stale
            try:
                async with _FXSSI_LOCK:
                    # Re-check cache before launching browser
                    cached_res = await _read_sentiment_cache(session, cache_keys, target_symbol, default_source="fxssi")
                    if cached_res is not None:
                        return cached_res

                    fxssi_fetcher: Any = _runtime_port().create_data_fetcher("fxssi_sentiment", tx=session)
                    res = await _fetch_with_retry(fxssi_fetcher)
                    if isinstance(res, dict) and "error" not in res and bool(res):
                        if target_symbol and isinstance(res.get("ratios"), dict) and target_symbol in res["ratios"]:
                            return dict(res["ratios"][target_symbol])
                        return res
            except Exception as e:
                logger.warning(f"FXSSI sentiment fetch failed: {e}")
        return {"symbol": target_symbol, "status": "unavailable"} if target_symbol else {"status": "unavailable"}

    async def get_funding_rate(self, symbol: str = "BTCUSD", session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_funding_rate

        res = await handle_get_funding_rate({"symbol": symbol, **kwargs}, session=session, settings=self.settings)
        if isinstance(res, dict) and "average_funding_rate" in res and "funding_rate" not in res:
            res["funding_rate"] = res["average_funding_rate"]
        return res

    async def get_news_digest(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.news_tools import handle_get_news_digest

        return await handle_get_news_digest(kwargs, session=session, settings=self.settings)
