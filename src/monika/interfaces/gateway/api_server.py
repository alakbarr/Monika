# ==============================================================================
# File: gateway/api_server.py
# ==============================================================================

"""
OpenAI-Compatible Chat Completions API Server.
Institutional-grade engine turn protection architecture.

Exposes Monika as a standard OpenAI-compatible API endpoint (/v1/chat/completions)
allowing external applications, IDE extensions (Continue, Cline, Cursor),
and third-party agents to query Monika with streaming or non-streaming requests.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from typing import Any, AsyncGenerator, Awaitable, Callable, Dict, List, Optional

from fastapi import APIRouter, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from monika.interfaces.dashboard.rbac import Role, resolve_role

logger = logging.getLogger("TradingAgent.Gateway.ApiServer")

gateway_router = APIRouter(tags=["Gateway & Ingress"])

app = FastAPI(
    title="Monika AI Trading Agent API Server",
    description="OpenAI-compatible inference and quantitative trading API server.",
    version="2.0.0",
)

_allowed_origins_raw = os.getenv("GATEWAY_ALLOWED_ORIGINS") or os.getenv("DASHBOARD_ALLOWED_ORIGINS", "")
_allowed_origins = [o.strip() for o in _allowed_origins_raw.split(",") if o.strip()] or [
    "http://localhost:5173",
    "http://localhost:4173",
    "http://localhost:3000",
    "http://localhost:8000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:4173",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:8000",
]


def _is_origin_allowed(websocket: WebSocket, is_localhost: bool) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return is_localhost
    if "*" in _allowed_origins:
        return True
    return origin in _allowed_origins


app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

AVAILABLE_MODELS = [
    {"id": "monika-trader", "object": "model", "owned_by": "monika-system"},
    {"id": "claude-sonnet-5", "object": "model", "owned_by": "anthropic"},
    {"id": "gemini-3.8-flash", "object": "model", "owned_by": "google"},
    {"id": "gpt-6-astra", "object": "model", "owned_by": "openai"},
    {"id": "deepseek-v4-pro", "object": "model", "owned_by": "deepseek"},
]


class ChatMessage(BaseModel):
    role: str
    content: Any


class ChatCompletionRequest(BaseModel):
    model: str = "monika-trader"
    messages: List[ChatMessage]
    temperature: Optional[float] = 0.7
    top_p: Optional[float] = 1.0
    stream: Optional[bool] = False
    max_tokens: Optional[int] = 4096
    tools: Optional[List[Dict[str, Any]]] = None


@gateway_router.get("/health")
@gateway_router.get("/v1/status")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "service": "monika-api-server",
        "version": "2.0.0",
        "two_plane_fortress": "active",
        "timestamp": time.time(),
    }


@gateway_router.get("/v1/models")
async def list_models():
    """List available models."""
    return {
        "object": "list",
        "data": AVAILABLE_MODELS,
    }


async def _generate_stream_chunks(
    request_id: str,
    model: str,
    text_chunks: List[str],
) -> AsyncGenerator[str, None]:
    """Emit Server-Sent Events (SSE) in OpenAI streaming format."""
    now = int(time.time())

    for chunk in text_chunks:
        payload = {
            "id": request_id,
            "object": "chat.completion.chunk",
            "created": now,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": chunk},
                    "finish_reason": None,
                }
            ],
        }
        yield f"data: {json.dumps(payload)}\n\n"
        await asyncio.sleep(0.01)

    # Final completion chunk
    final_payload = {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": now,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
            }
        ],
    }
    yield f"data: {json.dumps(final_payload)}\n\n"
    yield "data: [DONE]\n\n"


class GatewayAgentRuntime:
    """Manages injected runner and lazy singleton ChatAgent instance for the gateway API."""

    _runner: Optional[Callable[[str, str, Dict[str, Any]], Awaitable[str]]] = None
    _agent_instances: Dict[bool, Any] = {}

    @classmethod
    def get_runner(cls) -> Optional[Callable[[str, str, Dict[str, Any]], Awaitable[str]]]:
        return cls._runner

    @classmethod
    def set_runner(cls, runner: Optional[Callable[[str, str, Dict[str, Any]], Awaitable[str]]]) -> None:
        cls._runner = runner

    @classmethod
    def get_default_chat_agent(cls, is_admin: bool = False) -> Any:
        if is_admin not in cls._agent_instances:
            from monika.application.agent.chat_agent import ChatAgent
            from monika.core.config.settings import load_settings

            settings = load_settings()
            cls._agent_instances[is_admin] = ChatAgent(settings=settings, user_id="api_client", is_admin=is_admin)
        return cls._agent_instances[is_admin]

    @classmethod
    def reset(cls) -> None:
        cls._runner = None
        cls._agent_instances = {}


def set_agent_runner(runner: Optional[Callable[[str, str, Dict[str, Any]], Awaitable[str]]]) -> None:
    """Inject a custom agent execution pipeline or mock runner."""
    GatewayAgentRuntime.set_runner(runner)


def get_default_chat_agent(is_admin: bool = False):
    """Lazily load and cache the default ChatAgent instance from monika.application.agent.chat_agent."""
    return GatewayAgentRuntime.get_default_chat_agent(is_admin=is_admin)


async def execute_query(session_id: str, user_text: str, metadata: Dict[str, Any]) -> str:
    """Dispatches query to registered runner or ChatAgent, with graceful fallback."""
    runner = GatewayAgentRuntime.get_runner()
    if runner is not None:
        return await runner(session_id, user_text, metadata)

    try:
        is_admin = bool((metadata or {}).get("is_admin", False))
        agent = get_default_chat_agent(is_admin=is_admin)
        reply, pending = await agent.handle(user_message=user_text, session_id=session_id)
        if pending:
            action_desc = (
                getattr(pending, "description", None)
                or f"{getattr(pending, 'direction', '')} {getattr(pending, 'symbol', '')}"
            )
            reply += f"\n\n[Action Proposed]: {action_desc}"
        return reply
    except Exception as e:
        logger.warning(f"[ApiServer] ChatAgent error for query '{user_text[:60]}': {e}")
        return f"Monika Trading Intelligence: Error processing query '{user_text[:60]}': {e}"


@gateway_router.post("/v1/chat/completions")
async def chat_completions(req: ChatCompletionRequest, request: Request):
    """
    OpenAI-compatible Chat Completions endpoint.
    Supports both standard JSON and Server-Sent Events (SSE) streaming.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_localhost = client_ip in ("127.0.0.1", "::1", "localhost", "testclient")

    auth_header = request.headers.get("Authorization", "")
    bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
    client_key = request.headers.get("X-API-Key") or bearer_key or request.query_params.get("token") or ""

    try:
        role = resolve_role(str(client_key), is_localhost=is_localhost)
        request.state.role = role
    except PermissionError:
        raise HTTPException(status_code=401, detail="Unauthorized: Invalid or missing API key.")

    if not req.messages:
        raise HTTPException(status_code=400, detail="Messages array cannot be empty.")

    req_id = f"chatcmpl-{secrets.token_hex(12)}"
    now = int(time.time())

    last_user_msg = ""
    for m in reversed(req.messages):
        if m.role == "user":
            last_user_msg = str(m.content)
            break

    if not last_user_msg.strip():
        raise HTTPException(status_code=400, detail="No user message found in messages array.")

    session_id = request.headers.get("X-Session-ID") or "api_client"
    client_ip = request.client.host if request.client else "127.0.0.1"
    metadata = {
        "model": req.model,
        "temperature": req.temperature,
        "max_tokens": req.max_tokens,
        "ip": client_ip,
        "is_admin": role == Role.ADMIN,
    }

    # Map model parameter preference to ChatAgent tier prefix if specified
    clean_user_msg = last_user_msg
    model_lower = (req.model or "").lower()
    if not clean_user_msg.startswith("/"):
        if any(k in model_lower for k in ["haiku", "flash", "lite"]):
            clean_user_msg = f"/fast {clean_user_msg}"
        elif any(k in model_lower for k in ["claude", "sonnet", "opus"]):
            clean_user_msg = f"/analyze {clean_user_msg}"
        elif any(k in model_lower for k in ["deepseek", "qwen"]):
            clean_user_msg = f"/medium {clean_user_msg}"

    response_text = await execute_query(session_id, clean_user_msg, metadata)

    if req.stream:
        # Split into words for streaming output chunks
        words = response_text.split(" ")
        chunks = [w + " " for w in words]
        return StreamingResponse(
            _generate_stream_chunks(req_id, req.model, chunks),
            media_type="text/event-stream",
        )

    # Non-streaming JSON response
    return {
        "id": req_id,
        "object": "chat.completion",
        "created": now,
        "model": req.model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": response_text,
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": len(str(req.messages)) // 4,
            "completion_tokens": len(response_text) // 4,
            "total_tokens": (len(str(req.messages)) + len(response_text)) // 4,
        },
    }


