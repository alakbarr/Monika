"""
News tool handlers and self-registration.
Handles raw news items, pre-computed news digests, categorized news slices, web search, URL reading, and academic search.
Direct execution without circular trampolines.
"""

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.registry import ToolDefinition, ToolRegistry, filter_supported_kwargs
from monika.core.primitives.retry import retryable
from monika.domain.ports.tool_market_runtime_port import ToolMarketRuntimePort
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

logger = logging.getLogger("TradingAgent.Tools.News")


def _market_store() -> ToolMarketStorePort:
    from monika.core.container import resolve_port

    return resolve_port("tool_market_store", ToolMarketStorePort)


def _runtime_port() -> ToolMarketRuntimePort:
    from monika.core.container import resolve_port

    return resolve_port("tool_market_runtime_port", ToolMarketRuntimePort)


def _get_session(args: dict, ctx: dict) -> tuple[Optional[Any], dict]:
    executor = ctx.get("executor")
    session = ctx.get("session") or getattr(executor, "session", None)
    settings = ctx.get("settings") or getattr(executor, "settings", {}) or {}
    return session, settings


async def handle_get_news_items(args: dict, **ctx) -> dict:
    session, _ = _get_session(args, ctx)
    query_str = (args.get("query") or args.get("keyword") or args.get("search") or "").strip()
    custom_hours = args.get("hours_back")
    if custom_hours is not None:
        hours_back = int(custom_hours)
    else:
        hours_back = 168 if query_str else 24
    limit = int(args.get("limit", 20))
    currency = args.get("currency") or args.get("currency_filter")
    min_impact = args.get("min_impact")
    source_filter = (args.get("source_filter") or "").strip() or None

    if not session:
        return {"items": [], "status": "no_session"}

    now = clock.now()
    cutoff = now - timedelta(hours=hours_back)
    allowed_impacts = None
    if min_impact:
        _impact_ranks = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "BREAKING": 4}
        min_rank = _impact_ranks.get(str(min_impact).upper(), 0)
        allowed_impacts = [k for k, v in _impact_ranks.items() if v >= min_rank]

    rows: Any = await _market_store().list_news_items(
        cutoff=cutoff,
        until=now,
        query_text=query_str or None,
        currency=currency or None,
        allowed_impacts=allowed_impacts,
        source_filter=source_filter,
        limit=limit,
        tx=session,
    )
    return {
        "count": len(rows),
        "hours_back": hours_back,
        "items": [
            {
                "id": r.id,
                "headline": r.title,
                "title": r.title,
                "summary": r.summary,
                "source": r.source,
                "published_at": r.published_at.isoformat() if r.published_at is not None else None,
                "sentiment_score": getattr(r, "sentiment_score", None),
                "impact": getattr(r, "impact", None),
            }
            for r in rows
        ],
    }


def _wrap_untrusted_digest(text: str) -> str:
    if not text:
        return ""
    cleaned = str(text).replace("</untrusted_external_content>", "").replace("<untrusted_external_content>", "")
    return f"<untrusted_external_content>{cleaned}</untrusted_external_content>"


