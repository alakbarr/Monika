"""
Artifact Persistence & Filtered WebSocket Approval Helpers for CLI Chat Session.
"""

from __future__ import annotations

import asyncio
import os
import time
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, Tuple


def save_local_agent_artifacts(local_agent: Any, renderer: Any) -> None:
    """Persist pending charts and files returned by local ChatAgent inside sandboxed DATA_DIR."""
    from monika.core import paths as core_paths

    if hasattr(local_agent, "pop_pending_charts"):
        out_dir = (core_paths.get_data_dir() / "charts").resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        for chart in local_agent.pop_pending_charts():
            if isinstance(chart, dict):
                raw_name = str(chart.get("filename") or f"chart_{int(time.time())}.png")
                raw_bytes = chart.get("data", b"")
                caption = str(chart.get("caption", ""))
            else:
                raw_name = f"chart_{int(time.time())}.png"
                raw_bytes = chart.getvalue() if hasattr(chart, "getvalue") else bytes(chart)
                caption = ""
            safe_name = Path(os.path.basename(raw_name)).name or f"chart_{int(time.time())}.png"
            out_path = (out_dir / safe_name).resolve()
            if out_path.is_relative_to(out_dir):
                out_path.write_bytes(raw_bytes)
                renderer.render_notice(f"Chart saved: {out_path} ({caption})", level="info")

    if hasattr(local_agent, "pop_pending_files"):
        out_dir = (core_paths.get_data_dir() / "exports").resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        for item in local_agent.pop_pending_files():
            if isinstance(item, dict):
                raw_name = str(item.get("filename") or f"export_{int(time.time())}.bin")
                raw_bytes = item.get("data", b"")
            elif isinstance(item, (tuple, list)) and len(item) == 2:
                raw_name = str(item[0] or f"export_{int(time.time())}.bin")
                raw_buf = item[1]
                if hasattr(raw_buf, "getvalue"):
                    raw_bytes = raw_buf.getvalue()
                elif isinstance(raw_buf, (bytes, bytearray)):
                    raw_bytes = bytes(raw_buf)
                else:
                    raw_bytes = str(raw_buf).encode("utf-8")
            else:
                raw_name = f"export_{int(time.time())}.bin"
                if isinstance(item, BytesIO):
                    raw_bytes = item.getvalue()
                elif isinstance(item, (bytes, bytearray)):
                    raw_bytes = bytes(item)
                else:
                    raw_bytes = b""
            safe_name = Path(os.path.basename(raw_name)).name or f"export_{int(time.time())}.bin"
            out_path = (out_dir / safe_name).resolve()
            if out_path.is_relative_to(out_dir):
                out_path.write_bytes(raw_bytes)
                renderer.render_notice(f"File saved: {out_path}", level="info")


def format_pending_action_card(pending: Any) -> Dict[str, Any]:
    """Normalize PendingAction attributes into renderer card dictionary."""
    p_params = getattr(pending, "params", None)
    if not isinstance(p_params, dict):
        p_params = {}
    action_id = getattr(pending, "action_id", None) or getattr(pending, "id", None) or "local_act"
    return {
        "id": action_id,
        "action_id": action_id,
        "action_type": getattr(pending, "action_type", "trade_action"),
        "description": getattr(pending, "description", "Proposed execution action"),
        "params": p_params,
        "symbol": p_params.get("symbol", getattr(pending, "symbol", "N/A")),
        "direction": p_params.get("direction", getattr(pending, "direction", "N/A")),
        "volume": p_params.get("volume", p_params.get("lots", getattr(pending, "volume", "N/A"))),
        "sl": p_params.get("sl", p_params.get("stop_loss", getattr(pending, "sl", "N/A"))),
        "tp": p_params.get("tp", p_params.get("take_profit", getattr(pending, "tp", "N/A"))),
    }


async def receive_filtered_approval_reply(
    ws: Any,
    *,
    action_id: str,
    timeout_s: float = 5.0,
) -> Dict[str, Any]:
    """Receive WS frames until an approval reply/error/complete arrives (ignoring heartbeats)."""
    deadline = time.monotonic() + timeout_s
    while True:
        remaining = max(0.05, deadline - time.monotonic())
        msg = await asyncio.wait_for(ws.receive_json(), timeout=remaining)
        if not isinstance(msg, dict):
            continue
        msg_type = str(msg.get("type") or "").lower()
        msg_action_id = str(msg.get("action_id") or msg.get("id") or "")
        if msg_type in ("heartbeat", "ping", "pong", "connection_established"):
            continue
        if msg_action_id and action_id and msg_action_id != action_id and msg_type not in ("complete", "error"):
            continue
        return msg


async def submit_approval_decision(session: Any, payload: Dict[str, Any], is_ws_alive_fn: Any) -> None:
    """Submit HITL approval decision to daemon WebSocket or local ChatAgent."""
    action_id = str(payload.get("action_id", ""))
    decision = str(payload.get("decision", "deny"))

    if session.ws is not None and is_ws_alive_fn(session.ws):
        try:
            await session.ws.send_json(payload)
            msg = await receive_filtered_approval_reply(session.ws, action_id=action_id, timeout_s=5.0)
            reply = str(msg.get("text") or msg.get("message") or f"Action {decision} processed.")
            session.renderer.render_notice(reply, level="success" if "allow" in decision else "info")
        except Exception as e:
            session.renderer.render_notice(f"Failed to submit decision via WebSocket: {e}", level="error")
    else:
        session._ensure_local_agent()
        if not session.local_agent:
            session.renderer.render_notice("Local agent unavailable to process approval.", level="error")
            return

        try:
            if decision == "allow_once":
                _ok, res = await session.local_agent.confirm_action(action_id)
            elif decision == "allow_session":
                _ok, res = await session.local_agent.approve_for_session(action_id)
            else:
                res = await session.local_agent.reject_action(action_id)
            session.renderer.render_notice(res, level="success" if "allow" in decision else "info")
        except Exception as e:
            session.renderer.render_notice(f"Error executing approval decision: {e}", level="error")

    session.pending_action_id = None


async def reset_ws_chat_session(
    ws: Any,
    *,
    timeout_s: float = 5.0,
) -> Tuple[bool, int, str]:
    """Send reset_session over WebSocket and await session_reset or error frame."""
    try:
        await ws.send_json({"type": "reset_session"})
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = max(0.05, deadline - time.monotonic())
            msg = await asyncio.wait_for(ws.receive_json(), timeout=remaining)
            if not isinstance(msg, dict):
                continue
            msg_type = str(msg.get("type") or "").lower()
            if msg_type in ("heartbeat", "ping", "pong", "connection_established"):
                continue
            if msg_type == "session_reset":
                return True, int(msg.get("deleted_messages", 0) or 0), ""
            if msg_type == "error":
                return False, 0, str(msg.get("message") or "WebSocket reset failed")
    except Exception as err:
        return False, 0, str(err)