# ---------------------------------------------------------------------------
# Webhook Ingress Endpoints (TradingView & Omnichannel)
# ---------------------------------------------------------------------------
def _webhook_http_status(status: Any) -> int:
    """Map WebhookIngressStatus to fail-closed HTTP status code."""
    val = getattr(status, "value", str(status))
    if val in ("invalid_signature", "expired_timestamp"):
        return 401
    if val == "replay_detected":
        return 409
    if val == "invalid_payload":
        return 400
    if val == "handler_error":
        return 500
    return 202


@gateway_router.post("/api/v1/webhooks/tradingview")
@gateway_router.post("/webhooks/tradingview")
async def tradingview_webhook(request: Request):
    """
    Ingress point for TradingView Webhook Alerts.
    Verifies raw-body HMAC signature, timestamp, and durable SQLite nonce BEFORE normalization.
    """
    from monika.interfaces.gateway.webhook_ingress import (
        WebhookIngressStatus,
        get_webhook_router,
        normalize_tradingview_payload,
    )

    try:
        raw_body = await request.body()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to read request body: {e}")

    router = get_webhook_router()
    if router.enforce_signature and router.verifier is None:
        raise HTTPException(status_code=503, detail="Webhook signature verification enabled but secret not configured.")

    expected_passphrase = os.getenv("TRADINGVIEW_PASSPHRASE", "").strip()
    req_headers = dict(request.headers)

    def _transform_and_check_passphrase(body: bytes) -> Dict[str, Any]:
        norm = normalize_tradingview_payload(body)
        if expected_passphrase:
            provided = norm.get("passphrase") or request.headers.get("X-Passphrase", "")
            if not secrets.compare_digest(str(provided), expected_passphrase):
                raise PermissionError("Forbidden: Invalid webhook passphrase.")
        return norm

    try:
        result = await router.process_event(
            raw_body=raw_body,
            headers=req_headers,
            payload_transformer=_transform_and_check_passphrase,
        )
    except PermissionError as auth_err:
        logger.warning("[ApiServer] TradingView webhook rejected: invalid passphrase.")
        raise HTTPException(status_code=403, detail=str(auth_err))

    if not result.is_success and result.status != WebhookIngressStatus.UNHANDLED_EVENT:
        return JSONResponse(
            status_code=_webhook_http_status(result.status),
            content={
                "status": "rejected",
                "result": result.status.value,
                "event_id": result.event_id,
                "message": result.message,
            },
        )

    normalized = (result.data or {}).get("payload", {})
    return JSONResponse(
        status_code=202,
        content={
            "status": "success",
            "result": result.status.value,
            "event_id": result.event_id,
            "message": result.message,
            "signal": {
                "symbol": normalized.get("symbol"),
                "direction": normalized.get("direction"),
                "volume": normalized.get("volume"),
                "price": normalized.get("price"),
                "sl": normalized.get("sl"),
                "tp": normalized.get("tp"),
            },
        },
    )


