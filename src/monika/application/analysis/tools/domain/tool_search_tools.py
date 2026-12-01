# ==============================================================================
# File: analysis/tools/domain/tool_search_tools.py
# ==============================================================================

"""
Progressive Tool Search & Schema Materialization Domain Tools.
Drastically cuts prompt token consumption by keeping secondary tool schemas deferred
until discovered via search or category mount.

Tools registered:
  - tool_search: Semantic/keyword discovery of available tools across all categories.
  - describe_tool: Fetches full parameter schema for a specific tool on demand.
  - load_tool_category: Dynamically activates an entire domain tool pack into context.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.tool_search_engine import ToolSearchEngine
from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.Tools.ToolSearchTools")

# Global singleton ToolSearchEngine instance
_TOOL_SEARCH_ENGINE = ToolSearchEngine()


def get_tool_search_engine() -> ToolSearchEngine:
    """Return the global ToolSearchEngine singleton, synced with unified_tool_registry."""
    _sync_from_registry(_TOOL_SEARCH_ENGINE)
    return _TOOL_SEARCH_ENGINE


def _sync_from_registry(engine: ToolSearchEngine) -> None:
    """Synchronize registered tools from canonical `unified_tool_registry` into the search index."""
    entries = unified_tool_registry.list_tools(only_available=False)
    for entry in entries:
        if entry.name not in engine._tools:
            schema = entry.get_parameters_schema()
            engine.register_tool(
                name=entry.name,
                description=entry.description or f"Tool {entry.name}",
                parameters=schema,
                category=entry.category or "GENERAL",
                is_pinned=entry.category in ("FILESYSTEM", "SYSTEM"),
                tags=list(getattr(entry, "aliases", []) or []),
            )


class ToolSearchInput(BaseModel):
    """Input parameters for searching tools across the registry."""

    query: str = Field(
        ...,
        description="Search query or keywords describing desired capability (e.g. 'volatility', 'file patch', 'terminal', 'yields').",
    )
    category: Optional[str] = Field(
        None, description="Optional category filter (e.g. 'MACRO', 'TECHNICAL', 'FILESYSTEM', 'SYSTEM', 'KNOWLEDGE')."
    )
    limit: int = Field(10, ge=1, le=50, description="Maximum number of search results to return (default 10).")


class DescribeToolInput(BaseModel):
    """Input parameters for retrieving full schema of a specific tool."""

    tool_name: str = Field(
        ..., description="Exact name of the tool to inspect (e.g. 'patch', 'terminal', 'calculate_position_size')."
    )


class LoadToolCategoryInput(BaseModel):
    """Input parameters for mounting an entire category pack."""

    category: str = Field(
        ...,
        description="Category name to mount into active tool context (e.g. 'MACRO', 'TECHNICAL', 'SENTIMENT', 'FILESYSTEM', 'SYSTEM').",
    )


@unified_tool_registry.register(
    name="tool_search",
    category="CORE",
    aliases=["search_tools"],
    input_model=ToolSearchInput,
)
async def handle_tool_search(
    params: ToolSearchInput,
    context: Optional[Any] = None,
) -> str:
    """Search for relevant tools without loading their complete JSON schemas."""
    engine = get_tool_search_engine()
    results = engine.search_tools(
        query=params.query,
        category=params.category,
        limit=params.limit,
    )
    if not results:
        return f"No tools found matching query '{params.query}' in category '{params.category or 'ALL'}'."
    return json.dumps(results, indent=2)


@unified_tool_registry.register(
    name="describe_tool",
    category="CORE",
    aliases=["tool_describe"],
    input_model=DescribeToolInput,
)
async def handle_describe_tool(
    params: DescribeToolInput,
    context: Optional[Any] = None,
) -> str:
    """Retrieve full schema and parameter specification for a tool, activating it in the session."""
    from monika.application.analysis.tools.tool_registry import default_registry
    from monika.core.security.tool_classification import normalize_tool_category

    canonical = unified_tool_registry.resolve_name(params.tool_name)
    entry = unified_tool_registry.get_tool(canonical) or unified_tool_registry.get_tool(params.tool_name)
    if entry is not None:
        schema = entry.get_anthropic_schema()
        canon_cat = normalize_tool_category(entry.category or "GENERAL", tool_name=entry.name)
    else:
        schema = default_registry.describe_tool(canonical) or default_registry.describe_tool(params.tool_name)
        if not schema:
            return json.dumps(
                {
                    "status": "error",
                    "activated": False,
                    "message": f"Tool '{params.tool_name}' not found in registry.",
                }
            )
        canon_cat = normalize_tool_category("GENERAL", tool_name=str(schema.get("name") or canonical))

    engine = get_tool_search_engine()
    resolved_name = str(schema.get("name") or canonical)
    engine.describe_tool(resolved_name)
    return json.dumps(
        {
            "status": "success",
            "name": params.tool_name if params.tool_name in (resolved_name, "patch") else resolved_name,
            "tool_name": resolved_name,
            "description": str(schema.get("description") or ""),
            "parameters": schema.get("input_schema") or schema.get("parameters") or {},
            "tool": schema,
            "schemas": [schema],
            "category": canon_cat,
            "activated": True,
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="load_tool_category",
    category="CORE",
    aliases=["load_category"],
    input_model=LoadToolCategoryInput,
)
async def handle_load_tool_category(
    params: LoadToolCategoryInput,
    context: Optional[Any] = None,
) -> str:
    """Mount all tools in a specific category pack into active session context."""
    engine = get_tool_search_engine()
    cat_upper = params.category.upper()
    loaded = list(engine.load_category(cat_upper))

    schemas = []
    seen_names: set[str] = set()
    try:
        from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry

        for sch in ProgressiveToolRegistry().load_category(cat_upper):
            if isinstance(sch, dict):
                sname = str(sch.get("name", ""))
                if sname and sname not in seen_names:
                    schemas.append(sch)
                    seen_names.add(sname)
                    if sname not in loaded:
                        loaded.append(sname)
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")

    for name in loaded:
        if name not in seen_names:
            entry = unified_tool_registry.get_tool(name)
            if entry is not None:
                schemas.append(entry.get_anthropic_schema())
                seen_names.add(name)

    if not loaded and not schemas:
        return f"No tools found in category '{params.category}'."

    return json.dumps(
        {
            "status": "success",
            "category": cat_upper,
            "loaded_count": len(schemas) or len(loaded),
            "tools": loaded,
            "schemas": schemas,
            "message": f"Successfully loaded {len(loaded)} tools for category '{cat_upper}': {', '.join(loaded)}",
        },
        indent=2,
    )
