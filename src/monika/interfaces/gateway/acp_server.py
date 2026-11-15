# ==============================================================================
# File: gateway/acp_server.py
# ==============================================================================

"""
Agent Client Protocol (ACP) Server.
Standardized JSON-RPC 2.0 stdio server enabling modern IDEs (Zed, VS Code, Neovim, JetBrains)
to connect directly to Monika as an intelligent coding and analysis assistant.

Protocol Specifications:
  1. Stdio Isolation:
     All logging and diagnostic outputs are strictly redirected to stderr or file.
     stdout is reserved exclusively for uncorrupted JSON-RPC 2.0 messages.

  2. Supported RPC Methods:
     - initialize: Capabilities negotiation.
     - authenticate: Token verification.
     - new_session: Binds editor workspace cwd and initializes agent harness.
     - load_session: Restores conversation history.
     - prompt: Receives user message, runs agent loop, and streams deltas.
     - cancel: Triggers hard-interrupt on active turn.

  3. Interactive Permission Hooks:
     Sends 'request_permission' requests to editor UI (allow_once, allow_session, deny)
     prior to executing potentially hazardous tools (file overwrites, terminal commands).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from typing import Any, Callable, Dict, List, Optional

# Redirect root logging to stderr immediately to protect stdout wire
logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("TradingAgent.Gateway.ACPServer")


class AcpServer:
    """
    JSON-RPC stdio protocol server for editor integration.
    """

    def __init__(
        self,
        agent_runner: Optional[Callable[[str, str, Callable[..., Any]], Any]] = None,
        unified_loop: Optional[Any] = None,
        settings: Optional[Dict[str, Any]] = None,
    ):
        self.agent_runner = agent_runner
        self.unified_loop = unified_loop
        self.settings: Dict[str, Any] = dict(settings) if isinstance(settings, dict) else {}
        self.enable_permission_prompts: bool = False
        self.is_authenticated: bool = False
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._active_turn_locks: Dict[str, threading.Event] = {}
        self._pending_client_requests: Dict[str, Dict[str, Any]] = {}
        self._next_request_id: int = 1

    def send_response(self, request_id: Any, result: Any = None, error: Optional[Dict[str, Any]] = None) -> None:
        """Emits a formatted JSON-RPC response to stdout."""
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
        if error:
            msg["error"] = error
        else:
            msg["result"] = result

        payload = json.dumps(msg) + "\n"
        sys.stdout.write(payload)
        sys.stdout.flush()

    def send_notification(self, method: str, params: Any = None) -> None:
        """Emits an asynchronous JSON-RPC notification to stdout."""
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        payload = json.dumps(msg) + "\n"
        sys.stdout.write(payload)
        sys.stdout.flush()

    def send_request(self, method: str, params: Any = None) -> str:
        """Emits an outbound JSON-RPC request to editor client and returns request id."""
        with self._lock:
            req_id = f"monika_req_{self._next_request_id}"
            self._next_request_id += 1
            event = threading.Event()
            self._pending_client_requests[req_id] = {
                "event": event,
                "result": None,
                "error": None,
            }

        msg: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
        payload = json.dumps(msg) + "\n"
        sys.stdout.write(payload)
        sys.stdout.flush()
        return req_id

    def handle_message(self, raw_line: str) -> None:
        """Parses and dispatches a JSON-RPC message from editor."""
        line = raw_line.strip()
        if not line:
            return

        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            self.send_response(None, error={"code": -32700, "message": f"Parse error: {exc}"})
            return

        # Check if this is a response to an outbound request
        if "method" not in req and "id" in req and ("result" in req or "error" in req):
            self._handle_client_response(req["id"], req.get("result"), req.get("error"))
            return

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {})

        if not method:
            self.send_response(req_id, error={"code": -32600, "message": "Invalid Request: missing method"})
            return

        # Route methods
        if method == "initialize":
            self._handle_initialize(req_id, params)
        elif method == "authenticate":
            import os
            import secrets

            expected_token = os.getenv("DASHBOARD_API_KEY") or os.getenv("ACP_AUTH_TOKEN", "")
            provided = str(params.get("token") or params.get("api_key") or "")
            if expected_token:
                is_auth = secrets.compare_digest(provided, expected_token)
            else:
                is_auth = False
            self.is_authenticated = is_auth
            self.send_response(req_id, result={"authenticated": is_auth})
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
        elif method == "cancel":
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
        """Initializes a new session bound to editor workspace."""
        session_id = params.get("session_id") or f"acp_{os.urandom(4).hex()}"
        cwd = params.get("cwd") or os.getcwd()

        with self._lock:
            self._sessions[session_id] = {
                "session_id": session_id,
                "cwd": cwd,
                "history": [],
            }

        self.send_response(req_id, result={"session_id": session_id, "cwd": cwd})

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
                "cwd": session.get("cwd", os.getcwd()),
                "history_length": len(session.get("history", [])),
            },
        )

    def _handle_prompt(self, req_id: Any, params: Dict[str, Any]) -> None:
        """Processes a prompt turn in a background worker thread."""
        session_id = params.get("session_id", "default")
        prompt = params.get("prompt", "")

        cancel_event = threading.Event()
        with self._lock:
            self._active_turn_locks[session_id] = cancel_event

        # Acknowledge receipt of turn request
        self.send_response(req_id, result={"status": "processing", "session_id": session_id})

        # Run inference in separate thread
        worker = threading.Thread(
            target=self._run_prompt_worker,
            args=(session_id, prompt, cancel_event),
            daemon=True,
        )
        worker.start()

    def _run_prompt_worker(self, session_id: str, prompt: str, cancel_event: Optional[threading.Event] = None) -> None:
        """Executes agent loop and streams output deltas to editor."""
        try:
            # Emit turn start notification
            self.send_notification("turn_start", {"session_id": session_id})

            if cancel_event and cancel_event.is_set():
                self.send_notification("turn_complete", {"session_id": session_id, "status": "cancelled"})
                return

            if self.agent_runner:
                # Custom agent runner callback
                self.agent_runner(session_id, prompt, self.send_notification)
            elif self.unified_loop is not None:
                import asyncio
                from pathlib import Path

                from monika.application.agent.chat_tool_router import ChatToolRouter
                from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
                from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
                from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
                from monika.application.analysis.tools.unified_registry import unified_tool_registry
                from monika.core.security.tool_classification import is_broker_write_tool

                acp_role = "plan_architect" if getattr(self, "plan_mode", False) else "coding_agent"
                settings = dict(self.settings or getattr(self.unified_loop, "settings", {}) or {})
                with self._lock:
                    sess = self._sessions.setdefault(
                        session_id,
                        {"session_id": session_id, "cwd": os.getcwd(), "history": []},
                    )
                    sess_cwd = str(sess.get("cwd") or os.getcwd())
                    prior_history = list(sess.get("history", []))

                llm_client = getattr(self.unified_loop, "llm_client", None)
                if llm_client is None:
                    try:
                        from monika.infrastructure.providers.llm_factory import get_client_for_task

                        llm_client = get_client_for_task(acp_role, settings)
                    except Exception as cli_err:
                        logger.warning(f"[ACPServer] Failed to resolve LLM client for '{acp_role}': {cli_err}")

                session_executor = getattr(self.unified_loop, "tool_executor", None)
                if session_executor is None:

                    class _AcpRegistryExecutor:
                        """Workspace-scoped registry tool executor for ACP IDE sessions (no broker writes)."""

                        def __init__(self, cwd: str) -> None:
                            self._ctx = {"workspace_cwd": cwd, "allow_broker_write": False}

                        def get_tool_schema(self, tool_name: str) -> Optional[Dict[str, Any]]:
                            entry = unified_tool_registry.get_tool(tool_name)
                            return entry.get_openai_schema() if entry is not None else None

                        async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> str:
                            if is_broker_write_tool(tool_name):
                                return f"[BLOCKED] Broker-write tool '{tool_name}' is forbidden in ACP IDE sessions."
                            return await unified_tool_registry.dispatch(
                                tool_name,
                                arguments,
                                context=self._ctx,
                                session=session,
                            )

                    session_executor = _AcpRegistryExecutor(sess_cwd)

                if isinstance(self.unified_loop, UnifiedAgentLoop):
                    run_loop_target = UnifiedAgentLoop(
                        llm_client=llm_client,
                        tool_executor=session_executor,
                        fallback_client=getattr(self.unified_loop, "fallback_client", None),
                        max_tool_turns=int(getattr(self.unified_loop, "max_tool_turns", 5) or 5),
                        max_steps_per_turn=int(getattr(self.unified_loop, "max_steps_per_turn", 12) or 12),
                        per_turn_timeout_seconds=float(
                            getattr(self.unified_loop, "per_turn_timeout_seconds", 180.0) or 180.0
                        ),
                        settings=settings,
                        execution_service=getattr(self.unified_loop, "execution_service", None),
                        guardrail_controller=getattr(self.unified_loop, "guardrail_controller", None),
                        order_reconciler=getattr(self.unified_loop, "order_reconciler", None),
                        domain_profile="coding",
                        task_role=acp_role,
                    )
                else:
                    run_loop_target = self.unified_loop

                raw_model = getattr(llm_client, "model_name", None) or getattr(llm_client, "model", None)
                raw_prov = getattr(llm_client, "provider_name", None) or getattr(llm_client, "provider", None)
                model_str = raw_model if isinstance(raw_model, str) else ""
                prov_str = raw_prov if isinstance(raw_prov, str) else ""
                compiled = compile_four_block_prompt(
                    task_role=acp_role,
                    domain_profile="coding",
                    task_prompt=prompt,
                    extra_volatile=[f"Workspace CWD: {sess_cwd}"],
                    settings=settings,
                    model_name=model_str,
                    provider_name=prov_str,
                    include_skills_index=True,
                    include_workspace_instructions=True,
                    workspace_cwd=Path(sess_cwd),
                )
                acp_tools = list(
                    ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS)).route_tools_for_query(
                        prompt,
                        domain="coding",
                        model_name=model_str or None,
                        provider_name=prov_str or None,
                    )
                )[:16]

                messages_payload = compiled.apply_to_messages(prior_history, task_text=prompt)

                emitted_deltas = False

                def _emit_delta(chunk: str) -> None:
                    nonlocal emitted_deltas
                    if chunk:
                        emitted_deltas = True
                        self.send_notification("text_delta", {"session_id": session_id, "delta": chunk})

                def _acp_approval_cb(action_type: str, action_desc: str, details: Dict[str, Any]) -> bool:
                    if not getattr(self, "enable_permission_prompts", False):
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

                run_kwargs: Dict[str, Any] = {
                    "session": None,
                    "system_prompt": compiled.system_prompt,
                    "messages": messages_payload,
                    "tools": acp_tools,
                    "stage_name": "acp_ide",
                    "guard_context": {
                        "allow_broker_write": False,
                        "interactive_chat": True,
                        "task_role": acp_role,
                        "domain_profile": "coding",
                        "is_plan_mode": bool(acp_role == "plan_architect"),
                        "plan_mode": bool(acp_role == "plan_architect"),
                        "workspace_cwd": sess_cwd,
                    },
                    "on_text_delta": _emit_delta,
                    "cancel_event": cancel_event,
                }
                if getattr(self, "enable_permission_prompts", False):
                    run_kwargs["require_approval"] = True
                    run_kwargs["approval_callback"] = _acp_approval_cb

                try:
                    asyncio.get_running_loop()
                    has_running_loop = True
                except RuntimeError:
                    has_running_loop = False

                if has_running_loop:
                    import concurrent.futures

                    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as _acp_pool:
                        res = _acp_pool.submit(asyncio.run, run_loop_target.run_loop(**run_kwargs)).result()
                else:
                    res = asyncio.run(run_loop_target.run_loop(**run_kwargs))
                final_reply = str(getattr(res, "final_text", "") or "")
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
                # Fallback simulated response
                self.send_notification(
                    "text_delta",
                    {"session_id": session_id, "delta": f"Monika received: {prompt}"},
                )

            # Emit turn complete notification
            status = "cancelled" if (cancel_event and cancel_event.is_set()) else "completed"
            self.send_notification("turn_complete", {"session_id": session_id, "status": status})
        except Exception as exc:
            logger.error(f"[ACPServer] Error during prompt processing: {exc}", exc_info=True)
            self.send_notification(
                "turn_complete",
                {"session_id": session_id, "status": "error", "error": str(exc)},
            )
        finally:
            with self._lock:
                self._active_turn_locks.pop(session_id, None)

    def _handle_cancel(self, req_id: Any, params: Dict[str, Any]) -> None:
        """Signals immediate turn interrupt."""
        session_id = params.get("session_id", "default")
        logger.info(f"[ACPServer] Received cancellation request for session: {session_id}")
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
        """Handles explicit permission confirmation sent by client UI."""
        perm_id = params.get("permission_id") or params.get("id") or req_id
        decision = params.get("decision", "deny")  # allow_once, allow_session, deny
        granted = decision in ("allow_once", "allow_session", True)
        self.send_response(req_id, result={"status": "recorded", "granted": granted})

    def request_permission(
        self,
        session_id: str,
        tool_name: str,
        tool_args: Dict[str, Any],
        risk_level: int = 2,
        timeout: float = 30.0,
    ) -> bool:
        """
        Sends interactive 'request_permission' request to client IDE/editor.
        Blocks until client responds or timeout expires.
        """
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
            logger.warning(f"[ACPServer] Permission request '{req_id}' timed out after {timeout}s.")
            return False

        if pending["error"]:
            logger.warning(f"[ACPServer] Permission request '{req_id}' returned error: {pending['error']}")
            return False

        res = pending["result"]
        if isinstance(res, dict):
            decision = res.get("decision")
            return decision in ("allow_once", "allow_session", True)
        return bool(res)

    def run_stdio_loop(self) -> None:
        """Main blocking stdio event loop reading from stdin."""
        self.enable_permission_prompts = True
        logger.info("[ACPServer] Listening on stdin for JSON-RPC 2.0 messages...")
        for line in sys.stdin:
            self.handle_message(line)


if __name__ == "__main__":
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
    from monika.core.config.settings import load_settings

    loaded_settings = load_settings()
    acp_loop = UnifiedAgentLoop(
        llm_client=None,
        settings=loaded_settings,
        domain_profile="coding",
        task_role="coding_agent",
        guard_context={"allow_broker_write": False, "domain_profile": "coding"},
    )
    server = AcpServer(unified_loop=acp_loop, settings=loaded_settings)
    server.run_stdio_loop()
