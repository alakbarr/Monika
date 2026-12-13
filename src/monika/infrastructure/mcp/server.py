# ==============================================================================
# File: infrastructure/mcp/server.py
# Description: Monika Model Context Protocol (MCP) Server
# Exposes read-only Monika quantitative trading intelligence and playbooks.
# ==============================================================================

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from monika.domain.ports.mcp import QuantIntelHandlers, get_mcp_quant_intel_handlers
from monika.infrastructure.mcp.protocol import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    make_error_response,
    make_result_response,
    run_stdio_jsonrpc,
)

logger = logging.getLogger("TradingAgent.MCP.Server")


class MonikaMcpServer:
    """Read-only Model Context Protocol (MCP) server for Monika trading intelligence."""

    def __init__(self, settings: Optional[Dict[str, Any]] = None):
        self.settings = settings or {}
        self.server_name = "monika-trading-server"
        self.server_version = "1.1.0"

    def get_tool_definitions(self) -> List[Dict[str, Any]]:
        """Returns MCP-compliant strictly read-only quantitative tool definitions."""
        return [
            {
                "name": "monika_get_status",
                "description": (
                    "Get current Monika system runtime status, kill-switch status, "
                    "execution mode, and active position counts."
                ),
                "inputSchema": {"type": "object", "properties": {}, "required": []},
            },
            {
                "name": "monika_get_open_positions",
                "description": ("List active open paper and real MT5 trading positions with lots and risk metrics."),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "mode": {
                            "type": "string",
                            "enum": ["all", "real", "paper"],
                            "description": "Filter by position mode. Default: 'all'.",
                        }
                    },
                    "required": [],
                },
            },
            {
                "name": "monika_get_macro_regime",
                "description": "Retrieve current detected macro regime, VIX zone, and active market chronicles.",
                "inputSchema": {"type": "object", "properties": {}, "required": []},
            },
            {
                "name": "monika_get_economic_calendar",
                "description": "Retrieve upcoming high- and medium-impact economic calendar events.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "hours_ahead": {
                            "type": "integer",
                            "description": "Hours ahead to inspect (1..168, default: 24).",
                        },
                        "impact_filter": {
                            "type": "string",
                            "enum": ["high", "medium", "all"],
                            "description": "Filter by impact level.",
                        },
                    },
                    "required": [],
                },
            },
            {
                "name": "monika_list_playbooks",
                "description": "List all institutional trading playbooks and crystallized tactical skills in Monika.",
                "inputSchema": {"type": "object", "properties": {}, "required": []},
            },
            {
                "name": "monika_get_playbook",
                "description": "View the complete markdown content of a specific trading playbook or skill.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Exact name of the playbook (e.g. 'central_banks_framework').",
                        }
                    },
                    "required": ["name"],
                },
            },
            {
                "name": "monika_search_session_memory",
                "description": "Search local session transcripts and tool records using SQLite FTS5.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search keyword or natural language query."},
                        "limit": {"type": "integer", "description": "Maximum records to return (1..50, default: 5)."},
                    },
                    "required": ["query"],
                },
            },
        ]

    async def handle_tool_call(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Dispatches a read-only MCP quantitative tool call to Monika services."""
        if tool_name == "monika_get_status":
            from sqlalchemy import select

            from monika.infrastructure.database.db import get_session
            from monika.infrastructure.database.models import PaperTradeRecord, Position, SystemConfig

            from monika.core.config.settings import get_paper_trading_config

            is_paper = bool(get_paper_trading_config(self.settings).get("enabled", True))
            mode_str = "paper" if is_paper else "live"

            try:
                async with get_session() as session:
                    cfgs = (await session.execute(select(SystemConfig))).scalars().all()
                    cfg_map = {c.key: c.value for c in cfgs}
                    open_real = (
                        (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
                    )
                    open_paper = (
                        (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open")))
                        .scalars()
                        .all()
                    )
                    return {
                        "kill_switch": cfg_map.get("kill_switch") == "true",
                        "system_paused": cfg_map.get("system_paused") == "true",
                        "auto_execute": cfg_map.get("auto_execute") == "true",
                        "open_real_positions": len(open_real),
                        "open_paper_positions": len(open_paper),
                        "mode": mode_str,
                    }
            except Exception as e:
                logger.warning(f"[MCP] DB unavailable for monika_get_status (fail-closed): {e}")
                return {
                    "kill_switch": True,
                    "system_paused": True,
                    "auto_execute": False,
                    "open_real_positions": 0,
                    "open_paper_positions": 0,
                    "mode": mode_str,
                    "status": "db_offline",
                }

        elif tool_name == "monika_get_open_positions":
            from sqlalchemy import select

            from monika.infrastructure.database.db import get_session
            from monika.infrastructure.database.models import PaperTradeRecord, Position

            mode = str(arguments.get("mode", "all") or "all").strip().lower()
            if mode not in ("all", "real", "paper"):
                raise ValueError(f"Invalid mode '{mode}': expected 'all', 'real', or 'paper'.")

            positions_data: List[Dict[str, Any]] = []
            async with get_session() as session:
                if mode in ("all", "real"):
                    real_rows = (
                        (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
                    )
                    for r in real_rows:
                        positions_data.append(
                            {
                                "type": "real",
                                "ticket": r.mt5_ticket or r.id,
                                "symbol": r.symbol,
                                "direction": r.direction,
                                "volume": r.volume,
                                "open_price": r.entry_price,
                                "sl": r.sl,
                                "tp": r.tp,
                            }
                        )

                if mode in ("all", "paper"):
                    paper_rows = (
                        (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open")))
                        .scalars()
                        .all()
                    )
                    for p in paper_rows:
                        positions_data.append(
                            {
                                "type": "paper",
                                "ticket": p.id,
                                "symbol": p.symbol,
                                "direction": p.direction,
                                "volume": getattr(p, "requested_lot", None),
                                "risk_pct": getattr(p, "risk_pct", 0.0),
                                "open_price": p.entry_price,
                                "sl": p.stop_loss,
                                "tp": p.take_profit,
                            }
                        )

            return {"count": len(positions_data), "positions": positions_data}

        elif tool_name == "monika_get_macro_regime":
            handlers = get_mcp_quant_intel_handlers()
            if handlers is None or handlers.get_macro_regime is None:
                raise RuntimeError("QuantIntel macro regime handler port is not registered")
            return await handlers.get_macro_regime(self.settings)

        elif tool_name == "monika_get_economic_calendar":
            handlers = get_mcp_quant_intel_handlers()
            if handlers is None or handlers.get_economic_calendar is None:
                raise RuntimeError("QuantIntel economic calendar handler port is not registered")
            safe_args = dict(arguments)
            if "hours_ahead" in safe_args and safe_args["hours_ahead"] is not None:
                safe_args["hours_ahead"] = max(1, min(int(safe_args["hours_ahead"]), 168))
            return await handlers.get_economic_calendar(safe_args)

        elif tool_name == "monika_list_playbooks":
            handlers = get_mcp_quant_intel_handlers()
            if handlers is None or handlers.list_playbooks is None:
                raise RuntimeError("QuantIntel list playbooks handler port is not registered")
            return await handlers.list_playbooks()

        elif tool_name == "monika_get_playbook":
            handlers = get_mcp_quant_intel_handlers()
            if handlers is None or handlers.get_playbook is None:
                raise RuntimeError("QuantIntel get playbook handler port is not registered")
            return await handlers.get_playbook(str(arguments.get("name", "") or ""))

        elif tool_name == "monika_search_session_memory":
            from monika.infrastructure.database.fts5_cjk import Fts5SessionSearch
            from monika.infrastructure.database.session_db_wal import SessionDbWal

            query = str(arguments.get("query", "") or "")
            limit = max(1, min(int(arguments.get("limit", 5)), 50))

            def _run_fts() -> List[Any]:
                wal = SessionDbWal()
                try:
                    conn = wal.get_connection()
                    fts = Fts5SessionSearch(conn)
                    return fts.search(query=query, limit=limit)
                finally:
                    wal.close()

            results = await asyncio.to_thread(_run_fts)
            return {"results": results}

        raise ValueError(f"Unknown MCP tool: '{tool_name}'")

    async def handle_request(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Handles a single JSON-RPC / MCP request dictionary."""
        if not isinstance(req, dict):
            return make_error_response(None, INVALID_REQUEST, "JSON-RPC request must be an object")

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {}) or {}

        if not method:
            return make_error_response(req_id, INVALID_REQUEST, "Missing method")

        if method == "initialize":
            return make_result_response(
                req_id,
                {
                    "protocolVersion": LATEST_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.server_name, "version": self.server_version},
                },
            )

        elif method == "notifications/initialized":
            return None

        elif method == "ping":
            return make_result_response(req_id, {})

        elif method == "tools/list":
            return make_result_response(req_id, {"tools": self.get_tool_definitions()})

        elif method == "tools/call":
            if not isinstance(params, dict):
                return make_error_response(req_id, INVALID_PARAMS, "Invalid params object")
            tool_name = params.get("name")
            arguments = params.get("arguments", {}) or {}
            if not tool_name or not isinstance(tool_name, str):
                return make_error_response(req_id, INVALID_PARAMS, "Missing tool name in tools/call")
            if not isinstance(arguments, dict):
                return make_error_response(req_id, INVALID_PARAMS, "Tool arguments must be an object")

            try:
                result = await self.handle_tool_call(tool_name, arguments)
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
                logger.error(f"Error executing MCP tool '{tool_name}': {e}", exc_info=True)
                return make_result_response(
                    req_id,
                    {
                        "isError": True,
                        "content": [{"type": "text", "text": f"Error: {str(e)}"}],
                    },
                )

        else:
            return make_error_response(req_id, METHOD_NOT_FOUND, f"Method '{method}' not found")

    async def run_stdio(self) -> None:
        """Runs standard I/O loop using the bounded shared JSON-RPC frame handler."""
        await run_stdio_jsonrpc(self.handle_request)


def run_mcp_server(settings: Optional[Dict[str, Any]] = None) -> None:
    """Entrypoint function to run the capability-allowlisted Monika MCP dispatcher over stdio."""
    from monika.core.platform import run_async
    from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher

    dispatcher = MonikaMcpDispatcher(settings=settings)
    run_async(dispatcher.run_stdio())