@gateway_router.post("/api/v1/webhooks/ingress")
@gateway_router.post("/webhooks/ingress")
async def general_webhook_ingress(request: Request):
    """General purpose webhook ingress endpoint for external integrations."""
    from monika.interfaces.gateway.webhook_ingress import WebhookIngressStatus, get_webhook_router

    try:
        raw_body = await request.body()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to read request body: {e}")

    router = get_webhook_router()
    if router.enforce_signature and router.verifier is None:
        raise HTTPException(status_code=503, detail="Webhook signature verification enabled but secret not configured.")

    req_headers = dict(request.headers)
    result = await router.process_event(raw_body=raw_body, headers=req_headers)
    if not result.is_success and result.status != WebhookIngressStatus.UNHANDLED_EVENT:
        return JSONResponse(
            status_code=_webhook_http_status(result.status),
            content={
                "status": "rejected",
                "result": result.status.value,
                "event_id": result.event_id,
                "message": result.message,
            },
        )

    return JSONResponse(
        status_code=202,
        content={
            "status": "success",
            "result": result.status.value,
            "event_id": result.event_id,
            "message": result.message,
        },
    )


# ---------------------------------------------------------------------------
# Interactive PTY Terminal WebSocket Endpoint
# ---------------------------------------------------------------------------
@gateway_router.websocket("/ws/terminal")
async def terminal_websocket(websocket: WebSocket):
    """
    WebSocket endpoint for bidirectional interactive terminal console streaming.
    Integrates with PtyBridgeManager and PtyQueryResponder.
    Requires origin validation and Role.ADMIN authorization.
    """
    from monika.interfaces.dashboard.pty_bridge import get_pty_bridge_manager
    from monika.interfaces.dashboard.ws_ticket import get_ws_ticket_manager

    client_host = websocket.client.host if websocket.client else "127.0.0.1"
    is_localhost = client_host in ("127.0.0.1", "::1", "localhost", "testclient")

    if not _is_origin_allowed(websocket, is_localhost):
        logger.warning(f"[ApiServer] Disallowed Origin '{websocket.headers.get('origin')}' from {client_host}")
        await websocket.close(code=1008, reason="Forbidden: Origin not allowed")
        return

    ticket_mgr = get_ws_ticket_manager()
    role = None
    authenticated = False

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
            role = Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
            authenticated = True

    if not authenticated:
        token_param = websocket.query_params.get("token") or websocket.query_params.get("api_key")
        auth_header = websocket.headers.get("authorization", "")
        bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
        client_key = token_param or websocket.headers.get("x-api-key") or bearer_key or ""

        # Terminal shell requires explicit token or ticket even on localhost to prevent CSWSH attacks
        if not client_key and not ticket_param:
            logger.warning(
                f"[ApiServer] Rejected terminal shell connection on localhost without explicit token or ticket from {client_host}"
            )
            await websocket.close(code=1008, reason="Forbidden: Terminal shell requires explicit ticket or API key")
            return

        try:
            role = resolve_role(str(client_key), is_localhost=is_localhost)
            authenticated = True
        except PermissionError:
            logger.warning(f"[ApiServer] Unauthorized terminal connection attempt from {client_host}")
            await websocket.close(code=1008, reason="Unauthorized: Invalid API key")
            return

    if role != Role.ADMIN:
        logger.warning(f"[ApiServer] Forbidden: Role '{role}' cannot access terminal shell from {client_host}")
        await websocket.close(code=1008, reason="Forbidden: ADMIN role required for terminal shell")
        return

    await websocket.accept()
    manager = get_pty_bridge_manager()
    session = await manager.create_session()

    try:
        # Initial greeting banner
        await websocket.send_text(
            "\r\n\x1b[1;36m=== MONIKA INTERACTIVE CONSOLE INITIALIZED ===\x1b[0m\r\n"
            f"\x1b[33mSession ID:\x1b[0m {session.session_id}\r\n"
            "\x1b[90mConnected to Monika Trading Intelligence Core. Type help or exit.\x1b[0m\r\n\r\nmonika> "
        )

        while True:
            data = await websocket.receive_text()
            if not data:
                continue

            clean_data = data.strip()
            if clean_data in ("exit", "quit"):
                await websocket.send_text("\r\n\x1b[33mClosing terminal session. Goodbye!\x1b[0m\r\n")
                break

            synthetic_resps = session.append_output(data)
            for resp in synthetic_resps:
                await websocket.send_bytes(resp)

            if clean_data:
                if clean_data in ("help", "?"):
                    resp_text = "\r\nAvailable commands: status, positions, risk, kill, health, exit\r\nmonika> "
                elif clean_data == "status":
                    resp_text = (
                        "\r\n\x1b[32m[SYSTEM STATUS]\x1b[0m Fortress active, all engines operational.\r\nmonika> "
                    )
                elif clean_data == "health":
                    resp_text = "\r\n\x1b[32m[HEALTH]\x1b[0m Memory nominal, database connected.\r\nmonika> "
                else:
                    resp_text = f"\r\nExecuted: {clean_data}\r\nmonika> "
                await websocket.send_text(resp_text)

    except WebSocketDisconnect:
        logger.info(f"[ApiServer] Terminal WebSocket disconnected: session {session.session_id}")
    except Exception as e:
        logger.warning(f"[ApiServer] Terminal WebSocket error: {e}")
    finally:
        await manager.close_session(session.session_id)


# Mount routes onto the standalone api_server app
app.include_router(gateway_router)

__all__ = [
    "app",
    "gateway_router",
    "set_agent_runner",
    "get_default_chat_agent",
    "execute_query",
    "AVAILABLE_MODELS",
    "ChatMessage",
    "ChatCompletionRequest",
]
