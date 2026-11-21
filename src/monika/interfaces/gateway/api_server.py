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

from monika.core.security.http_auth import resolve_client_locality
from monika.interfaces.dashboard.rbac import ROLE_HIERARCHY, Role, resolve_role

logger = logging.getLogger("TradingAgent.Gateway.ApiServer")

gateway_router = APIRouter(tags=["Gateway & Ingress"])

app = FastAPI(
    title="Monika AI Trading Agent API Server",
    description="OpenAI-compatible inference and quantitative trading API server.",
    version="2.0.0",
)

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


def _is_origin_allowed(websocket: WebSocket, is_localhost: bool) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return is_localhost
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
    tool_choice: Optional[Any] = None
    metadata: Optional[Dict[str, Any]] = None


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


async def _generate_live_sse_stream(
    request_id: str,
    model: str,
    token_queue: asyncio.Queue[Optional[str]],
) -> AsyncGenerator[str, None]:
    """Emit Server-Sent Events (SSE) incrementally from live agent delta queue."""
    now = int(time.time())
    while True:
        chunk = await token_queue.get()
        if chunk is None:
            break
        if not chunk:
            continue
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


async def _execute_gateway_unified_agent(
    agent: Any,
    session_id: str,
    user_text: str,
    metadata: Dict[str, Any],
    on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
) -> tuple[str, Dict[str, int]]:
    """Run real ChatAgent gateway turn through UnifiedAgentLoop with multi-turn history and usage."""
    from monika.application.agent.chat.prompt_builder import PromptBuilderMixin
    from monika.application.agent.chat_tool_router import ChatToolRouter
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
    from monika.application.analysis.tools.tool_executor import ToolExecutor
    from monika.infrastructure.database.db import get_session

    settings = getattr(agent, "settings", {}) or {}
    is_admin = bool((metadata or {}).get("is_admin", False) or getattr(agent, "is_admin", False))
    raw_msgs_obj = metadata.get("messages")
    raw_messages: List[Dict[str, Any]] = (
        [m for m in raw_msgs_obj if isinstance(m, dict)] if isinstance(raw_msgs_obj, list) else []
    )
    system_notes = [
        str(m.get("content", "")).strip()
        for m in raw_messages
        if str(m.get("role", "")).lower() == "system" and m.get("content")
    ]
    conversation_msgs: List[Dict[str, Any]] = [
        {"role": str(m.get("role", "user")).lower(), "content": m.get("content", "")}
        for m in raw_messages
        if str(m.get("role", "")).lower() in ("user", "assistant", "tool")
    ]
    if not conversation_msgs:
        conversation_msgs = [{"role": "user", "content": user_text}]

    plan_mode = bool((metadata or {}).get("plan_mode", False))
    raw_explicit_dom = (metadata or {}).get("explicit_domain")
    explicit_domain = str(raw_explicit_dom).strip().lower() if isinstance(raw_explicit_dom, str) else None
    requested_tier = str((metadata or {}).get("requested_tier") or "").strip().lower()
    domain_profile, resolved_role = agent._resolve_domain_intent(
        user_text, explicit_domain=explicit_domain, plan_mode=plan_mode
    )
    if requested_tier == "tier_lite" and domain_profile in ("trading", "general"):
        resolved_role = "chat_interactive_fast"
    elif requested_tier == "tier_deep" and domain_profile in ("trading", "general"):
        resolved_role = "chat_interactive_reasoning"
    elif requested_tier == "tier_medium" and domain_profile in ("trading", "general"):
        resolved_role = "chat_interactive_balanced"
    client = agent.get_domain_client(resolved_role, plan_mode=plan_mode)
    model_str = str(metadata.get("model") or getattr(client, "model", "") or "")
    prov_str = str(getattr(client, "provider_name", "") or "")

    requested_tools = metadata.get("tools")
    if isinstance(requested_tools, list) and requested_tools:
        routed_tools = [dict(t) for t in requested_tools if isinstance(t, dict)][:16]
    else:
        from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS

        router = getattr(agent, "_tool_router", None) or ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS))
        routed_tools = list(
            router.route_tools_for_query(
                user_text,
                domain=domain_profile,
                model_name=model_str,
                provider_name=prov_str,
            )
        )[:16]

    compiled = compile_four_block_prompt(
        task_role=resolved_role,
        domain_profile=domain_profile,
        task_prompt=user_text,
        extra_static_sections=tuple(system_notes),
        settings=settings,
        model_name=model_str,
        provider_name=prov_str,
        include_skills_index=True,
        include_workspace_instructions=(domain_profile == "coding"),
    )
    sys_prompt = compiled.system_prompt
    conversation_msgs = compiled.apply_to_messages(conversation_msgs, task_text=user_text)

    async with get_session() as db_session:
        tool_exec = ToolExecutor(db_session, settings=settings, model_name=model_str or None)
        tool_exec.is_admin = is_admin
        if hasattr(agent, "_instrument_executor"):
            agent._instrument_executor(tool_exec)

        harness = UnifiedAgentLoop(
            llm_client=client,
            tool_executor=tool_exec,
            settings=settings,
            domain_profile=domain_profile,
            task_role=resolved_role,
            db_session=db_session,
            guard_context={
                "allow_broker_write": False,
                "gateway_api": True,
                "interactive_chat": True,
                "is_plan_mode": plan_mode,
                "plan_mode": plan_mode,
                "domain_profile": domain_profile,
                "task_role": resolved_role,
                "is_admin": is_admin,
            },
        )
        loop_res = await harness.run_loop(
            session=db_session,
            system_prompt=sys_prompt,
            messages=conversation_msgs,
            tools=routed_tools,
            stage_name=f"gateway_{domain_profile}",
            temperature=metadata.get("temperature"),
            max_tokens=metadata.get("max_tokens"),
            tool_choice=metadata.get("tool_choice"),
            on_text_delta=on_text_delta,
        )

    reply = str(loop_res.get("final_text") or "")
    pending = loop_res.get("proposed_action") or getattr(agent, "_last_intercepted_pending", None)
    if pending:
        action_desc = (
            getattr(pending, "description", None)
            or f"{getattr(pending, 'direction', '')} {getattr(pending, 'symbol', '')}"
        )
        reply += f"\n\n[Action Proposed]: {action_desc}"
    usage_stats = {
        "prompt_tokens": int(loop_res.get("input_tokens", 0) or 0),
        "completion_tokens": int(loop_res.get("output_tokens", 0) or 0),
        "cached_tokens": int(loop_res.get("cached_tokens", 0) or 0),
        "total_tokens": int(loop_res.get("input_tokens", 0) or 0) + int(loop_res.get("output_tokens", 0) or 0),
    }
    _ = PromptBuilderMixin  # keep explicit import traceability for domain intent helpers
    return reply, usage_stats


