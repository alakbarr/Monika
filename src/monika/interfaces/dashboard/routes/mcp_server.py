# ==============================================================================
# File: logging_observability/dashboard/routes/mcp_server.py
# Description: Model Context Protocol (MCP) HTTP/SSE Server Router for Dashboard API
# Exposes Monika quantitative trading intelligence and tools to external
# clients over network HTTP/SSE (Cursor, Claude Code, Antigravity, etc.)
# ==============================================================================

import asyncio
import json
import logging
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep

logger = logging.getLogger("TradingAgent.Dashboard.MCP")

MAX_ACTIVE_MCP_SESSIONS = 32

mcp_router = APIRouter(
    prefix="/api/v1/mcp",
    tags=["Model Context Protocol"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)

# Session queue store for active SSE client connections
_active_mcp_sessions: Dict[str, asyncio.Queue] = {}


class McpDispatcherRuntime:
    """Manages lazy singleton lifecycle for MonikaMcpDispatcher."""

    _dispatcher: Optional[MonikaMcpDispatcher] = None

    @classmethod
    def get(cls) -> MonikaMcpDispatcher:
        if cls._dispatcher is None:
            from monika.application.bootstrap import ensure_infra_ports_registered

            ensure_infra_ports_registered()
            cls._dispatcher = MonikaMcpDispatcher()
        return cls._dispatcher

    @classmethod
    def reset(cls) -> None:
        cls._dispatcher = None


def get_dispatcher() -> MonikaMcpDispatcher:
    return McpDispatcherRuntime.get()


@mcp_router.get("/tools")
@require_role(Role.OPERATOR)
async def list_mcp_tools(request: Request):
    """List all MCP tools exposed by Monika."""
    dispatcher = get_dispatcher()
    tools = dispatcher.get_tool_list()
    return JSONResponse(content={"tools": tools, "count": len(tools)})


@mcp_router.get("/sse")
@require_role(Role.OPERATOR)
async def mcp_sse_endpoint(request: Request):
    """Server-Sent Events (SSE) endpoint for standard MCP client connections."""
    if len(_active_mcp_sessions) >= MAX_ACTIVE_MCP_SESSIONS:
        raise HTTPException(status_code=503, detail="Too many active MCP SSE sessions")
    session_id = str(uuid.uuid4())
    queue: asyncio.Queue = asyncio.Queue(maxsize=500)
    _active_mcp_sessions[session_id] = queue

    logger.info(f"[MCP-SSE] Client connected. Session ID: {session_id}")

    async def event_generator():
        # Step 1: Send endpoint event directing POST requests to /api/v1/mcp/messages
        post_endpoint = f"/api/v1/mcp/messages?sessionId={session_id}"
        yield f"event: endpoint\ndata: {post_endpoint}\n\n"

        try:
            while True:
                if await request.is_disconnected():
                    logger.info(f"[MCP-SSE] Client disconnected: {session_id}")
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: message\ndata: {json.dumps(msg)}\n\n"
                except asyncio.TimeoutError:
                    # Ping / keep-alive comment
                    yield ": keep-alive\n\n"
        finally:
            _active_mcp_sessions.pop(session_id, None)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@mcp_router.post("/messages")
@require_role(Role.ADMIN)
async def mcp_post_message(request: Request, sessionId: Optional[str] = Query(None)):
    """Receives JSON-RPC requests from MCP clients and returns response."""
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error: malformed JSON payload"},
            },
        )

    dispatcher = get_dispatcher()
    resp = await dispatcher.handle_request(payload)

    # If associated with an active SSE session queue, push onto queue and return 202
    if sessionId and sessionId in _active_mcp_sessions:
        if resp is not None:
            try:
                _active_mcp_sessions[sessionId].put_nowait(resp)
            except asyncio.QueueFull:
                logger.warning(f"[MCP-SSE] Session {sessionId} queue full; dropping message.")
        return Response(status_code=202, content="Accepted")

    # Otherwise return response directly in HTTP response body
    if resp is not None:
        return JSONResponse(content=resp)
    return Response(status_code=204)
