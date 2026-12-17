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
from monika.core.security.tool_classification import (
    FILE_WRITE_TOOLS,
    MUTATING_ACTIONS_MAP,
    PROTECTED_FINANCIAL_TOOLS,
    ToolCapability,
    classify_extended_hitl_tool,
    is_autonomous_cron_safe_tool,
    is_broker_write_tool,
    is_mutating_mcp_tool,
)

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
        is_pinned = (not getattr(entry, "defer_loading", False)) and entry.category in ("FILESYSTEM", "SYSTEM")
        schema = entry.get_parameters_schema()
        tags = list(getattr(entry, "aliases", []) or [])
        existing = engine._tools.get(entry.name)
        if existing is None:
            engine.register_tool(
                name=entry.name,
                description=entry.description or f"Tool {entry.name}",
                parameters=schema,
                category=entry.category or "GENERAL",
                is_pinned=is_pinned,
                tags=tags,
            )
        else:
            existing.description = entry.description or existing.description
            existing.parameters = schema
            existing.category = (entry.category or existing.category).upper()
            existing.tags = tags
            existing.is_pinned = is_pinned
            if is_pinned:
                existing.is_active = True
                engine._active_tools.add(entry.name)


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


class InvokeDeferredToolInput(BaseModel):
    """Execute a deferred tool discovered via search_tools/describe_tool without mutating active tool schemas."""

    tool_name: str = Field(..., description="Exact canonical tool name or registered alias.")
    arguments: dict[str, Any] = Field(
        default_factory=dict,
        description="Structured arguments matching the deferred tool input schema.",
    )


def get_non_admin_blocked_tools() -> frozenset[str]:
    """Return the canonical set of admin-only tool names hidden from non-admin users."""
    from monika.application.agent.chat_tool_policy import ChatToolPolicy

    return frozenset(ChatToolPolicy.DANGEROUS_DEV_TOOLS) | frozenset(
        {
            "query_database_sql",
            "read_database_records",
            "inspect_database_schema",
            "backup_database",
            "restart_mt5_service",
            "update_config_parameter",
            "manage_cron",
            "skill_manage",
            "create_skill",
            "bind_skill_to_agents",
            "capture_terminal_screenshot",
        }
    )


def is_tool_blocked_for_non_admin(tool_name: str, blocked: Optional[frozenset[str]] = None) -> bool:
    """Return True if tool requires administrator privileges (dangerous dev/admin or mutating MCP)."""
    clean = str(tool_name or "").strip()
    if not clean:
        return False
    blocked_set = blocked if blocked is not None else get_non_admin_blocked_tools()
    return clean in blocked_set or is_mutating_mcp_tool(clean)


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
    is_non_admin = getattr(context, "is_admin", None) is False
    raw_results = engine.search_tools(
        query=params.query,
        category=params.category,
        limit=max(params.limit * 3, 20) if is_non_admin else params.limit,
    )
    if is_non_admin:
        blocked = get_non_admin_blocked_tools()
        results = [r for r in raw_results if not is_tool_blocked_for_non_admin(str(r.get("name") or ""), blocked)][
            : params.limit
        ]
    else:
        results = raw_results[: params.limit]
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
    if getattr(context, "is_admin", None) is False:
        blocked = get_non_admin_blocked_tools()
        if is_tool_blocked_for_non_admin(canonical, blocked) or is_tool_blocked_for_non_admin(
            params.tool_name, blocked
        ):
            return json.dumps(
                {
                    "status": "error",
                    "activated": False,
                    "blocked_by_rbac": True,
                    "message": f"Access denied: tool '{canonical}' requires administrator privileges.",
                }
            )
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
            "input_examples": list(schema.get("input_examples") or []),
            "defer_loading": bool(schema.get("defer_loading", False)),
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
    except Exception as exc:
        logger.debug("Failed inspecting loaded skill tools: %s", exc)

    for name in loaded:
        if name not in seen_names:
            entry = unified_tool_registry.get_tool(name)
            if entry is not None:
                schemas.append(entry.get_anthropic_schema())
                seen_names.add(name)

    if getattr(context, "is_admin", None) is False:
        blocked = get_non_admin_blocked_tools()
        loaded = [n for n in loaded if not is_tool_blocked_for_non_admin(n, blocked)]
        schemas = [s for s in schemas if not is_tool_blocked_for_non_admin(str(s.get("name") or ""), blocked)]
        if not loaded and not schemas:
            return json.dumps(
                {
                    "status": "error",
                    "category": cat_upper,
                    "blocked_by_rbac": True,
                    "loaded_count": 0,
                    "tools": [],
                    "schemas": [],
                    "message": f"Access denied: category '{cat_upper}' contains admin-only tools.",
                },
                indent=2,
            )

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


