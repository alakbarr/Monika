# ==============================================================================
# File: infrastructure/mcp/dispatcher.py
# Description: Unified Model Context Protocol (MCP) Server Dispatcher for Monika
# Exposes allowlisted read/pure-compute trading & analytics tools via JSON-RPC 2.0.
# ==============================================================================

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from monika.application.analysis.tools.tool_guardrails import ToolGuardrailController
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.security.tool_classification import is_external_mcp_safe
from monika.infrastructure.mcp.protocol import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    make_error_response,
    make_result_response,
    run_stdio_jsonrpc,
)
from monika.infrastructure.mcp.server import MonikaMcpServer

logger = logging.getLogger("TradingAgent.MCP.Dispatcher")


class MonikaMcpDispatcher:
    """Unified fail-closed MCP Server Dispatcher enforcing capability allowlisting."""

    def __init__(self, settings: Optional[Dict[str, Any]] = None, name: str = "monika-agent", version: str = "1.1.0"):
        self.settings = settings or {}
        self.name = name
        self.version = version
        self._quant_server = MonikaMcpServer(settings=self.settings)
        self._guardrails = ToolGuardrailController(settings=self.settings)
        self._allow_developer_tools = bool(
            (self.settings.get("mcp", {}) if isinstance(self.settings, dict) else {}).get(
                "allow_developer_tools", False
            )
        )

    def _is_quant_tool_exposed(self, q_tool: Dict[str, Any]) -> bool:
        name = str(q_tool.get("name") or "")
        return is_external_mcp_safe(
            name,
            category="CORE",
            allow_developer_tools=self._allow_developer_tools,
        )

    def _is_tool_exposed(self, tool_def: Any) -> bool:
        name = str(getattr(tool_def, "name", "") or "")
        category = str(getattr(tool_def, "category", "") or "")
        capability = getattr(tool_def, "capability", None)
        return is_external_mcp_safe(
            name,
            category=category,
            explicit=capability,
            allow_developer_tools=self._allow_developer_tools,
        )

    def get_tool_list(self) -> List[Dict[str, Any]]:
        """Combine allowlisted quant tool definitions and allowlisted UnifiedToolRegistry tools."""
        combined_tools: Dict[str, Dict[str, Any]] = {}

        for q_tool in self._quant_server.get_tool_definitions():
            if self._is_quant_tool_exposed(q_tool):
                combined_tools[q_tool["name"]] = q_tool

        for t in unified_tool_registry.list_tools(only_available=True):
            if not self._is_tool_exposed(t):
                continue
            if hasattr(t, "get_parameters_schema"):
                try:
                    schema = t.get_parameters_schema()
                except Exception:
                    schema = {"type": "object", "properties": {}}
            else:
                schema = {"type": "object", "properties": {}}

            combined_tools[t.name] = {
                "name": t.name,
                "description": t.description or f"Monika tool {t.name}",
                "inputSchema": schema,
            }

        return list(combined_tools.values())

    async def handle_request(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process incoming MCP JSON-RPC 2.0 request."""
        if not isinstance(request, dict):
            return make_error_response(None, INVALID_REQUEST, "JSON-RPC request must be an object")

        req_id = request.get("id")
        method = request.get("method")
        params = request.get("params", {}) or {}

        # Handle notifications (requests without id)
        if req_id is None and method == "notifications/initialized":
            logger.info("[MonikaMcpDispatcher] Client initialized.")
            return None

        if not method:
            return make_error_response(req_id, INVALID_REQUEST, "Missing method")

        if method == "initialize":
            return make_result_response(
                req_id,
                {
                    "protocolVersion": LATEST_PROTOCOL_VERSION,
                    "serverInfo": {"name": self.name, "version": self.version},
                    "capabilities": {"tools": {"listChanged": True}},
                },
            )

        elif method == "ping":
            return make_result_response(req_id, {})

        elif method == "tools/list":
            return make_result_response(req_id, {"tools": self.get_tool_list()})

        elif method == "tools/call":
            if not isinstance(params, dict):
                return make_error_response(req_id, INVALID_PARAMS, "Invalid params object")
            tool_name = params.get("name", "")
            tool_args = params.get("arguments", {}) or {}
            if not isinstance(tool_name, str) or not tool_name:
                return make_error_response(req_id, INVALID_PARAMS, "Missing or invalid tool name")
            if not isinstance(tool_args, dict):
                return make_error_response(req_id, INVALID_PARAMS, "Tool arguments must be an object")

            # 1. Check built-in quant tools (still gated through the allowlist)
            quant_tools = {t["name"]: t for t in self._quant_server.get_tool_definitions()}
            if tool_name in quant_tools:
                if not self._is_quant_tool_exposed(quant_tools[tool_name]):
                    return make_error_response(req_id, INVALID_PARAMS, f"Tool '{tool_name}' is restricted")
                verdict = self._guardrails.validate_tool_call(
                    tool_name,
                    tool_args,
                    context={"is_admin": False, "source": "mcp_dispatcher"},
                )
                if not verdict.allowed:
                    return make_error_response(
                        req_id,
                        INVALID_PARAMS,
                        f"Guardrail blocked '{tool_name}': {verdict.reason}",
                    )
                res = await self._quant_server.handle_request(request)
                self._guardrails.record_tool_call(tool_name, tool_args)
                return res

            # 2. Check UnifiedToolRegistry tools under strict capability allowlist
            t_def = unified_tool_registry.get_tool(tool_name)
            if not t_def:
                return make_error_response(req_id, INVALID_PARAMS, f"Tool '{tool_name}' not found or restricted")
            if not self._is_tool_exposed(t_def):
                return make_error_response(
                    req_id,
                    INVALID_PARAMS,
                    f"Guardrail blocked '{tool_name}': not found or restricted by external MCP policy",
                )

            try:
                verdict = self._guardrails.validate_tool_call(
                    tool_name,
                    tool_args,
                    context={"is_admin": False, "source": "mcp_dispatcher"},
                )
                if not verdict.allowed:
                    return make_error_response(
                        req_id,
                        INVALID_PARAMS,
                        f"Guardrail blocked '{tool_name}': {verdict.reason}",
                    )
                result = await unified_tool_registry.execute_tool(
                    tool_name,
                    tool_args,
                    context={"is_admin": False, "source": "mcp_dispatcher"},
                )
                self._guardrails.record_tool_call(tool_name, tool_args)

                return make_result_response(
                    req_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(result, indent=2)
                                if isinstance(result, (dict, list))
                                else str(result),
                            }
                        ]
                    },
                )
            except Exception as e:
                logger.error(f"[MonikaMcpDispatcher] Error executing tool '{tool_name}': {e}", exc_info=True)
                return make_result_response(
                    req_id,
                    {
                        "isError": True,
                        "content": [{"type": "text", "text": f"Tool execution failed: {str(e)}"}],
                    },
                )

        else:
            return make_error_response(req_id, METHOD_NOT_FOUND, f"Method '{method}' not found")

    async def run_stdio(self) -> None:
        """Runs standard I/O loop reading bounded JSON-RPC frames."""
        await run_stdio_jsonrpc(self.handle_request)
