# ==============================================================================
# File: analysis/tools/domain/web_tools.py
# ==============================================================================

"""
Web Research, Universal Search & Content Distillation Tools for Monika.
Enables real-time macroeconomic news discovery, central bank statement fetching,
and institutional research ingestion with automatic token protection and disk spill.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.registry import filter_supported_kwargs
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.application.bootstrap import resolve_port
from monika.core.primitives.content_distiller import ContentDistiller
from monika.domain.ports.tool_runtime_port import ToolRuntimePort

logger = logging.getLogger("TradingAgent.Tools.WebTools")


class _WebSearchProxy:
    async def search(
        self,
        query: str,
        max_results: int = 5,
        *,
        topic: str = "general",
        search_depth: str = "advanced",
        time_range: str = "any",
    ) -> Any:
        port = resolve_port("tool_runtime_port", ToolRuntimePort)
        kwargs = filter_supported_kwargs(
            port.web_search,
            {
                "query": query,
                "max_results": max_results,
                "topic": topic,
                "search_depth": search_depth,
                "time_range": time_range,
            },
        )
        return await port.web_search(**kwargs)


class _WebReaderProxy:
    async def read_url(
        self,
        url: str,
        *,
        page_start: Optional[int] = None,
        page_end: Optional[int] = None,
        max_chars: Optional[int] = None,
    ) -> dict[str, Any]:
        port = resolve_port("tool_runtime_port", ToolRuntimePort)
        extra = {
            k: v
            for k, v in {
                "page_start": page_start,
                "page_end": page_end,
                "max_chars": max_chars,
            }.items()
            if v is not None
        }
        kwargs = filter_supported_kwargs(port.web_read_url, extra)
        return dict(await port.web_read_url(url, **kwargs))


_web_search_service: Any = _WebSearchProxy()
_web_reader: Any = _WebReaderProxy()
_content_distiller = ContentDistiller()


class WebSearchInput(BaseModel):
    """Input parameters for performing a web search."""

    query: str = Field(
        ...,
        description="Search query terms (e.g. 'Federal Reserve interest rate decision March 2026', 'ECB press conference summary').",
    )
    topic: str = Field(
        "general",
        description="Search domain: 'general' (docs/concepts/knowledge), 'finance' (markets), or 'news' (headlines).",
    )
    time_range: str = Field(
        "any",
        description="Recency filter: 'any' (all-time evergreen, default), 'day', 'week', 'month', or 'year'.",
    )
    search_depth: str = Field(
        "advanced",
        description="Search thoroughness: 'basic' or 'advanced'.",
    )
    max_results: Optional[int] = Field(5, description="Maximum number of search results to return (default 5, max 10).")


class WebFetchInput(BaseModel):
    """Input parameters for fetching and extracting clean text from a web URL."""

    url: str = Field(..., description="The HTTP or HTTPS URL to fetch and distill.")
    max_chars: Optional[int] = Field(
        16000,
        description="Character limit for the extracted text (excess will be spilled to disk with a retrieval pointer).",
    )
    page_start: Optional[int] = Field(
        None,
        description="Optional 1-based starting PDF page number for paginated reading.",
    )
    page_end: Optional[int] = Field(
        None,
        description="Optional 1-based inclusive ending PDF page number for paginated reading.",
    )


@unified_tool_registry.register(
    name="web_search",
    category="RESEARCH",
    input_model=WebSearchInput,
    input_examples=[
        {
            "query": "FOMC rate decision dot plot projections",
            "topic": "finance",
            "time_range": "week",
            "search_depth": "advanced",
            "max_results": 5,
        },
        {
            "query": "FastAPI lifespan async test pytest",
            "topic": "general",
            "time_range": "any",
            "search_depth": "basic",
            "max_results": 3,
        },
    ],
)
async def handle_web_search(
    params: WebSearchInput,
    context: Optional[Any] = None,
) -> str:
    """Performs web search across financial and general sources with multi-provider failover."""
    call_kwargs = filter_supported_kwargs(
        _web_search_service.search,
        {
            "query": params.query,
            "max_results": min(params.max_results or 5, 10),
            "topic": params.topic,
            "search_depth": params.search_depth,
            "time_range": params.time_range,
        },
    )
    results = await _web_search_service.search(**call_kwargs)
    return json.dumps(results, indent=2)


@unified_tool_registry.register(
    name="web_fetch",
    category="RESEARCH",
    input_model=WebFetchInput,
)
async def handle_web_fetch(
    params: WebFetchInput,
    context: Optional[Any] = None,
) -> str:
    """Fetches clean text from a web page with SSRF security checks and token distillation."""
    opt_kwargs: dict[str, Any] = {}
    if params.page_start is not None:
        opt_kwargs["page_start"] = params.page_start
    if params.page_end is not None:
        opt_kwargs["page_end"] = params.page_end
    filtered_opts = filter_supported_kwargs(_web_reader.read_url, opt_kwargs)
    page_res = await _web_reader.read_url(params.url, **filtered_opts)
    if not page_res.get("success"):
        if page_res.get("blocked_by_antibot"):
            return f"Failed to fetch '{params.url}' (blocked by anti-bot/paywall): {page_res.get('error', 'Anti-bot protection')}"
        return f"Failed to fetch '{params.url}': {page_res.get('error', 'Unknown error')}"

    raw_content = page_res.get("content", "")
    title = page_res.get("title", "")

    # Distill content and defuse binaries
    distilled = _content_distiller.distill(
        raw_text=raw_content,
        title=title,
        url=params.url,
        budget=params.max_chars,
    )

    return f"# {title or params.url}\n\n{distilled['distilled_text']}"
