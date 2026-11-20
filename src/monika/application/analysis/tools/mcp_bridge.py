"""
Application-layer MCP Bridge Handler.
Bridges external MCP server tools into Monika's application tool registries.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import default_tool_registry
from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.MCP.Bridge")


class McpBridgeHandler(ToolHandler):
    """Dynamic ToolHandler that routes execution to an active MCP server."""

    def __init__(self, server: Any, remote_tool_name: str, local_tool_name: str):
        self.server = server
        self.remote_tool_name = remote_tool_name
        self.name = local_tool_name
        self.category = "MCP"
        self.parallel_safe = False

    async def execute(
        self,
        args: Dict[str, Any],
        session: Optional[AsyncSession] = None,
        executor: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        if not self.server.is_running:
            started = await self.server.ensure_started()
            if not started:
                return {"error": f"Failed to start MCP server '{self.server.name}' on demand"}
        return await self.server.call_tool(self.remote_tool_name, args)


def register_bridged_mcp_tools(
    server_name: str,
    proc: Any,
    sanitized_tools: List[Dict[str, Any]],
) -> None:
    """Register validated external MCP tool schemas into application tool registries."""
    for clean_t in sanitized_tools:
        t_name = str(clean_t.get("name") or "").strip()
        if not t_name:
            continue
        local_name = f"mcp_{server_name}_{t_name}"
        handler = McpBridgeHandler(proc, t_name, local_name)
        default_tool_registry.register(
            handler,
            name=local_name,
            aliases=[f"{server_name}_{t_name}"],
            category="MCP",
        )
        try:
            from monika.core.security.tool_classification import ToolCapability

            unified_tool_registry.register_tool(
                name=local_name,
                category="MCP",
                handler=handler.execute,
                parameters_schema=clean_t.get("inputSchema") or clean_t.get("parameters"),
                is_async=True,
                description=clean_t.get("description", ""),
                aliases=[f"{server_name}_{t_name}"],
                capability=ToolCapability.EXTERNAL_NET,
                parallel_safe=False,
            )
        except Exception as reg_err:
            logger.debug(f"Could not register '{local_name}' to unified_tool_registry: {reg_err}")


__all__ = ["McpBridgeHandler", "register_bridged_mcp_tools"]