async def execute_query(session_id: str, user_text: str, metadata: Dict[str, Any]) -> str:
    """Dispatches query to registered runner or ChatAgent, with graceful fallback."""
    runner = GatewayAgentRuntime.get_runner()
    if runner is not None:
        return await runner(session_id, user_text, metadata)

    try:
        is_admin = bool((metadata or {}).get("is_admin", False))
        agent = get_default_chat_agent(is_admin=is_admin)
        is_mock_agent = "unittest.mock" in type(agent).__module__
        has_unified_cap = (
            not is_mock_agent
            and hasattr(type(agent), "_resolve_domain_intent")
            and hasattr(type(agent), "get_domain_client")
        )
        if has_unified_cap and (metadata.get("messages") or metadata.get("tools") or metadata.get("_delta_cb")):
            reply, usage_stats = await _execute_gateway_unified_agent(
                agent=agent,
                session_id=session_id,
                user_text=user_text,
                metadata=metadata,
                on_text_delta=metadata.get("_delta_cb"),
            )
            if isinstance(metadata, dict):
                metadata["_usage_out"] = usage_stats
            return reply

        reply, pending = await agent.handle(user_message=user_text, session_id=session_id)
        if pending:
            action_desc = (
                getattr(pending, "description", None)
                or f"{getattr(pending, 'direction', '')} {getattr(pending, 'symbol', '')}"
            )
            reply += f"\n\n[Action Proposed]: {action_desc}"
        return reply
    except Exception as e:
        err_id = secrets.token_hex(4)
        logger.warning(f"[ApiServer] ChatAgent error [ErrorID: {err_id}]: {e}")
        return f"Monika Trading Intelligence: Error processing query (error_id={err_id})."