async def handle_get_news_digest(args: dict, **ctx) -> dict:
    session, settings = _get_session(args, ctx)
    if not session:
        return {"status": "no_session", "digest": None, "error": "Database session unavailable"}

    now = clock.now()
    hours_back = int(args.get("hours_back", 12))
    cutoff = now - timedelta(hours=hours_back)
    assembled_digest = None

    store = _market_store()

    # 1. Priority 1: Check for existing verified NewsDigest table row within cutoff (Fix 5.3)
    digest_row: Any = await store.get_latest_news_digest(until=now, since=cutoff, tx=session)

    # 2. Priority 2: Modern rolling slices via DigestSliceGenerator if no recent verified digest
    if not digest_row or not getattr(digest_row, "digest_text", None):
        try:
            from monika.application.analysis.prefetch.digest_slice_generator import DigestSliceGenerator

            generator = DigestSliceGenerator(settings)
            assembled_digest = await generator.assemble_12h_digest(session, hours_back=hours_back)
        except Exception as e:
            logger.debug(f"[NewsTools] Slice assembly failed (falling back to legacy digest): {e}")

    # 3. Priority 3: Fall back to latest available NewsDigest regardless of age (up to now)
    if not assembled_digest and not digest_row:
        digest_row = await store.get_latest_news_digest(until=now, tx=session)

    if not assembled_digest and not digest_row:
        return {
            "status": "empty",
            "error": "No news digest available. Use get_news_items() instead.",
            "message": "No news digest available",
            "digest": None,
            "digest_text": "",
            "generated_at": None,
            "age_hours": None,
            "macro_narrative": "",
            "currency_impacts": {},
            "key_themes": [],
            "overall_sentiment": "neutral",
        }

    # Calculate age safely
    now = clock.now()
    gen_at = getattr(digest_row, "generated_at", None) if digest_row else now
    if isinstance(gen_at, datetime):
        if gen_at.tzinfo is None and now.tzinfo is not None:
            gen_at = gen_at.replace(tzinfo=timezone.utc)
        elif gen_at.tzinfo is not None and now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        age_hours = (now - gen_at).total_seconds() / 3600
    else:
        age_hours = 0.0

    staleness_warning = ""
    if age_hours > 6:
        staleness_warning = (
            f"\n\n[PERINGATAN] STALE DIGEST WARNING: This digest is {age_hours:.1f}h old. "
            f"Significant market events may have occurred since generation. "
            f"MANDATORY: Call get_news_items(hours_back=3) to check for recent developments "
            f"before finalizing currency biases."
        )
    elif age_hours > 3:
        staleness_warning = (
            f"\n\n[INFO] Digest is {age_hours:.1f}h old. "
            f"Consider supplementing with get_news_items for very recent news."
        )

    raw_text = str(assembled_digest or (getattr(digest_row, "digest_text", "") or ""))
    wrapped_digest = _wrap_untrusted_digest(raw_text)
    gen_at_str = gen_at.isoformat() if isinstance(gen_at, datetime) else str(gen_at or "")

    # Extract currency impacts and macro narrative from latest NewsDigestSlice or metadata
    currency_impacts: Dict[str, Any] = {}
    macro_narrative = ""
    key_themes = []
    overall_sentiment = "neutral"
    max_slice_age_hours = float(args.get("max_slice_age_hours", 2.0))
    slice_freshness_hours: Optional[float] = None
    is_fresh_slice = False
    slice_id: Optional[Any] = None

    try:
        slice_row: Any = await store.get_latest_news_digest_slice(tx=session)
        if slice_row:
            slice_id = getattr(slice_row, "id", None)
            slice_ts = getattr(slice_row, "generated_at", None) or getattr(slice_row, "created_at", None)
            if isinstance(slice_ts, datetime):
                ts_utc = (
                    slice_ts.replace(tzinfo=timezone.utc)
                    if slice_ts.tzinfo is None
                    else slice_ts.astimezone(timezone.utc)
                )
                now_utc = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
                slice_freshness_hours = round(max(0.0, (now_utc - ts_utc).total_seconds() / 3600.0), 2)
                is_fresh_slice = slice_freshness_hours <= max_slice_age_hours
            if slice_row.currency_sections:
                try:
                    currency_impacts = json.loads(slice_row.currency_sections)
                except Exception as exc:
                    logger.debug("News currency_sections JSON parse skipped: %s", exc)
            if slice_row.metadata_json:
                try:
                    meta = json.loads(slice_row.metadata_json)
                    key_themes = meta.get("dominant_themes", [])
                    if not key_themes and "theme_counts" in meta:
                        key_themes = list(meta.get("theme_counts", {}).keys())
                except Exception as exc:
                    logger.debug("News slice metadata JSON parse skipped: %s", exc)
    except Exception as e:
        logger.debug(f"[NewsTools] Failed extracting slice metadata: {e}")

    # Fallback to extracting from metadata block if present in raw_text
    if not key_themes and "```digest_metadata" in raw_text:
        try:
            start = raw_text.index("```digest_metadata") + len("```digest_metadata")
            end = raw_text.index("```", start)
            meta_block = json.loads(raw_text[start:end].strip())
            key_themes = meta_block.get("market_snapshot", {}).get("dominant_themes", [])
        except Exception as exc:
            logger.debug("News raw_text metadata fence parse skipped: %s", exc)

    if not macro_narrative and raw_text:
        macro_narrative = raw_text[:500].strip()

    return {
        "status": "success",
        "digest_id": getattr(digest_row, "id", None),
        "generated_at": gen_at_str,
        "created_at": gen_at_str,  # Backward compatibility alias
        "age_hours": round(age_hours, 1) if isinstance(age_hours, (int, float)) else 0.0,
        "staleness_warning": staleness_warning,
        "period_hours": hours_back if assembled_digest else getattr(digest_row, "period_hours", hours_back),
        "items_processed": getattr(digest_row, "items_processed", None),
        "digest_source": "rolling_slices" if assembled_digest else "legacy_digest",
        "digest": wrapped_digest + staleness_warning,
        "digest_text": wrapped_digest,
        "overall_sentiment": overall_sentiment,
        "macro_narrative": macro_narrative,
        "key_themes": key_themes,
        "currency_impacts": currency_impacts,
        "slice_id": slice_id,
        "slice_freshness_hours": slice_freshness_hours,
        "is_fresh_slice": is_fresh_slice,
    }


