# ==============================================================================
# File: gateway/api_server.py
# ==============================================================================

"""
OpenAI-Compatible Chat Completions & Webhook Ingress API Server.
Institutional-grade engine turn protection architecture.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import time
from typing import Any, AsyncGenerator, Dict, List, Optional

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from monika.core.security.http_auth import ROLE_HIERARCHY, Role, resolve_client_locality, resolve_role
from monika.core.streaming.bot_loop_guard import BotLoopGuard
from monika.core.streaming.session_keys import SessionSource, build_session_key
from monika.core.streaming.streaming_lease import get_stream_lease_coordinator, keepalive_stream_lease
from monika.interfaces.gateway.agent_runtime import (
    AVAILABLE_MODELS,
    get_available_gateway_models,
    GatewayAgentRuntime,
    execute_gateway_unified_agent as _execute_gateway_unified_agent,
    execute_query,
    generate_live_sse_stream as _generate_live_sse_stream,
    generate_stream_chunks as _generate_stream_chunks,
    get_default_chat_agent,
    set_agent_runner,
)
from monika.interfaces.gateway.schemas import (
    ChatCompletionResponse,
    GatewayHealthResponse,
    GatewayModelsResponse,
    WebhookIngressResponse,
)

logger = logging.getLogger("TradingAgent.Gateway.ApiServer")

gateway_router = APIRouter(tags=["Gateway & Ingress"])
_api_loop_guard = BotLoopGuard()

_allowed_origins_raw = os.getenv("GATEWAY_ALLOWED_ORIGINS") or os.getenv("DASHBOARD_ALLOWED_ORIGINS", "")
_allowed_origins = [o.strip() for o in _allowed_origins_raw.split(",") if o.strip() and o.strip() != "*"] or [
    "http://localhost:5173",
    "http://localhost:4173",
    "http://localhost:3000",
    "http://localhost:8000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:4173",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:8000",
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
    tool_choice: Optional[Any] = None
    metadata: Optional[Dict[str, Any]] = None


@gateway_router.get("/health", response_model=GatewayHealthResponse)
@gateway_router.get("/v1/status", response_model=GatewayHealthResponse)
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "service": "monika-api-server",
        "version": "2.0.0",
        "two_plane_fortress": "active",
        "timestamp": time.time(),
    }


@gateway_router.get("/v1/models", response_model=GatewayModelsResponse)
async def list_models():
    """List dynamically available virtual + UDMC catalog models."""
    return {"object": "list", "data": get_available_gateway_models()}


@gateway_router.post("/v1/chat/completions", response_model=ChatCompletionResponse)
async def chat_completions(req: ChatCompletionRequest, request: Request):
    """OpenAI-compatible Chat Completions endpoint supporting JSON and SSE streaming."""
    direct_ip = request.client.host if request.client else "127.0.0.1"
    client_ip, is_localhost = resolve_client_locality(direct_ip, request.headers)

    if request.query_params.get("token") or request.query_params.get("api_key"):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: Query parameter API keys (?token=/api_key=) are disabled; use X-API-Key or Bearer header.",
        )

    auth_header = request.headers.get("Authorization", "")
    bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
    client_key = request.headers.get("X-API-Key") or bearer_key or ""

    try:
        role = resolve_role(str(client_key), is_localhost=is_localhost)
        request.state.role = role
    except PermissionError:
        raise HTTPException(status_code=401, detail="Unauthorized: Invalid or missing API key.")

    if ROLE_HIERARCHY.get(role, 0) < ROLE_HIERARCHY[Role.OPERATOR]:
        raise HTTPException(
            status_code=403,
            detail=f"Forbidden: /v1/chat/completions requires Operator or Admin role, current role is '{role.value}'.",
        )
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

    raw_session_hdr = (request.headers.get("X-Session-ID") or "default").strip()
    session_id = build_session_key(
        SessionSource(platform="api", chat_id=raw_session_hdr, chat_type="dm", user_id=role.value)
    )
    guard_ok, guard_reason = _api_loop_guard.check_and_record("api", session_id, role.value, last_user_msg)
    if not guard_ok:
        raise HTTPException(status_code=429, detail=f"LoopGuard blocked repeated request: {guard_reason}")

    metadata: Dict[str, Any] = {
        "model": req.model,
        "temperature": req.temperature,
        "max_tokens": req.max_tokens,
        "tools": req.tools,
        "tool_choice": req.tool_choice,
        "messages": [{"role": m.role, "content": m.content} for m in req.messages],
        "ip": client_ip,
        "is_admin": role == Role.ADMIN,
    }
    req_meta = req.metadata if isinstance(req.metadata, dict) else {}
    for safe_key in ("explicit_domain", "plan_mode", "requested_tier"):
        if safe_key in req_meta and req_meta[safe_key] is not None:
            metadata[safe_key] = req_meta[safe_key]

    clean_user_msg = last_user_msg
    model_lower = (req.model or "").lower()
    if "requested_tier" not in metadata and not clean_user_msg.startswith("/"):
        if any(k in model_lower for k in ["monika-lite", "tier_lite", "haiku", "flash", "lite"]):
            metadata["requested_tier"] = "tier_lite"
        elif any(k in model_lower for k in ["monika-deep", "tier_deep", "claude", "sonnet", "opus"]):
            metadata["requested_tier"] = "tier_deep"
        elif any(k in model_lower for k in ["monika-medium", "tier_medium", "deepseek", "qwen"]):
            metadata["requested_tier"] = "tier_medium"

    if req.stream:
        runner_active = GatewayAgentRuntime.get_runner() is not None
        agent_candidate = (
            None if runner_active else get_default_chat_agent(is_admin=(role == Role.ADMIN), session_id=session_id)
        )
        is_stub_agent = agent_candidate is None or hasattr(agent_candidate, "_mock_children")
        if not is_stub_agent and hasattr(type(agent_candidate), "_resolve_domain_intent"):
            delta_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
            emitted_any = False

            async def _push_delta(chunk: str) -> None:
                nonlocal emitted_any
                if chunk:
                    emitted_any = True
                    await delta_queue.put(chunk)

            async def _drive_stream() -> None:
                try:
                    metadata["_delta_cb"] = _push_delta
                    reply = await execute_query(session_id, clean_user_msg, metadata)
                    if reply and not emitted_any:
                        await delta_queue.put(reply)
                finally:
                    await delta_queue.put(None)

            driver_task = asyncio.create_task(_drive_stream())

            async def _stream_with_task() -> AsyncGenerator[str, None]:
                try:
                    async for sse_line in _generate_live_sse_stream(req_id, req.model, delta_queue):
                        yield sse_line
                finally:
                    if not driver_task.done():
                        driver_task.cancel()
                    try:
                        await driver_task
                    except asyncio.CancelledError, Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

            return StreamingResponse(_stream_with_task(), media_type="text/event-stream")

        async with get_stream_lease_coordinator().acquire_lease(
            session_id, owner=f"gateway_api:{role.value}", timeout_sec=10.0, duration_sec=180.0
        ) as stream_lease:
            async with keepalive_stream_lease(stream_lease, interval_sec=30.0):
                response_text = await execute_query(session_id, clean_user_msg, metadata)
        chunks = [w + " " for w in response_text.split(" ")]
        return StreamingResponse(_generate_stream_chunks(req_id, req.model, chunks), media_type="text/event-stream")

    async with get_stream_lease_coordinator().acquire_lease(
        session_id, owner=f"gateway_api:{role.value}", timeout_sec=10.0, duration_sec=180.0
    ) as stream_lease:
        async with keepalive_stream_lease(stream_lease, interval_sec=30.0):
            response_text = await execute_query(session_id, clean_user_msg, metadata)
    usage_out = metadata.get("_usage_out") if isinstance(metadata.get("_usage_out"), dict) else None
    if usage_out and (usage_out.get("prompt_tokens", 0) > 0 or usage_out.get("completion_tokens", 0) > 0):
        usage_payload: Dict[str, Any] = {
            "prompt_tokens": int(usage_out.get("prompt_tokens", 0)),
            "completion_tokens": int(usage_out.get("completion_tokens", 0)),
            "total_tokens": int(usage_out.get("total_tokens", 0)),
        }
        cached_tok = int(usage_out.get("cached_tokens", 0) or 0)
        if cached_tok > 0:
            usage_payload["prompt_tokens_details"] = {"cached_tokens": cached_tok}
    else:
        prompt_est = max(1, len(str(req.messages)) // 4)
        comp_est = max(0, len(response_text) // 4)
        usage_payload = {
            "prompt_tokens": prompt_est,
            "completion_tokens": comp_est,
            "total_tokens": prompt_est + comp_est,
        }

    return {
        "id": req_id,
        "object": "chat.completion",
        "created": now,
        "model": req.model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": response_text}, "finish_reason": "stop"}],
        "usage": usage_payload,
    }


def _webhook_http_status(status: Any) -> int:
    """Map WebhookIngressStatus to fail-closed HTTP status code."""
    from monika.interfaces.gateway.webhook_ingress import WebhookIngressStatus

    if status in (WebhookIngressStatus.INVALID_SIGNATURE, WebhookIngressStatus.EXPIRED_TIMESTAMP):
        return 401
    if status == WebhookIngressStatus.REPLAY_DETECTED:
        return 409
    if status == WebhookIngressStatus.INVALID_PAYLOAD:
        return 400
    if status == WebhookIngressStatus.HANDLER_ERROR:
        return 500
    val = str(getattr(status, "value", status)).lower()
    if val in ("invalid_signature", "expired_timestamp"):
        return 401
    if val == "replay_detected":
        return 409
    if val == "invalid_payload":
        return 400
    if val == "handler_error":
        return 500
    return 202


@gateway_router.post("/api/v1/webhooks/tradingview", response_model=WebhookIngressResponse)
@gateway_router.post("/webhooks/tradingview", response_model=WebhookIngressResponse)
async def tradingview_webhook(request: Request):
    """TradingView webhook ingress with raw-body HMAC signature, timestamp & nonce checks."""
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
            raw_body=raw_body, headers=req_headers, payload_transformer=_transform_and_check_passphrase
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


@gateway_router.post("/api/v1/webhooks/ingress", response_model=WebhookIngressResponse)
@gateway_router.post("/webhooks/ingress", response_model=WebhookIngressResponse)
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

    result = await router.process_event(raw_body=raw_body, headers=dict(request.headers))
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


def create_gateway_app() -> FastAPI:
    """Create standalone Gateway HTTP/webhook FastAPI app (no fake PTY terminal)."""
    from monika.core.container import get_container

    gateway_app = FastAPI(
        title="Monika AI Trading Agent API Server",
        description="OpenAI-compatible inference and quantitative trading API server.",
        version="2.0.0",
    )
    gateway_app.state.container = get_container()
    gateway_app.add_middleware(
        CORSMiddleware,
        allow_origins=_allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    gateway_app.include_router(gateway_router)
    return gateway_app


app = create_gateway_app()

__all__ = [
    "AVAILABLE_MODELS",
    "ChatCompletionRequest",
    "ChatMessage",
    "GatewayAgentRuntime",
    "_execute_gateway_unified_agent",
    "app",
    "create_gateway_app",
    "execute_query",
    "gateway_router",
    "get_default_chat_agent",
    "set_agent_runner",
]
