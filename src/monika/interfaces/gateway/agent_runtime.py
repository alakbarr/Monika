"""
Gateway Agent Runtime & OpenAI SSE Stream Generators.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import logging
import secrets
import sys
import time
from typing import Any, AsyncGenerator, Awaitable, Callable, Dict, List, Optional, Tuple

from monika.application.services.agent_runtime_service import AgentRuntimeFacade

logger = logging.getLogger("TradingAgent.Gateway.ApiServer")

_VIRTUAL_GATEWAY_MODELS = [
    {"id": "monika-trader", "object": "model", "owned_by": "monika-system"},
    {"id": "monika-lite", "object": "model", "owned_by": "monika-system"},
    {"id": "monika-medium", "object": "model", "owned_by": "monika-system"},
    {"id": "monika-deep", "object": "model", "owned_by": "monika-system"},
]


def get_available_gateway_models() -> List[Dict[str, str]]:
    """Return dynamic virtual personas + active UDMC catalog models for /v1/models."""
    items: List[Dict[str, str]] = [dict(m) for m in _VIRTUAL_GATEWAY_MODELS]
    seen = {m["id"] for m in items}
    try:
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        for mid, spec in snap.document.models.items():
            if spec.status != "active" or mid in seen:
                continue
            seen.add(mid)
            items.append({"id": mid, "object": "model", "owned_by": spec.provider})
    except OSError, ValueError, RuntimeError:
        logger.debug("Gateway UDMC model listing fallback to virtual personas")
    return items


AVAILABLE_MODELS = get_available_gateway_models()


async def generate_live_sse_stream(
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
            "choices": [{"index": 0, "delta": {"content": chunk}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(payload)}\n\n"

    final_payload = {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": now,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    yield f"data: {json.dumps(final_payload)}\n\n"
    yield "data: [DONE]\n\n"


async def generate_stream_chunks(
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
            "choices": [{"index": 0, "delta": {"content": chunk}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(payload)}\n\n"
        await asyncio.sleep(0.01)

    final_payload = {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": now,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    yield f"data: {json.dumps(final_payload)}\n\n"
    yield "data: [DONE]\n\n"


class GatewayAgentRuntime:
    """Manages injected runner and caller-isolated ChatAgent instances for the gateway API."""

    _MAX_CACHED_SESSIONS: int = 256
    _runner: Optional[Callable[[str, str, Dict[str, Any]], Awaitable[str]]] = None
    _agent_instances: OrderedDict[Tuple[str, bool], Any] = OrderedDict()

    @classmethod
    def get_runner(cls) -> Optional[Callable[[str, str, Dict[str, Any]], Awaitable[str]]]:
        return cls._runner

    @classmethod
    def set_runner(cls, runner: Optional[Callable[[str, str, Dict[str, Any]], Awaitable[str]]]) -> None:
        cls._runner = runner

    @classmethod
    def get_default_chat_agent(cls, is_admin: bool = False, session_id: Optional[str] = None) -> Any:
        norm_session = str(session_id or "__default__").strip() or "__default__"
        cache_key = (norm_session, bool(is_admin))
        if cache_key not in cls._agent_instances:
            from monika.application.agent.chat_agent import ChatAgent
            from monika.core.config.settings import load_settings
            from monika.core.container import get_container

            container = get_container()
            settings = container.get("settings") or load_settings()
            exec_svc = container.get("execution_service")
            caller_id = "api_client" if norm_session == "__default__" else f"api_client:{norm_session}"
            cls._agent_instances[cache_key] = ChatAgent(
                settings=settings,
                user_id=caller_id,
                is_admin=bool(is_admin),
                execution_service=exec_svc,
            )
        cls._agent_instances.move_to_end(cache_key)
        while len(cls._agent_instances) > cls._MAX_CACHED_SESSIONS:
            cls._agent_instances.popitem(last=False)
        return cls._agent_instances[cache_key]

    @classmethod
    def reset(cls) -> None:
        cls._runner = None
        cls._agent_instances.clear()


def set_agent_runner(runner: Optional[Callable[[str, str, Dict[str, Any]], Awaitable[str]]]) -> None:
    """Inject a custom agent execution pipeline or mock runner."""
    GatewayAgentRuntime.set_runner(runner)


def get_default_chat_agent(is_admin: bool = False, session_id: Optional[str] = None) -> Any:
    """Lazily resolve a session- and privilege-isolated ChatAgent instance."""
    return GatewayAgentRuntime.get_default_chat_agent(is_admin=is_admin, session_id=session_id)


async def execute_gateway_unified_agent(
    agent: Any,
    session_id: str,
    user_text: str,
    metadata: Dict[str, Any],
    on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
) -> tuple[str, Dict[str, int]]:
    """Run real ChatAgent gateway turn through AgentRuntimeFacade (zero infra imports in gateway)."""
    return await AgentRuntimeFacade.run_gateway_unified_turn(
        agent=agent,
        session_id=session_id,
        user_text=user_text,
        metadata=metadata,
        on_text_delta=on_text_delta,
    )


async def execute_query(session_id: str, user_text: str, metadata: Dict[str, Any]) -> str:
    """Dispatches query to registered runner or ChatAgent, with graceful fallback."""
    runner = GatewayAgentRuntime.get_runner()
    if runner is not None:
        return await runner(session_id, user_text, metadata)

    try:
        is_admin = bool((metadata or {}).get("is_admin", False))
        api_mod = sys.modules.get("monika.interfaces.gateway.api_server")
        if api_mod is not None and callable(getattr(api_mod, "get_default_chat_agent", None)):
            resolver_fn = getattr(api_mod, "get_default_chat_agent")
            import inspect

            sig = inspect.signature(resolver_fn)
            if "session_id" in sig.parameters:
                agent = resolver_fn(is_admin=is_admin, session_id=session_id)
            else:
                agent = resolver_fn(is_admin=is_admin)
        else:
            agent = get_default_chat_agent(is_admin=is_admin, session_id=session_id)
        is_stub_agent = hasattr(agent, "_mock_children")
        has_unified_cap = (
            not is_stub_agent
            and hasattr(type(agent), "_resolve_domain_intent")
            and hasattr(type(agent), "get_domain_client")
        )
        if has_unified_cap and (metadata.get("messages") or metadata.get("tools") or metadata.get("_delta_cb")):
            reply, usage_stats = await execute_gateway_unified_agent(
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