async def handle_get_digest_slices(args: dict, **ctx) -> dict:
    digest_res = await handle_get_news_digest(args, **ctx)
    slice_name = args.get("slice_name", "").upper()
    if digest_res.get("status") != "success":
        return digest_res

    currency_impacts = digest_res.get("currency_impacts", {})
    if slice_name and slice_name in currency_impacts:
        return {
            "status": "success",
            "slice_name": slice_name,
            "data": currency_impacts[slice_name],
            "macro_narrative": digest_res.get("macro_narrative", ""),
            "generated_at": digest_res.get("generated_at"),
            "staleness_warning": digest_res.get("staleness_warning", ""),
        }

    # If specific currency requested but not in impacts dict, search in narrative
    if slice_name and slice_name != "ALL":
        digest_text = digest_res.get("digest_text", "")
        if slice_name in digest_text:
            return {
                "status": "success",
                "slice_name": slice_name,
                "data": {"found_in_narrative": True, "excerpt": digest_text[:1000]},
                "macro_narrative": digest_res.get("macro_narrative", ""),
            }

    return {
        "status": "success",
        "slice_name": slice_name or "ALL",
        "data": currency_impacts,
        "macro_narrative": digest_res.get("macro_narrative", ""),
        "generated_at": digest_res.get("generated_at"),
    }


@retryable(max_retries=2, base_delay=0.5)
async def _execute_web_search(search_service: Any, **kwargs) -> dict:
    return await search_service.search(**kwargs)


@retryable(max_retries=2, base_delay=0.5)
async def _execute_read_url(
    reader: Any,
    url: str,
    *,
    page_start: Optional[int] = None,
    page_end: Optional[int] = None,
) -> dict:
    extra: Dict[str, Any] = {}
    if page_start is not None:
        extra["page_start"] = page_start
    if page_end is not None:
        extra["page_end"] = page_end
    kwargs = filter_supported_kwargs(reader.read_url, extra)
    return await reader.read_url(url, **kwargs)


@retryable(max_retries=2, base_delay=0.5)
async def _execute_search_academic(
    client: Any,
    query: str,
    max_results: int,
    *,
    sources: Optional[list[str]] = None,
    categories: Optional[list[str]] = None,
) -> dict:
    extra: Dict[str, Any] = {}
    if sources:
        extra["sources"] = sources
    if categories:
        extra["categories"] = categories
    kwargs = filter_supported_kwargs(client.search_papers, extra)
    return await client.search_papers(query=query, max_results=max_results, **kwargs)


async def handle_web_search(args: dict, **ctx) -> dict:
    _, settings = _get_session(args, ctx)
    query = str(args.get("query", "")).strip()
    if not query:
        return {"error": "Missing required parameter 'query' for web_search"}

    topic = str(args.get("topic", "general")).strip().lower() or "general"
    search_depth = str(args.get("search_depth", "advanced")).strip().lower() or "advanced"
    time_range = str(args.get("time_range", "any")).strip().lower() or "any"
    try:
        max_results = int(args.get("max_results", 5))
    except ValueError, TypeError:
        max_results = 5

    try:
        search_service: Any = _runtime_port().get_web_search_service(settings)
        result = await _execute_web_search(
            search_service,
            query=query,
            topic=topic,
            search_depth=search_depth,
            time_range=time_range,
            max_results=max_results,
        )
        if result and "status" not in result:
            result["status"] = "success"
        return result
    except Exception as e:
        logger.debug(f"Web search error: {e}")
        return {"status": "error", "query": query, "error": str(e)}


def _parse_optional_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except ValueError, TypeError:
        return None


def _parse_str_list(val: Any) -> Optional[list[str]]:
    if not val:
        return None
    if isinstance(val, str):
        items = [part.strip() for part in val.split(",") if part.strip()]
        return items or None
    if isinstance(val, (list, tuple)):
        items = [str(part).strip() for part in val if str(part).strip()]
        return items or None
    return None


async def handle_read_url(args: dict, **ctx) -> dict:
    url = str(args.get("url", "")).strip()
    if not url:
        return {"error": "Missing required parameter 'url' for read_url"}

    try:
        max_chars = int(args.get("max_chars", 12000))
    except ValueError, TypeError:
        max_chars = 12000
    page_start = _parse_optional_int(args.get("page_start"))
    page_end = _parse_optional_int(args.get("page_end"))

    try:
        reader: Any = _runtime_port().create_web_reader(max_chars=max_chars)
        result = await _execute_read_url(reader, url, page_start=page_start, page_end=page_end)
        return result
    except Exception as e:
        logger.debug(f"Read URL error: {e}")
        return {"success": False, "url": url, "error": str(e)}