async def execute_deferred_tool_call(
    tool_name: str,
    arguments: Optional[dict[str, Any]] = None,
    *,
    executor: Optional[Any] = None,
    context: Optional[Any] = None,
    session: Optional[Any] = None,
) -> dict[str, Any]:
    """Safely dispatch a deferred tool call while preserving KV-cache frozen tool arrays and RBAC/HITL invariants."""
    raw_name = str(tool_name or "").strip()
    if not raw_name:
        return {"status": "error", "error_type": "InvalidDeferredTarget", "message": "Deferred tool_name is required."}

    step1 = (
        executor._normalize_tool_name(raw_name)
        if executor is not None and hasattr(executor, "_normalize_tool_name")
        else raw_name
    )
    canonical = unified_tool_registry.resolve_name(step1 or raw_name) or step1 or raw_name
    if canonical == "invoke_deferred_tool" or raw_name == "invoke_deferred_tool":
        return {
            "status": "error",
            "error_type": "RecursiveDeferredDispatch",
            "message": "invoke_deferred_tool cannot invoke itself.",
        }

    owner = executor if executor is not None else context
    if getattr(owner, "is_admin", None) is False:
        blocked = get_non_admin_blocked_tools()
        if is_tool_blocked_for_non_admin(canonical, blocked) or is_tool_blocked_for_non_admin(raw_name, blocked):
            return {
                "status": "blocked_by_rbac",
                "error": f"Access denied: deferred tool '{canonical}' requires administrator privileges.",
            }

    if bool(getattr(context, "autonomous_cron", False) or getattr(context, "is_cron", False)):
        if not is_autonomous_cron_safe_tool(canonical):
            return {
                "status": "blocked_by_cron_policy",
                "error": f"Deferred tool '{canonical}' is not permitted in autonomous cron sessions.",
            }

    args_dict = dict(arguments) if isinstance(arguments, dict) else {}
    unified_tool_registry._run_security_interceptors(canonical, args_dict)

    if executor is not None and hasattr(executor, "execute"):
        raw_res = await executor.execute(canonical, args_dict)
        return raw_res if isinstance(raw_res, dict) else {"status": "success", "result": raw_res}

    entry = unified_tool_registry.get_tool(canonical) or unified_tool_registry.get_tool(raw_name)
    if entry is None:
        return {
            "status": "error",
            "error_type": "ToolNotFound",
            "message": f"Deferred tool '{raw_name}' is not registered.",
        }

    hitl_kind, hitl_reason = classify_extended_hitl_tool(entry.name, args_dict)
    if (
        hitl_kind
        or entry.name in PROTECTED_FINANCIAL_TOOLS
        or entry.name in FILE_WRITE_TOOLS
        or entry.name in MUTATING_ACTIONS_MAP
        or is_broker_write_tool(entry.name)
        or is_mutating_mcp_tool(entry.name)
    ):
        return {
            "status": "blocked_hitl_required",
            "error": hitl_reason
            or f"Deferred mutating/financial tool '{entry.name}' must run with full HITL/RiskGate executor confirmation.",
        }

    raw_res = await unified_tool_registry.execute_tool(
        entry.name,
        args_dict,
        context=context,
        session=session,
    )
    return raw_res if isinstance(raw_res, dict) else {"status": "success", "result": raw_res}


@unified_tool_registry.register(
    name="invoke_deferred_tool",
    category="CORE",
    capability=ToolCapability.EXTERNAL_NET,
    parallel_safe=False,
    input_model=InvokeDeferredToolInput,
)
async def handle_invoke_deferred_tool(
    params: InvokeDeferredToolInput,
    context: Optional[Any] = None,
    executor: Optional[Any] = None,
    session: Optional[Any] = None,
) -> str:
    """Invoke a deferred tool by name with structured arguments under full RBAC, HITL, and security enforcement."""
    result = await execute_deferred_tool_call(
        params.tool_name,
        params.arguments,
        executor=executor,
        context=context,
        session=session,
    )
    return json.dumps(result, default=str)