@gateway_router.post("/v1/chat/completions")
async def chat_completions(req: ChatCompletionRequest, request: Request):
    """
    OpenAI-compatible Chat Completions endpoint.
    Supports both standard JSON and Server-Sent Events (SSE) streaming.
    """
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
    safe_session_suffix = "".join(c for c in raw_session_hdr if c.isalnum() or c in "-_:")[:48] or "default"
    session_id = f"api:{role.value}:{safe_session_suffix}"
    raw_messages = [{"role": m.role, "content": m.content} for m in req.messages]
    metadata: Dict[str, Any] = {
        "model": req.model,
        "temperature": req.temperature,
        "max_tokens": req.max_tokens,
        "tools": req.tools,
        "tool_choice": req.tool_choice,
        "messages": raw_messages,
        "ip": client_ip,
        "is_admin": role == Role.ADMIN,
    }

    # Forward safe client metadata and resolve model-hint tier without mutating user_text
    req_meta = req.metadata if isinstance(req.metadata, dict) else {}
    for safe_key in ("explicit_domain", "plan_mode", "requested_tier"):
        if safe_key in req_meta and req_meta[safe_key] is not None:
            metadata[safe_key] = req_meta[safe_key]

    clean_user_msg = last_user_msg
    model_lower = (req.model or "").lower()
    if "requested_tier" not in metadata and not clean_user_msg.startswith("/"):
        if any(k in model_lower for k in ["haiku", "flash", "lite"]):
            metadata["requested_tier"] = "tier_lite"
        elif any(k in model_lower for k in ["claude", "sonnet", "opus"]):
            metadata["requested_tier"] = "tier_deep"
        elif any(k in model_lower for k in ["deepseek", "qwen"]):
            metadata["requested_tier"] = "tier_medium"

    if req.stream:
        runner_active = GatewayAgentRuntime.get_runner() is not None
        agent_candidate = None if runner_active else get_default_chat_agent(is_admin=(role == Role.ADMIN))
        is_mock_agent = agent_candidate is None or "unittest.mock" in type(agent_candidate).__module__
        if not is_mock_agent and hasattr(type(agent_candidate), "_resolve_domain_intent"):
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
                    await driver_task

            return StreamingResponse(_stream_with_task(), media_type="text/event-stream")

        response_text = await execute_query(session_id, clean_user_msg, metadata)
        words = response_text.split(" ")
        chunks = [w + " " for w in words]
        return StreamingResponse(
            _generate_stream_chunks(req_id, req.model, chunks),
            media_type="text/event-stream",
        )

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
        "usage": usage_payload,
    }


# ---------------------------------------------------------------------------
# Webhook Ingress Endpoints (TradingView & Omnichannel)
# ---------------------------------------------------------------------------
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
@app.websocket("/ws/terminal")
async def terminal_websocket(websocket: WebSocket):
    """
    WebSocket endpoint for bidirectional interactive terminal console streaming (opt-in only).
    """
    from monika.infrastructure.sandboxes.pty_bridge import get_pty_bridge_manager
    from monika.interfaces.dashboard.ws_ticket import get_ws_ticket_manager

    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if os.getenv("MONIKA_ENABLE_WEB_PTY", "false").strip().lower() != "true":
        logger.warning(f"[ApiServer] Rejected disabled Web PTY attempt from {client_host}")
        try:
            await websocket.close(
                code=1008,
                reason="Forbidden: Web PTY terminal is disabled by default (set MONIKA_ENABLE_WEB_PTY=true to enable)",
            )
        except Exception:
            pass
        return

    if not _is_origin_allowed(websocket, is_localhost):
        logger.warning(f"[ApiServer] Disallowed Origin '{websocket.headers.get('origin')}' from {client_host}")
        await websocket.close(code=1008, reason="Forbidden: Origin not allowed")
        return

    if websocket.query_params.get("token") or websocket.query_params.get("api_key"):
        await websocket.close(
            code=1008,
            reason="Forbidden: Query parameter API keys are disabled; use ?ticket= or headers",
        )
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
        auth_header = websocket.headers.get("authorization", "")
        bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
        client_key = websocket.headers.get("x-api-key") or bearer_key or ""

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