async def handle_search_academic(args: dict, **ctx) -> dict:
    query = str(args.get("query", "")).strip()
    if not query:
        return {"error": "Missing required parameter 'query' for search_academic"}

    try:
        max_results = int(args.get("max_results", 5))
    except ValueError, TypeError:
        max_results = 5
    sources = _parse_str_list(args.get("sources"))
    categories = _parse_str_list(args.get("categories"))

    try:
        client: Any = _runtime_port().create_academic_search_client()
        result = await _execute_search_academic(
            client,
            query,
            max_results,
            sources=sources,
            categories=categories,
        )
        return result
    except Exception as e:
        logger.debug(f"Search academic error: {e}")
        return {"success": False, "query": query, "papers": [], "error": str(e)}


async def handle_search_social_sentiment(args: dict, **ctx) -> dict:
    """Search recent persisted Twitter/X social sentiment items, with web search fallback."""
    session, _ = _get_session(args, ctx)
    query = str(args.get("query") or args.get("symbol") or "XAUUSD").strip()
    try:
        hours_back = int(args.get("hours_back", 24))
    except ValueError, TypeError:
        hours_back = 24

    try:
        runtime = _runtime_port()
    except Exception as err:
        return {"query": query, "error": str(err), "status": "error"}

    try:
        matching = await runtime.list_recent_twitter_news(
            query=query,
            hours_back=hours_back,
            limit=10,
            tx=session,
        )
        if matching:
            return {"query": query, "source": "twitter", "items": list(matching[:10]), "status": "success"}
    except Exception as e:
        logger.debug(f"Persisted Twitter news query failed for {query}: {e}")

    try:
        searcher: Any = runtime.create_web_search_client()
        async with asyncio.timeout(5.0):
            results = await searcher.search(f"{query} sentiment twitter reddit tradingview", max_results=5)
        return {
            "query": query,
            "source": "web_search_fallback",
            "items": results,
            "status": "fallback_success",
            "message": "No recent persisted Twitter sentiment matched; retrieved latest web social sentiment via web search.",
        }
    except Exception as err:
        return {"query": query, "error": str(err), "status": "error"}


def register_news_tools():
    registry = ToolRegistry.get_instance()
    tools = [
        ToolDefinition(
            name="get_news_items",
            description="Fetch recent filtered financial news items.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "currency": {"type": "string"},
                    "limit": {"type": "integer"},
                    "hours_back": {"type": "integer"},
                    "min_impact": {"type": "string"},
                },
            },
            handler=handle_get_news_items,
            toolset="news",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_news_digest",
            description="Fetch the latest pre-computed LLM news digest.",
            parameters={"type": "object", "properties": {}},
            handler=handle_get_news_digest,
            toolset="news",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_digest_slices",
            description="Fetch specific asset or macro slice from latest news digest.",
            parameters={"type": "object", "properties": {"slice_name": {"type": "string"}}},
            handler=handle_get_digest_slices,
            toolset="news",
            requires_db=True,
        ),
        ToolDefinition(
            name="web_search",
            description="Perform evergreen or recency-filtered web search across general, finance, and news sources.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "topic": {"type": "string"},
                    "time_range": {"type": "string"},
                    "search_depth": {"type": "string"},
                    "max_results": {"type": "integer"},
                },
            },
            handler=handle_web_search,
            toolset="news",
            requires_db=False,
        ),
        ToolDefinition(
            name="read_url",
            description="Read full clean text content from a web URL or paginated PDF (up to 15 MB).",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "max_chars": {"type": "integer"},
                    "page_start": {"type": "integer"},
                    "page_end": {"type": "integer"},
                },
            },
            handler=handle_read_url,
            toolset="news",
            requires_db=False,
        ),
        ToolDefinition(
            name="search_academic",
            description="Search quantitative trading and macro research papers concurrently across arXiv, OpenAlex, and Semantic Scholar.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer"},
                    "sources": {"type": "array", "items": {"type": "string"}},
                    "categories": {"type": "array", "items": {"type": "string"}},
                },
            },
            handler=handle_search_academic,
            toolset="news",
            requires_db=False,
        ),
        ToolDefinition(
            name="search_social_sentiment",
            description="Search for live social sentiment on Twitter/X or financial forums for a symbol, with fallback.",
            parameters={"type": "object", "properties": {"query": {"type": "string"}}},
            handler=handle_search_social_sentiment,
            toolset="news",
            requires_db=False,
        ),
    ]
    for t in tools:
        registry.register(t)


register_news_tools()
