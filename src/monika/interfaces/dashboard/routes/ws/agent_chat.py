"""
Agent Chat WebSocket Endpoint (/ws/agent-chat).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import copy
import logging
from typing import Any, Optional

from fastapi import WebSocket, WebSocketDisconnect

from monika.core.container import ServiceContainer
from monika.core.security.http_auth import (
    LOCAL_SESSION_COOKIE_NAME,
    SafeModeManager,
    get_ws_ticket_manager,
    resolve_client_locality,
)
from monika.core.serialization import fast_json
from monika.interfaces.dashboard.rbac import ROLE_HIERARCHY, Role, resolve_role
from monika.interfaces.dashboard.routes.common import (
    _active_websockets,
    _CONTAINER_DEP,
    broadcast_live_event,
    get_buffered_events_since,
    get_current_stream_seq,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.routes.ws.agent_chat_turn import (
    run_chat_turn_impl as _run_chat_turn_impl,
)
from monika.interfaces.dashboard.routes.ws.common import (
    MAX_ACTIVE_WEBSOCKETS,
    attach_ws_security_state,
    authorize_ws_chat_session,
    is_origin_allowed,
    read_ws_security_state,
    resolve_ws_pre_accept_auth,
    router,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.WebSocket.AgentChat")

_active_chat_agents: set[Any] = set()
_active_chat_sessions: dict[WebSocket, tuple[Any, str, Role]] = {}
_pending_ui_acks: dict[str, asyncio.Future[dict[str, Any]]] = {}
_latest_ui_state: dict[str, Any] = {}


def get_latest_live_ui_state() -> dict[str, Any]:
    """Return latest reported live UI state snapshot from connected AgentChat WebSocket."""
    return copy.deepcopy(_latest_ui_state)


async def dispatch_ui_command_to_ws(
    command: dict[str, Any],
    *,
    await_ack: bool = False,
    timeout_seconds: float = 2.0,
) -> tuple[int, Optional[dict[str, Any]]]:
    """Broadcast a structured `ui_command` over active AgentChat sockets and optionally await ACK."""
    targets = list(_active_chat_sessions.keys()) or list(_active_websockets)
    if not targets:
        return 0, None

    cmd_id = str(command.get("command_id") or "")
    ack_future: Optional[asyncio.Future[dict[str, Any]]] = None
    if await_ack and cmd_id:
        loop = asyncio.get_running_loop()
        ack_future = loop.create_future()
        _pending_ui_acks[cmd_id] = ack_future

    payload = {"type": "ui_command", **command}
    sent = 0
    for ws in targets:
        try:
            await ws.send_json(payload)
            sent += 1
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    if sent == 0:
        if ack_future is not None:
            _pending_ui_acks.pop(cmd_id, None)
        return 0, None

    if ack_future is None:
        return sent, None

    try:
        ack_payload = await asyncio.wait_for(ack_future, timeout=timeout_seconds)
        return sent, ack_payload
    except asyncio.TimeoutError:
        return sent, None
    finally:
        _pending_ui_acks.pop(cmd_id, None)


async def downgrade_agent_chat_sessions_for_fingerprint(fingerprint: str, target_role: Role) -> int:
    """Apply Safe-Mode role downgrade live onto active AgentChat WebSockets."""
    downgraded = 0
    for ws, (chat_agent, ws_fp, _) in list(_active_chat_sessions.items()):
        if ws_fp == fingerprint:
            chat_agent.is_admin = target_role == Role.ADMIN
            try:
                await ws.send_json(
                    {
                        "type": "role_changed",
                        "role": target_role.value,
                        "safe_mode": True,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            downgraded += 1
    return downgraded


def extract_tier_models(cfg: dict[str, Any]) -> dict[str, str]:
    """Extract live 4-tier chat + deep_research primary models from settings."""
    llm_cfg = cfg.get("llm", {}) if isinstance(cfg, dict) else {}
    task_roles = (llm_cfg.get("task_roles") or llm_cfg.get("roles") or {}) if isinstance(llm_cfg, dict) else {}
    fast_model = str(
        (task_roles.get("chat_fast") or {}).get("primary")
        or (task_roles.get("chat_interactive_fast") or {}).get("primary")
        or (task_roles.get("chat_telegram") or {}).get("primary")
        or "gemini-3.5-flash-lite"
    )
    medium_model = str(
        (task_roles.get("chat_medium") or {}).get("primary")
        or (task_roles.get("chat_interactive_balanced") or {}).get("primary")
        or (task_roles.get("chat_telegram_medium") or {}).get("primary")
        or "glm-5.3-flash"
    )
    deep_model = str(
        (task_roles.get("chat_deep") or {}).get("primary")
        or (task_roles.get("chat_interactive_reasoning") or {}).get("primary")
        or (task_roles.get("chat_telegram_complex") or {}).get("primary")
        or "deepseek-v4.1-flash-1017"
    )
    research_model = str(
        (task_roles.get("deep_research") or {}).get("primary")
        or (task_roles.get("chat_interactive_pro") or {}).get("primary")
        or "gemini-4-argon"
    )
    return {
        "fast": fast_model,
        "medium": medium_model,
        "deep": deep_model,
        "complex": deep_model,
        "deep_research": research_model,
    }


def refresh_active_chat_agents_settings(new_settings: dict[str, Any]) -> int:
    """Hot-refresh LLM tier clients on all active WebSocket ChatAgent instances."""
    refreshed = 0
    for agent in list(_active_chat_agents):
        reload_fn = getattr(agent, "reload_llm_settings", None)
        if callable(reload_fn):
            try:
                reload_fn(copy.deepcopy(new_settings))
                refreshed += 1
            except Exception as exc:
                logger.warning(f"[AgentChat WS] Failed refreshing active ChatAgent settings: {exc}")
    return refreshed


@router.websocket("/ws/agent-chat")
async def websocket_agent_chat(
    websocket: WebSocket,
    container: ServiceContainer = _CONTAINER_DEP,
) -> None:
    """Bidirectional streaming chat with Trading Agent for dashboard."""
    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if not is_origin_allowed(websocket, is_localhost):
        await websocket.close(code=1008, reason="Forbidden: Origin not allowed")
        return
    if websocket.query_params.get("token") or websocket.query_params.get("api_key"):
        await websocket.close(
            code=1008,
            reason="Forbidden: Query parameter API keys are disabled; use ?ticket= or headers",
        )
        return

    ticket_mgr = get_ws_ticket_manager()
    should_abort, role, principal_uid, authenticated = await resolve_ws_pre_accept_auth(
        websocket,
        client_host=client_host,
        is_localhost=is_localhost,
        ws_logger=logger,
        log_prefix="[AgentChat WS]",
    )
    if should_abort:
        return

    if len(_active_websockets) >= MAX_ACTIVE_WEBSOCKETS:
        await websocket.close(code=1013, reason="Server busy: WebSocket connection limit reached")
        return

    requested_sid_param = websocket.query_params.get("session_id")
    session_id = ""
    if authenticated:
        ok_sid, session_id, sid_err = authorize_ws_chat_session(requested_sid_param, role, principal_uid)
        if not ok_sid:
            await websocket.close(code=1008, reason=sid_err)
            return

    await websocket.accept()

    if not authenticated:
        try:
            raw_auth = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
            auth_msg = fast_json.loads(raw_auth)
            if auth_msg.get("type") == "authenticate":
                if auth_msg.get("ticket"):
                    ticket_payload = ticket_mgr.validate_and_consume(auth_msg["ticket"])
                    if ticket_payload:
                        base_r = (
                            Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
                        )
                        fp_t = ticket_payload.fingerprint or SafeModeManager.principal_fingerprint("")
                        role = SafeModeManager.resolve_effective_role(base_r, fp_t)
                        attach_ws_security_state(websocket, fingerprint=fp_t, base_role=base_r)
                        principal_uid = ticket_payload.user_id
                        authenticated = True
                    else:
                        await websocket.close(code=1008, reason="Unauthorized: Expired or invalid ticket")
                        return
                else:
                    token = auth_msg.get("token") or auth_msg.get("api_key") or ""
                    base_r = resolve_role(str(token), is_localhost=is_localhost)
                    fp_h = SafeModeManager.principal_fingerprint(str(token))
                    role = SafeModeManager.resolve_effective_role(base_r, fp_h)
                    attach_ws_security_state(websocket, fingerprint=fp_h, base_role=base_r)
                    authenticated = True
            else:
                await websocket.close(code=1008, reason="Unauthorized: Expected authenticate message")
                return
        except WebSocketDisconnect:
            return
        except asyncio.TimeoutError, fast_json.JSONDecodeError, PermissionError:
            try:
                await websocket.close(code=1008, reason="Unauthorized: Authentication handshake failed")
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            return

        ok_sid, session_id, sid_err = authorize_ws_chat_session(requested_sid_param, role, principal_uid)
        if not ok_sid:
            await websocket.close(code=1008, reason=sid_err)
            return

    from monika.core.config.settings import load_settings

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    raw_dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    loaded_cfg: dict[str, Any] = {}
    try:
        loaded_cfg = await asyncio.to_thread(load_settings)
    except Exception as _cfg_err:
        logger.debug(f"[AgentChat WS] Failed to load settings: {_cfg_err}")

    tier_models = extract_tier_models(loaded_cfg)

    turn_task: Optional[asyncio.Task[Any]] = None
    active_agent: Optional[Any] = None
    _active_websockets.add(websocket)

    try:
        await websocket.send_json(
            {
                "type": "connection_established",
                "role": role.value if role else "viewer",
                "session_id": session_id,
                "current_seq": get_current_stream_seq(),
                "tier_models": tier_models,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
        since_raw = websocket.query_params.get("since_seq") or websocket.query_params.get("last_seq")
        if since_raw is not None:
            try:
                since_seq = int(since_raw)
                for ev in get_buffered_events_since(since_seq):
                    if ev.get("session_id") is None or ev.get("session_id") == session_id:
                        await websocket.send_text(fast_json.dumps(ev))
            except ValueError, TypeError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        merged_approvals: list[dict[str, Any]] = []
        seen_aids: set[str] = set()
        try:
            from monika.application.agent.chat.pending_actions import (
                list_active_persisted_pending_actions,
                serialize_open_approval_item,
            )
            from monika.domain.risk.approval_hub import ApprovalHub

            for req in ApprovalHub.get_instance().get_open_requests():
                item_dict = serialize_open_approval_item(req)
                aid = str(item_dict.get("action_id") or item_dict.get("id") or "")
                if aid:
                    seen_aids.add(aid)
                merged_approvals.append(item_dict)
            if (ROLE_HIERARCHY.get(role, 0) if role is not None else 0) >= ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                for persisted in await list_active_persisted_pending_actions():
                    if persisted.action_id not in seen_aids:
                        seen_aids.add(persisted.action_id)
                        merged_approvals.append(serialize_open_approval_item(persisted))
            if merged_approvals:
                await websocket.send_json({"type": "open_approvals", "requests": merged_approvals})
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        raw_settings = raw_dep_settings or loaded_cfg
        settings: dict[str, Any] = dict(raw_settings) if isinstance(raw_settings, dict) else raw_settings.model_dump()
        from monika.application.agent.chat_agent import ChatAgent
        from monika.core.security.owner_principal import resolve_owner_principal_id

        owner_pid = resolve_owner_principal_id(
            principal_uid,
            settings=settings,
            is_admin=(role == Role.ADMIN),
            interface="web",
        )
        agent = ChatAgent(settings=settings, user_id=session_id, is_admin=(role == Role.ADMIN), interface="interactive")
        try:
            agent.principal_id = owner_pid
        except Exception as _pid_err:
            logger.debug(f"[AgentChat WS] Could not bind principal_id on ChatAgent: {_pid_err}")
        active_agent = agent
        _active_chat_agents.add(agent)
        ws_fp, ws_base_role = read_ws_security_state(websocket, default_role=role)
        _active_chat_sessions[websocket] = (agent, ws_fp, ws_base_role)
        tools_used: list[str] = []

        async def tool_event_hook(event_type: str, data: dict[str, Any]) -> None:
            if event_type == "start":
                tool_name = data.get("tool", "")
                if tool_name not in tools_used:
                    tools_used.append(tool_name)
                await websocket.send_json(
                    {
                        "type": "tool_start",
                        "tool": tool_name,
                        "input": data.get("input", {}),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
            elif event_type == "result":
                await websocket.send_json(
                    {
                        "type": "tool_result",
                        "tool": data.get("tool", ""),
                        "summary": data.get("summary", ""),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )

        agent.set_tool_event_listener(tool_event_hook)

        while True:
            raw_data = await websocket.receive_text()
            if raw_data == "ping":
                await websocket.send_text("pong")
                continue
            try:
                msg = fast_json.loads(raw_data)
            except Exception:
                await websocket.send_json({"type": "error", "message": "Invalid JSON format"})
                continue

            event_type = msg.get("type", "message")
            if event_type == "ui_state":
                cmd_id = str(msg.get("command_id") or "")
                state_snap = msg.get("state")
                if isinstance(state_snap, dict):
                    _latest_ui_state.clear()
                    _latest_ui_state.update(state_snap)
                if cmd_id and cmd_id in _pending_ui_acks:
                    fut = _pending_ui_acks.pop(cmd_id)
                    if not fut.done():
                        fut.set_result(dict(msg))
                continue

            if event_type == "authenticate":
                token = msg.get("token") or msg.get("api_key") or ""
                try:
                    ws_base_role = resolve_role(str(token), is_localhost=is_localhost)
                    ws_fp = SafeModeManager.principal_fingerprint(str(token))
                    role = SafeModeManager.resolve_effective_role(ws_base_role, ws_fp)
                    attach_ws_security_state(websocket, fingerprint=ws_fp, base_role=ws_base_role)
                    _active_chat_sessions[websocket] = (agent, ws_fp, ws_base_role)
                    agent.is_admin = role == Role.ADMIN
                    await websocket.send_json({"type": "authenticated", "role": role.value})
                except PermissionError:
                    await websocket.send_json({"type": "error", "message": "Invalid authentication token"})
                continue

            if event_type == "interrupt":
                if (ROLE_HIERARCHY.get(role, 0) if role is not None else 0) < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Forbidden: Interrupting the agent requires Operator or Admin role.",
                        }
                    )
                    continue
                interrupted = agent.interrupt("Turn interrupted by dashboard user.")
                if turn_task and not turn_task.done():
                    turn_task.cancel()
                await websocket.send_json(
                    {"type": "interrupted", "success": interrupted, "timestamp": datetime.now(timezone.utc).isoformat()}
                )
                continue

            if event_type in ("reset_session", "clear_session", "clear"):
                role = SafeModeManager.resolve_effective_role(ws_base_role, ws_fp)
                agent.is_admin = role == Role.ADMIN
                if (ROLE_HIERARCHY.get(role, 0) if role is not None else 0) < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Forbidden: Resetting chat session requires Operator or Admin role.",
                        }
                    )
                    continue
                if turn_task and not turn_task.done():
                    turn_task.cancel()
                deleted_count = await agent.reset(session_id=session_id)
                await websocket.send_json(
                    {
                        "type": "session_reset",
                        "session_id": session_id,
                        "deleted_messages": deleted_count,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
                continue

            if event_type == "approval_response":
                role = SafeModeManager.resolve_effective_role(ws_base_role, ws_fp)
                agent.is_admin = role == Role.ADMIN
                if (ROLE_HIERARCHY.get(role, 0) if role is not None else 0) < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Forbidden: Approving or denying actions requires Operator or Admin role.",
                        }
                    )
                    continue
                action_id = msg.get("action_id", "")
                decision = str(msg.get("decision", "")).lower()
                operator_tag = f"ws:{role.value if role else 'client'}"
                try:
                    from monika.domain.risk.approval_hub import ApprovalHub

                    if decision in ("allow_once", "allow_session"):
                        await ApprovalHub.get_instance().approve(action_id, operator=operator_tag)
                    elif decision in ("deny", "reject"):
                        await ApprovalHub.get_instance().reject(
                            action_id, operator=operator_tag, reason=str(msg.get("reason", ""))
                        )
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

                if decision == "allow_once":
                    ok, res_text = await agent.confirm_action(action_id)
                    status_lbl = "approved" if ok else "failed"
                    await websocket.send_json(
                        {
                            "type": "complete",
                            "text": res_text,
                            "action_id": action_id,
                            "status": status_lbl,
                        }
                    )
                    if ok:
                        await broadcast_live_event("approval_resolved", {"action_id": action_id, "status": "approved"})
                elif decision == "allow_session":
                    ok, res_text = await agent.approve_for_session(action_id)
                    status_lbl = "session_approved" if ok else "failed"
                    await websocket.send_json(
                        {
                            "type": "complete",
                            "text": res_text,
                            "action_id": action_id,
                            "status": status_lbl,
                        }
                    )
                    if ok:
                        await broadcast_live_event("approval_resolved", {"action_id": action_id, "status": "approved"})
                elif decision in ("deny", "reject"):
                    res_text = await agent.reject_action(action_id)
                    await websocket.send_json(
                        {"type": "complete", "text": res_text, "action_id": action_id, "status": "denied"}
                    )
                    await broadcast_live_event("approval_resolved", {"action_id": action_id, "status": "rejected"})
                else:
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": f"Unknown decision '{decision}'. Use allow_once, allow_session, or deny.",
                        }
                    )
                continue

            if event_type == "message":
                role = SafeModeManager.resolve_effective_role(ws_base_role, ws_fp)
                agent.is_admin = role == Role.ADMIN
                if (ROLE_HIERARCHY.get(role, 0) if role is not None else 0) < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Forbidden: Sending messages to the chat agent requires Operator or Admin role.",
                        }
                    )
                    continue
                if turn_task and not turn_task.done():
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Agent is currently busy processing another message. Please wait or interrupt.",
                        }
                    )
                    continue
                text = str(msg.get("text") or "").strip()
                raw_attachments = msg.get("attachments")
                attach_img_bytes: Optional[bytes] = None
                doc_blocks: list[str] = []
                if isinstance(raw_attachments, list) and raw_attachments:
                    from monika.application.analysis.tools.domain.document_parser import (
                        load_session_upload_attachments,
                    )

                    attach_img_bytes, doc_blocks = await asyncio.to_thread(
                        load_session_upload_attachments, session_id, raw_attachments
                    )
                if not text and attach_img_bytes is None and not doc_blocks:
                    continue
                model_pref = msg.get("model", "auto")
                processed_text = text or (
                    "Analyze the attached image accurately based on what it shows, and respond in the user's language."
                    if attach_img_bytes is not None
                    else ""
                )
                if processed_text and not processed_text.startswith("/"):
                    if model_pref in ("fast", "tier_lite"):
                        processed_text = f"/fast {processed_text}"
                    elif model_pref in ("deep_research", "research"):
                        processed_text = f"/research {processed_text}"
                    elif model_pref in ("medium", "tier_medium"):
                        processed_text = f"/medium {processed_text}"
                    elif model_pref in ("deep", "complex", "tier_deep"):
                        processed_text = f"/analyze {processed_text}"
                if doc_blocks:
                    doc_section = "\n\n".join(doc_blocks)
                    processed_text = f"{processed_text}\n\n{doc_section}".strip() if processed_text else doc_section
                tools_used.clear()
                turn_kwargs: dict[str, Any] = {}
                if attach_img_bytes is not None:
                    turn_kwargs["image_bytes"] = attach_img_bytes
                turn_task = asyncio.create_task(
                    _run_chat_turn_impl(websocket, agent, session_id, processed_text, tools_used, **turn_kwargs)
                )
    except WebSocketDisconnect:
        logger.info(f"[AgentChat WS] Disconnected {session_id}")
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.debug(f"[AgentChat WS] Session error: {e}")
    finally:
        _active_websockets.discard(websocket)
        _active_chat_sessions.pop(websocket, None)
        _active_chat_agents.discard(active_agent)
        if turn_task and not turn_task.done():
            turn_task.cancel()
            try:
                await turn_task
            except asyncio.CancelledError, Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
