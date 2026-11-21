# ==============================================================================
# File: gateway/acp_server.py
# ==============================================================================

"""
Agent Client Protocol (ACP) Server.
Hardened JSON-RPC 2.0 stdio server enabling modern IDEs (Zed, VS Code, Neovim, JetBrains)
to connect directly to Monika as a workspace-scoped agent.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
from pathlib import Path
import secrets
import sys
import threading
import time
from typing import Any, Callable, Dict, Optional

from monika.application.services.agent_runtime_service import AgentRuntimeFacade
from monika.core.streaming.session_keys import SessionSource, build_session_key
from monika.core.streaming.streaming_lease import StreamWriterLeaseCoordinator

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("TradingAgent.Gateway.ACPServer")

MAX_ACP_WORKERS = 4
MAX_AUTH_FAILURES = 5


class AcpServer:
    """Hardened JSON-RPC 2.0 stdio protocol server for editor integration."""

    def __init__(
        self,
        agent_runner: Optional[Callable[[str, str, Callable[..., Any]], Any]] = None,
        unified_loop: Optional[Any] = None,
        settings: Optional[Dict[str, Any]] = None,
        *,
        workspace_root: Optional[str | Path] = None,
        enable_permission_prompts: bool = True,
    ) -> None:
        self.agent_runner = agent_runner
        self.unified_loop = unified_loop
        self.settings: Dict[str, Any] = dict(settings) if isinstance(settings, dict) else {}
        self.enable_permission_prompts: bool = bool(enable_permission_prompts)
        self.is_authenticated: bool = False
        self.workspace_root: Path = Path(workspace_root or os.getcwd()).resolve()
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._stdout_lock = threading.Lock()
        self._executor: ThreadPoolExecutor = ThreadPoolExecutor(max_workers=MAX_ACP_WORKERS, thread_name_prefix="acp")
        self._stream_leases = StreamWriterLeaseCoordinator()
        self._active_turn_locks: Dict[str, threading.Event] = {}
        self._pending_client_requests: Dict[str, Dict[str, Any]] = {}
        self._next_request_id: int = 1
        self._auth_failures: int = 0
        self._auth_locked_until: float = 0.0

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _write_json_line(self, msg: Dict[str, Any]) -> None:
        payload = json.dumps(msg) + "\n"
        with self._stdout_lock:
            sys.stdout.write(payload)
            sys.stdout.flush()

    def send_response(self, request_id: Any, result: Any = None, error: Optional[Dict[str, Any]] = None) -> None:
        """Emits a formatted JSON-RPC response to stdout safely under _stdout_lock."""
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
        if error:
            msg["error"] = error
        else:
            msg["result"] = result
        self._write_json_line(msg)

    def send_notification(self, method: str, params: Any = None) -> None:
        """Emits an asynchronous JSON-RPC notification to stdout safely under _stdout_lock."""
        self._write_json_line({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def send_request(self, method: str, params: Any = None) -> str:
        """Emits an outbound JSON-RPC request to editor client and returns request id."""
        with self._lock:
            req_id = f"monika_req_{self._next_request_id}"
            self._next_request_id += 1
            self._pending_client_requests[req_id] = {
                "event": threading.Event(),
                "result": None,
                "error": None,
            }
        self._write_json_line({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})
        return req_id

    def _resolve_safe_cwd(self, raw_cwd: Optional[str]) -> Optional[Path]:
        if not raw_cwd:
            return self.workspace_root
        try:
            candidate = Path(raw_cwd).expanduser().resolve()
        except OSError:
            return None
        if not candidate.is_relative_to(self.workspace_root):
            return None
        return candidate

    def handle_message(self, raw_line: str) -> None:
        """Parses and dispatches a JSON-RPC message from editor."""
        line = raw_line.strip()
        if not line:
            return

        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            self.send_response(None, error={"code": -32700, "message": "Parse error: malformed JSON payload"})
            return

        if not isinstance(req, dict):
            self.send_response(None, error={"code": -32600, "message": "Invalid Request: expected JSON object"})
            return

        if "method" not in req and "id" in req and ("result" in req or "error" in req):
            self._handle_client_response(str(req["id"]), req.get("result"), req.get("error"))
            return

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}
        if not isinstance(params, dict):
            params = {}

        if not method:
            self.send_response(req_id, error={"code": -32600, "message": "Invalid Request: missing method"})
            return

        if method == "initialize":
            self._handle_initialize(req_id, params)
        elif method == "authenticate":
            self._handle_authenticate(req_id, params)
        elif method == "new_session":
            if not self.is_authenticated:
                self.send_response(req_id, error={"code": -32001, "message": "Unauthorized: authenticate first."})
                return
            self._handle_new_session(req_id, params)
        elif method == "load_session":
            if not self.is_authenticated:
                self.send_response(req_id, error={"code": -32001, "message": "Unauthorized: authenticate first."})
                return
            self._handle_load_session(req_id, params)
        elif method == "prompt":
            if not self.is_authenticated:
                self.send_response(req_id, error={"code": -32001, "message": "Unauthorized: authenticate first."})
                return
            self._handle_prompt(req_id, params)
        elif method in ("cancel", "session/cancel"):
            if not self.is_authenticated:
                self.send_response(req_id, error={"code": -32001, "message": "Unauthorized: authenticate first."})
                return
            self._handle_cancel(req_id, params)
        elif method == "permission_response":
            if not self.is_authenticated:
                self.send_response(req_id, error={"code": -32001, "message": "Unauthorized: authenticate first."})
                return
            self._handle_permission_response(req_id, params)
        else:
            self.send_response(req_id, error={"code": -32601, "message": f"Method '{method}' not found"})

    def _handle_authenticate(self, req_id: Any, params: Dict[str, Any]) -> None:
        now = time.monotonic()
        with self._lock:
            if now < self._auth_locked_until:
                wait_sec = max(1, int(self._auth_locked_until - now))
                self.send_response(
                    req_id,
                    result={"authenticated": False},
                    error={"code": -32002, "message": f"Too many authentication failures. Retry in {wait_sec}s."},
                )
                return

        expected_token = (os.getenv("DASHBOARD_API_KEY") or os.getenv("ACP_AUTH_TOKEN") or "").strip()
        provided = str(params.get("token") or params.get("api_key") or "").strip()
        is_auth = bool(expected_token and provided and secrets.compare_digest(provided, expected_token))

        with self._lock:
            if is_auth:
                self._auth_failures = 0
                self._auth_locked_until = 0.0
                self.is_authenticated = True
            else:
                self.is_authenticated = False
                self._auth_failures += 1
                if self._auth_failures >= MAX_AUTH_FAILURES:
                    over = self._auth_failures - MAX_AUTH_FAILURES
                    self._auth_locked_until = now + min(300.0, 10.0 * (2**over))

        self.send_response(req_id, result={"authenticated": is_auth})

    def _handle_initialize(self, req_id: Any, params: Dict[str, Any]) -> None:
        """Handles ACP handshake and capability negotiation."""
        result = {
            "protocol_version": "1.0.0",
            "agent": {
                "name": "Monika",
                "version": "1.0.0",
                "description": "Universal Autonomous AI Agent & Quantitative Trading Assistant",
            },
            "capabilities": {
                "streaming": True,
                "thinking": True,
                "cancellation": True,
                "permissions": True,
                "tools": True,
            },
        }
        self.send_response(req_id, result=result)

    def _handle_new_session(self, req_id: Any, params: Dict[str, Any]) -> None:
        """Initializes a new workspace-confined ACP session."""
        safe_cwd = self._resolve_safe_cwd(params.get("cwd"))
        if safe_cwd is None:
            self.send_response(
                req_id,
                error={
                    "code": -32602,
                    "message": f"Forbidden cwd: must stay inside workspace root '{self.workspace_root}'",
                },
            )
            return

        session_id = str(params.get("session_id") or f"acp_{os.urandom(4).hex()}")
        canonical_key = build_session_key(
            SessionSource(platform="acp", chat_id=session_id, chat_type="dm", user_id="ide_local")
        )
        with self._lock:
            self._sessions[session_id] = {
                "session_id": session_id,
                "session_key": canonical_key,
                "cwd": str(safe_cwd),
                "history": [],
            }
        self.send_response(req_id, result={"session_id": session_id, "cwd": str(safe_cwd)})

    def _handle_load_session(self, req_id: Any, params: Dict[str, Any]) -> None:
        """Restores an existing session state or workspace binding."""
        session_id = params.get("session_id")
        if not session_id:
            self.send_response(req_id, error={"code": -32602, "message": "Missing 'session_id' parameter"})
            return

        with self._lock:
            session = self._sessions.get(session_id)

        if not session:
            self.send_response(req_id, error={"code": -32602, "message": f"Session '{session_id}' not found"})
            return

        self.send_response(
            req_id,
            result={
                "session_id": session_id,
                "cwd": session.get("cwd", str(self.workspace_root)),
                "history_length": len(session.get("history", [])),
            },
        )

    def _handle_prompt(self, req_id: Any, params: Dict[str, Any]) -> None:
        """Processes a prompt turn inside the bounded worker pool."""
        session_id = str(params.get("session_id") or "default")
        prompt = str(params.get("prompt") or "")

        cancel_event = threading.Event()
        with self._lock:
            prev_cancel = self._active_turn_locks.get(session_id)
            if prev_cancel is not None:
                prev_cancel.set()
            self._active_turn_locks[session_id] = cancel_event

        self.send_response(req_id, result={"status": "processing", "session_id": session_id})
        self._executor.submit(self._run_prompt_worker, session_id, prompt, cancel_event)

    def _run_prompt_worker(self, session_id: str, prompt: str, cancel_event: Optional[threading.Event] = None) -> None:
        """Executes agent loop and streams output deltas to editor."""
        try:
            self.send_notification("turn_start", {"session_id": session_id})

            if cancel_event and cancel_event.is_set():
                self.send_notification("turn_complete", {"session_id": session_id, "status": "cancelled"})
                return

            if self.agent_runner:
                self.agent_runner(session_id, prompt, self.send_notification)
            elif self.unified_loop is not None:
                settings = dict(self.settings or getattr(self.unified_loop, "settings", {}) or {})
                with self._lock:
                    sess = self._sessions.setdefault(
                        session_id,
                        {"session_id": session_id, "cwd": str(self.workspace_root), "history": []},
                    )
                    sess_cwd = str(sess.get("cwd") or str(self.workspace_root))
                    prior_history = list(sess.get("history", []))

                emitted_deltas = False

                def _emit_delta(chunk: str) -> None:
                    nonlocal emitted_deltas
                    if chunk:
                        emitted_deltas = True
                        self.send_notification("text_delta", {"session_id": session_id, "delta": chunk})

                def _acp_approval_cb(action_type: str, _action_desc: str, details: Dict[str, Any]) -> bool:
                    if not self.enable_permission_prompts:
                        return False
                    t_name = str((details or {}).get("tool_name") or action_type)
                    raw_args = (details or {}).get("args")
                    t_args: Dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
                    return self.request_permission(
                        session_id=session_id,
                        tool_name=t_name,
                        tool_args=t_args,
                        risk_level=3,
                    )

                async def _leased_acp_turn() -> str:
                    async with self._stream_leases.acquire_lease(
                        f"acp:{session_id}",
                        owner="acp_server",
                        timeout_sec=10.0,
                        duration_sec=180.0,
                    ):
                        return await AgentRuntimeFacade.run_acp_turn(
                            unified_loop=self.unified_loop,
                            prompt=prompt,
                            workspace_cwd=sess_cwd,
                            prior_history=prior_history,
                            settings=settings,
                            plan_mode=bool(getattr(self, "plan_mode", False)),
                            enable_permission_prompts=self.enable_permission_prompts,
                            on_text_delta=_emit_delta,
                            approval_callback=_acp_approval_cb,
                            cancel_event=cancel_event,
                        )

                final_reply = asyncio.run(_leased_acp_turn())
                if not emitted_deltas:
                    self.send_notification("text_delta", {"session_id": session_id, "delta": final_reply})
                with self._lock:
                    sess = self._sessions.setdefault(
                        session_id,
                        {"session_id": session_id, "cwd": sess_cwd, "history": []},
                    )
                    updated_hist = list(sess.get("history", []))
                    updated_hist.append({"role": "user", "content": prompt})
                    if final_reply:
                        updated_hist.append({"role": "assistant", "content": final_reply})
                    sess["history"] = updated_hist[-40:]
            else:
                self.send_notification(
                    "text_delta",
                    {"session_id": session_id, "delta": f"Monika received: {prompt}"},
                )

            status = "cancelled" if (cancel_event and cancel_event.is_set()) else "completed"
            self.send_notification("turn_complete", {"session_id": session_id, "status": status})
        except Exception as exc:
            logger.error("[ACPServer] Error during prompt processing: %s", exc, exc_info=True)
            self.send_notification(
                "turn_complete",
                {"session_id": session_id, "status": "error", "error": "ACP prompt turn failed"},
            )
        finally:
            with self._lock:
                if self._active_turn_locks.get(session_id) is cancel_event:
                    self._active_turn_locks.pop(session_id, None)

    def _handle_cancel(self, req_id: Any, params: Dict[str, Any]) -> None:
        """Signals immediate turn interrupt."""
        session_id = str(params.get("session_id") or "default")
        logger.info("[ACPServer] Received cancellation request for session: %s", session_id)
        with self._lock:
            cancel_event = self._active_turn_locks.get(session_id)
            if cancel_event:
                cancel_event.set()
        self.send_response(req_id, result={"cancelled": True, "session_id": session_id})

    def _handle_client_response(self, req_id: str, result: Any, error: Optional[Dict[str, Any]]) -> None:
        """Processes response received from client for an outbound request."""
        with self._lock:
            pending = self._pending_client_requests.get(req_id)
        if pending:
            pending["result"] = result
            pending["error"] = error
            pending["event"].set()

    def _handle_permission_response(self, req_id: Any, params: Dict[str, Any]) -> None:
        """Resolves pending outbound permission_request future and wakes waiting worker."""
        perm_id = params.get("permission_id") or params.get("id") or req_id
        decision = params.get("decision", "deny")
        granted = decision in ("allow_once", "allow_session", True)
        if perm_id is not None:
            self._handle_client_response(str(perm_id), {"decision": decision, "granted": granted}, None)
        self.send_response(req_id, result={"status": "recorded", "permission_id": perm_id, "granted": granted})

    def request_permission(
        self,
        session_id: str,
        tool_name: str,
        tool_args: Dict[str, Any],
        risk_level: int = 2,
        timeout: float = 30.0,
    ) -> bool:
        """Sends interactive 'request_permission' request to client IDE/editor."""
        req_id = self.send_request(
            "request_permission",
            {
                "session_id": session_id,
                "tool_name": tool_name,
                "tool_args": tool_args,
                "risk_level": risk_level,
            },
        )
        with self._lock:
            pending = self._pending_client_requests.get(req_id)

        if not pending:
            return False

        signaled = pending["event"].wait(timeout=timeout)
        with self._lock:
            self._pending_client_requests.pop(req_id, None)

        if not signaled:
            logger.warning("[ACPServer] Permission request '%s' timed out after %ss.", req_id, timeout)
            return False

        if pending["error"]:
            logger.warning("[ACPServer] Permission request '%s' returned error: %s", req_id, pending["error"])
            return False

        res = pending["result"]
        if isinstance(res, dict):
            decision = res.get("decision")
            return decision in ("allow_once", "allow_session", True)
        return bool(res)

    def run_stdio_loop(self) -> None:
        """Main blocking stdio event loop reading from stdin."""
        logger.info("[ACPServer] Listening on stdin for JSON-RPC 2.0 messages (workspace=%s)...", self.workspace_root)
        try:
            for line in sys.stdin:
                self.handle_message(line)
        finally:
            self.shutdown()


def run_acp_stdio(*, workspace_root: Optional[str | Path] = None, require_auth: bool = False) -> int:
    """Entrypoint for `monika acp` stdio JSON-RPC 2.0 server."""
    from monika.core.config.settings import load_settings

    loaded_settings = load_settings()
    acp_loop = AgentRuntimeFacade.create_acp_default_loop(loaded_settings)
    server = AcpServer(
        unified_loop=acp_loop,
        settings=loaded_settings,
        workspace_root=workspace_root,
        enable_permission_prompts=True,
    )
    if not require_auth and not (os.getenv("ACP_AUTH_TOKEN") or os.getenv("DASHBOARD_API_KEY")):
        server.is_authenticated = True
    server.run_stdio_loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_acp_stdio())
