# ==============================================================================
# File: analysis/mcp/dispatcher.py
# Description: Unified Model Context Protocol (MCP) Server Dispatcher for Monika
# Exposes both specialized quantitative trading tools and all registered
# UnifiedToolRegistry tools to external AI assistants (Cursor, Claude, IDEs)
# via JSON-RPC 2.0 over standard I/O and HTTP/SSE.
# ==============================================================================

from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any, Dict, List, Optional

from pydantic import BaseModel

from monika.infrastructure.mcp.protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    make_error_response,
    make_result_response,
)
from monika.infrastructure.mcp.server import MonikaMcpServer
from monika.application.analysis.tools.tool_guardrails import ToolGuardrailController
from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.MCP.Dispatcher")


class MonikaMcpDispatcher:
    """Unified MCP Server Dispatcher.

    Serves both:
    1. Built-in Quantitative Trading tools from MonikaMcpServer (positions, macro regime, calendar, playbooks).
    2. Dynamic tools registered in UnifiedToolRegistry (Pydantic v2 schemas).
    """

    def __init__(self, settings: Optional[Dict[str, Any]] = None, name: str = "monika-agent", version: str = "1.0.0"):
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

    def _is_tool_exposed(self, tool_def: Any) -> bool:
        if self._allow_developer_tools:
            return True
        name = str(getattr(tool_def, "name", "") or "")
        if name in {
            "terminal",
            "write_file",
            "execute_code",
            "run_saved_script",
            "propose_action",
            "patch",
            "apply_file_patch",
        }:
            return False
        return True

    def get_tool_list(self) -> List[Dict[str, Any]]:
        """Combine quant tool definitions and dynamic UnifiedToolRegistry tools."""
        combined_tools: Dict[str, Dict[str, Any]] = {}

        # 1. Quant built-in tools
        for q_tool in self._quant_server.get_tool_definitions():
            combined_tools[q_tool["name"]] = q_tool

        # 2. Unified Tool Registry tools (excluding developer/mutating tools unless explicitly enabled)
        for t in unified_tool_registry.list_tools(only_available=True):
            if not self._is_tool_exposed(t):
                continue
            input_model = getattr(t, "input_model", None)
            if (
                input_model is not None
                and isinstance(input_model, type)
                and issubclass(input_model, BaseModel)
                and input_model is not BaseModel
            ):
                try:
                    schema = input_model.model_json_schema()
                    schema.pop("title", None)
                except Exception:
                    schema = {"type": "object", "properties": {}}
            else:
                schema = {"type": "object", "properties": {}}

            tool_def = {
                "name": t.name,
                "description": t.description or f"Monika tool {t.name}",
                "inputSchema": schema,
            }
            combined_tools[t.name] = tool_def

        return list(combined_tools.values())

    async def handle_request(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process incoming MCP JSON-RPC 2.0 request."""
        req_id = request.get("id")
        method = request.get("method")
        params = request.get("params", {}) or {}

        # Handle notifications (requests without id)
        if req_id is None:
            if method == "notifications/initialized":
                logger.info("[MonikaMcpDispatcher] Client initialized.")
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": LATEST_PROTOCOL_VERSION,
                    "serverInfo": {
                        "name": self.name,
                        "version": self.version,
                    },
                    "capabilities": {
                        "tools": {
                            "listChanged": True,
                        }
                    },
                },
            }

        elif method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": self.get_tool_list(),
                },
            }

        elif method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments", {}) or {}

            # Check if it's one of the dedicated quant tools
            quant_tool_names = {t["name"] for t in self._quant_server.get_tool_definitions()}
            if tool_name in quant_tool_names:
                verdict = self._guardrails.validate_tool_call(
                    tool_name,
                    tool_args if isinstance(tool_args, dict) else {},
                    context={"is_admin": False, "source": "mcp_dispatcher"},
                )
                if not verdict.allowed:
                    return make_error_response(
                        req_id,
                        INVALID_PARAMS,
                        f"Guardrail blocked '{tool_name}': {verdict.reason}",
                    )
                res = await self._quant_server.handle_request(request)
                if hasattr(self._guardrails, "record_tool_call"):
                    self._guardrails.record_tool_call(tool_name, tool_args if isinstance(tool_args, dict) else {})
                return res

            # Check if it's in the UnifiedToolRegistry
            t_def = unified_tool_registry.get_tool(tool_name)
            if not t_def or not self._is_tool_exposed(t_def):
                return make_error_response(req_id, INVALID_PARAMS, f"Tool '{tool_name}' not found or restricted")

            try:
                call_args = tool_args if isinstance(tool_args, dict) else {}
                verdict = self._guardrails.validate_tool_call(
                    tool_name,
                    call_args,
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
                    call_args,
                    context={"is_admin": False, "source": "mcp_dispatcher"},
                )
                if hasattr(self._guardrails, "record_tool_call"):
                    self._guardrails.record_tool_call(tool_name, call_args)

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

    async def run_stdio(self):
        """Runs standard I/O loop reading lines from stdin and writing JSON responses to stdout."""
        loop = asyncio.get_running_loop()
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                break

            line_str = line.strip()
            if not line_str:
                continue

            try:
                req = json.loads(line_str)
            except Exception as e:
                err_resp = make_error_response(None, PARSE_ERROR, f"Invalid JSON: {e}")
                sys.stdout.write(json.dumps(err_resp) + "\n")
                sys.stdout.flush()
                continue

            resp = await self.handle_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
