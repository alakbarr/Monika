# ==============================================================================
# Package: monika.infrastructure.auth
# File: acp_server.py
# ==============================================================================

"""
Hardened Local OpenAI-Compatible HTTP -> Official Antigravity ACP Bridge.
"""

from __future__ import annotations

import atexit
import collections
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import select
import socket
import subprocess
import time
from typing import Any
import uuid

from monika.infrastructure.auth.acp_pool import ProfileWorkerPool
from monika.infrastructure.auth.acp_protocol import (
    ACP_CLIENT_NAME,
    ACP_CLIENT_VERSION,
    ACPTurnResult,
    BRIDGE_PROTOCOL_VERSION,
    BRIDGE_VERSION_HEADER,
    BUSY_WAIT_SEC,
    BridgeState,
    BridgeUpstreamError,
    DEFAULT_TIMEOUT_SEC,
    MAX_BODY_BYTES,
    MAX_CONCURRENT_SESSIONS,
    MAX_QUEUE_DEPTH,
    MAX_REQUESTS_PER_HOUR,
    MAX_WORKER_REQUESTS,
    MIN_SPACING_SEC,
    PORT,
    PROFILE_HEADER,
    SPACING_JITTER_SEC,
    _convert_messages_to_acp_prompt,
    _extract_model_family,
    _extract_tool_calls,
    _is_quota_banner_text,
    _kill_process_tree,
    _normalize_usage,
    _parse_reset_seconds,
    _select_deny_option,
    _write_pid_file,
    build_clean_agy_env,
    cleanup_ephemeral_session_artifacts,
    ensure_isolated_gemini_dir,
    ensure_isolated_sandbox_dir,
    find_agy_binary,
    get_antigravity_gemini_dir,
    get_antigravity_sandbox_dir,
    resolve_model_with_effort,
    write_bridge_token,
)
from monika.infrastructure.auth.acp_worker import AntigravityACPWorker
from monika.infrastructure.auth.antigravity_bridge import (
    get_antigravity_run_dir,
    safe_unlink_private_file,
)

logger = logging.getLogger("monika.antigravity_bridge")

_BRIDGE_AUTH_TOKEN: str | None = None
_SERVER_START_TIME = time.monotonic()

_POOL = ProfileWorkerPool(load_from_settings=False)
_STATE = _POOL.default_runtime().state
_WORKER = _POOL.default_runtime().worker


def _apply_model_cooldown(model_family: str | None, retry_after: int | None, state: BridgeState | None = None) -> int:
    target_state = state or _STATE
    duration = max(15, min(int(retry_after or 120), 1800))
    until = time.monotonic() + duration
    with target_state.state_lock:
        if model_family:
            target_state.model_cooldowns[model_family] = max(target_state.model_cooldowns.get(model_family, 0.0), until)
        else:
            target_state.global_cooldown_until = max(target_state.global_cooldown_until, until)
    return duration


class AntigravityBridgeHandler(BaseHTTPRequestHandler):
    """Thread-safe OpenAI-compatible HTTP handler backed by persistent `AntigravityACPWorker`."""

    protocol_version = "HTTP/1.1"
    server_version = f"MonikaAntigravityACPBridge/{BRIDGE_PROTOCOL_VERSION}"

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug(format, *args)

    def _send_json(
        self,
        status_code: int,
        payload: dict[str, Any],
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.send_header(BRIDGE_VERSION_HEADER, BRIDGE_PROTOCOL_VERSION)
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            self.end_headers()
            self.wfile.write(encoded)
            self.wfile.flush()
        except BrokenPipeError, ConnectionResetError, OSError:
            logging.getLogger("monika.suppressed").debug("suppressed")

    def _send_error_json(
        self,
        status_code: int,
        message: str,
        code: str = "antigravity_bridge_error",
        retry_after: int | None = None,
    ) -> None:
        headers: dict[str, str] = {}
        if retry_after is not None:
            headers["Retry-After"] = str(max(1, int(retry_after)))
        self._send_json(
            status_code,
            {
                "error": {
                    "message": message,
                    "type": "api_error"
                    if status_code >= 500
                    else "rate_limit_error"
                    if status_code == 429
                    else "invalid_request_error",
                    "code": code,
                }
            },
            extra_headers=headers or None,
        )

    def _drain_request_body(self) -> None:
        try:
            raw_len = self.headers.get("Content-Length")
            if raw_len is not None:
                length = int(raw_len)
                if 0 < length <= MAX_BODY_BYTES:
                    self.rfile.read(length)
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    def _check_bearer_auth(self) -> bool:
        expected = _BRIDGE_AUTH_TOKEN
        if not expected:
            return True
        auth_header = self.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            self._drain_request_body()
            self._send_error_json(
                401,
                "401 unauthorized: Missing or malformed Antigravity bridge bearer token",
                code="invalid_bridge_token",
            )
            return False
        provided = auth_header[7:].strip()
        if not hmac.compare_digest(provided, expected):
            self._drain_request_body()
            self._send_error_json(
                401,
                "401 unauthorized: Invalid Antigravity bridge bearer token",
                code="invalid_bridge_token",
            )
            return False
        return True

    def _read_json_body(self) -> dict[str, Any] | None:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._send_error_json(411, "400 bad request: Content-Length header required", code="missing_content_length")
            return None
        try:
            length = int(raw_len)
        except ValueError:
            self._send_error_json(400, "400 bad request: Invalid Content-Length header", code="invalid_content_length")
            return None
        if length <= 0 or length > MAX_BODY_BYTES:
            code = 413 if length > MAX_BODY_BYTES else 400
            self._send_error_json(code, f"Request body length out of bounds: {length}", code="invalid_body_length")
            return None

        raw_bytes = self.rfile.read(length)
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_error_json(400, f"400 bad request: Invalid JSON payload: {exc}", code="invalid_json")
            return None
        if not isinstance(parsed, dict):
            self._send_error_json(400, "400 bad request: JSON body must be an object", code="invalid_json")
            return None
        return parsed

    def _is_client_disconnected(self) -> bool:
        conn = getattr(self, "connection", None)
        if conn is None:
            return False
        try:
            readable, _, _ = select.select([conn], [], [], 0.0)
            if readable:
                peek = conn.recv(1, getattr(socket, "MSG_PEEK", 2))
                if not peek:
                    return True
        except OSError, ValueError:
            return True
        return False

    def _resolve_request_target(self, raw_profile: str | None = None) -> tuple[BridgeState, AntigravityACPWorker]:
        header_val = raw_profile if raw_profile is not None else self.headers.get(PROFILE_HEADER)
        if header_val is None or not str(header_val).strip():
            return _STATE, _WORKER
        rt = _POOL.get_runtime(header_val)
        if rt.profile_id == "default":
            return _STATE, _WORKER
        return rt.state, rt.worker

    def _health_payload(self) -> dict[str, Any]:
        agy_fallback = str(find_agy_binary()) if find_agy_binary() else None
        return _POOL.health_payload(
            _SERVER_START_TIME,
            agy_fallback,
            default_state_override=_STATE,
            default_worker_override=_WORKER,
        )

    def do_GET(self) -> None:
        raw_path, _, query_str = self.path.partition("?")
        path = raw_path.rstrip("/") or "/"
        if path in ("/health", "/v1/health"):
            self._send_json(200, self._health_payload())
            return
        if path in ("/models", "/v1/models"):
            from urllib.parse import parse_qs

            _POOL.refresh_from_catalog(default_state=_STATE)
            q_prof = (parse_qs(query_str).get("profile") or [None])[0]
            try:
                target_state, _ = self._resolve_request_target(q_prof)
            except BridgeUpstreamError as exc:
                self._send_error_json(exc.http_status, exc.message, retry_after=exc.retry_after)
                return
            with target_state.state_lock:
                model_ids = list(target_state.available_models)
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": mid,
                            "object": "model",
                            "created": 1735689600,
                            "owned_by": "google-antigravity",
                        }
                        for mid in model_ids
                    ],
                },
            )
            return
        self._send_error_json(404, f"Unknown GET endpoint: {self.path}", code="not_found")

    def do_POST(self) -> None:
        raw_path, _, query_str = self.path.partition("?")
        path = raw_path.rstrip("/") or "/"
        if path == "/v1/auth/verify":
            if not self._check_bearer_auth():
                return
            from urllib.parse import parse_qs

            _POOL.refresh_from_catalog(default_state=_STATE)
            q_prof = (parse_qs(query_str).get("profile") or [None])[0]
            if q_prof is None and self.headers.get("Content-Length"):
                body_opt = self._read_json_body()
                if body_opt is None:
                    return
                q_prof = str(body_opt.get("profile") or "").strip() or None
            try:
                _, target_worker = self._resolve_request_target(q_prof)
                res = target_worker.probe_auth_session()
                self._send_json(200, {**self._health_payload(), **res})
            except BridgeUpstreamError as exc:
                self._send_error_json(exc.http_status, exc.message, retry_after=exc.retry_after)
            return

        if path == "/v1/admin/reload":
            if not self._check_bearer_auth():
                return
            self._drain_request_body()
            info = _POOL.refresh_from_catalog(force=True, default_state=_STATE)
            self._send_json(200, info)
            return

        if path not in ("/chat/completions", "/v1/chat/completions"):
            self._send_error_json(404, f"Unknown POST endpoint: {self.path}", code="not_found")
            return

        if not self._check_bearer_auth():
            return

        try:
            target_state, target_worker = self._resolve_request_target()
        except BridgeUpstreamError as exc:
            self._drain_request_body()
            self._send_error_json(exc.http_status, exc.message, retry_after=exc.retry_after)
            return

        body = self._read_json_body()
        if body is None:
            return

        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            self._send_error_json(400, "400 bad request: `messages` must be a non-empty list", code="invalid_messages")
            return

        requested_model = str(body.get("model") or "gemini-3.8-flash")
        resolved_model, _ = resolve_model_with_effort(requested_model, body)
        model_family = _extract_model_family(resolved_model)
        stream = bool(body.get("stream", False))
        tools = body.get("tools") if isinstance(body.get("tools"), list) else None
        tool_choice = body.get("tool_choice")
        tools_active = bool(tools) and str(tool_choice or "").strip().lower() != "none"
        response_format = body.get("response_format")

        if not target_state.admission_sem.acquire(blocking=False):
            self._send_error_json(
                429,
                "antigravity_bridge_busy: Antigravity bridge queue saturated",
                code="antigravity_bridge_busy",
                retry_after=5,
            )
            return

        wait_budget = self._resolve_wait_budget()
        try:
            if not self._acquire_execution_slot(wait_budget, state=target_state):
                return
            try:
                wait_for = self._reserve_execution_window(model_family, state=target_state)
                if wait_for is None:
                    return
                if wait_for > 0:
                    time.sleep(wait_for)

                prompt_blocks = _convert_messages_to_acp_prompt(
                    messages=messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    response_format=response_format,
                )
                if stream and not tools_active:
                    self._execute_streaming_turn(
                        resolved_model, model_family, prompt_blocks, state=target_state, worker=target_worker
                    )
                else:
                    self._execute_buffered_turn(
                        resolved_model,
                        model_family,
                        prompt_blocks,
                        stream=stream,
                        tools_active=tools_active,
                        state=target_state,
                        worker=target_worker,
                    )
            finally:
                target_state.execution_sem.release()
        finally:
            target_state.admission_sem.release()

    def _resolve_wait_budget(self) -> float:
        wait_budget = BUSY_WAIT_SEC
        raw_hdr_wait = self.headers.get("X-Monika-Busy-Wait-Sec")
        if raw_hdr_wait:
            try:
                parsed_wait = float(raw_hdr_wait.strip())
                if 0.5 <= parsed_wait <= BUSY_WAIT_SEC:
                    wait_budget = parsed_wait
            except ValueError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        return wait_budget

    def _acquire_execution_slot(self, wait_budget: float, state: BridgeState | None = None) -> bool:
        target_state = state or _STATE
        deadline = time.monotonic() + wait_budget
        while True:
            if self._is_client_disconnected():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if target_state.execution_sem.acquire(timeout=min(0.25, remaining)):
                if self._is_client_disconnected():
                    target_state.execution_sem.release()
                    return False
                return True
        self._send_error_json(
            429,
            "antigravity_bridge_busy: Antigravity bridge busy serving another role",
            code="antigravity_bridge_busy",
            retry_after=5,
        )
        return False

    def _reserve_execution_window(self, model_family: str, state: BridgeState | None = None) -> float | None:
        import random

        target_state = state or _STATE
        now = time.monotonic()
        with target_state.state_lock:
            if target_state.auth_halted:
                self._send_error_json(
                    403,
                    "403 permission denied: Antigravity model_entitlement halted",
                    code="antigravity_auth_halted",
                )
                return None

            model_cd = target_state.model_cooldowns.get(model_family, 0.0)
            if now < model_cd:
                rem = max(1, int(model_cd - now))
                self._send_error_json(
                    429,
                    "429 rate limit: Antigravity model cooldown active",
                    code="antigravity_model_cooldown",
                    retry_after=rem,
                )
                return None

            if now < target_state.global_cooldown_until:
                rem = max(1, int(target_state.global_cooldown_until - now))
                self._send_error_json(
                    429,
                    "429 model rate limit: Antigravity bridge global cooldown active",
                    code="antigravity_global_cooldown",
                    retry_after=rem,
                )
                return None

            if MAX_REQUESTS_PER_HOUR > 0:
                fam_q = target_state.family_hourly_timestamps.setdefault(model_family, collections.deque())
                cutoff = now - 3600.0
                while fam_q and fam_q[0] <= cutoff:
                    fam_q.popleft()
                if len(fam_q) >= MAX_REQUESTS_PER_HOUR:
                    rem = max(1, int(3600.0 - (now - fam_q[0])))
                    self._send_error_json(
                        429,
                        f"429 model rate limit: Antigravity hourly soft-quota budget reached for {model_family}",
                        code="antigravity_soft_budget_exceeded",
                        retry_after=rem,
                    )
                    return None
                fam_q.append(now)

            wait_for = 0.0
            if MIN_SPACING_SEC > 0:
                jitter = random.uniform(0.0, SPACING_JITTER_SEC) if SPACING_JITTER_SEC > 0 else 0.0
                target_start = max(now, target_state.next_start_mono)
                wait_for = target_start - now
                target_state.next_start_mono = target_start + MIN_SPACING_SEC + jitter
            return wait_for

    def _write_sse_event(self, payload: dict[str, Any] | str) -> None:
        line = (
            f"data: {payload}\n\n"
            if isinstance(payload, str)
            else f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        )
        self.wfile.write(line.encode("utf-8"))
        self.wfile.flush()

    def _begin_sse_headers(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header(BRIDGE_VERSION_HEADER, BRIDGE_PROTOCOL_VERSION)
        self.end_headers()

    def _execute_streaming_turn(
        self,
        resolved_model: str,
        model_family: str,
        prompt_blocks: list[dict[str, Any]],
        *,
        state: BridgeState | None = None,
        worker: AntigravityACPWorker | None = None,
    ) -> None:
        target_state = state or _STATE
        target_worker = worker or _WORKER
        chunk_id = f"chatcmpl-{uuid.uuid4().hex[:20]}"
        created = int(time.time())
        headers_sent = False
        pending_prefix_chunks: list[tuple[str, str]] = []
        sent_role = False

        def flush_chunk(kind: str, txt: str) -> None:
            nonlocal headers_sent, sent_role
            if not headers_sent:
                self._begin_sse_headers()
                headers_sent = True
            delta: dict[str, Any] = {}
            if not sent_role:
                delta["role"] = "assistant"
                sent_role = True
            if kind == "reasoning":
                delta["reasoning_content"] = txt
            else:
                delta["content"] = txt
            self._write_sse_event(
                {
                    "id": chunk_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": resolved_model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                }
            )

        def on_chunk(kind: str, txt: str) -> None:
            nonlocal pending_prefix_chunks
            if not headers_sent:
                pending_prefix_chunks.append((kind, txt))
                combined = "".join(t for k, t in pending_prefix_chunks if k == "content")
                lower = combined.strip().lower()
                if "⚠" in combined or (
                    lower
                    and len(lower) < 32
                    and (lower.startswith("individual") or "individual quota".startswith(lower))
                ):
                    return
                if (kind == "content" and len(combined) > 0 and not combined.lstrip().startswith("⚠")) or (
                    kind == "reasoning" and len(txt.strip()) > 0
                ):
                    buffered = pending_prefix_chunks
                    pending_prefix_chunks = []
                    for bk, bt in buffered:
                        flush_chunk(bk, bt)
            else:
                flush_chunk(kind, txt)

        try:
            turn = target_worker.run_turn(
                model_id=resolved_model,
                prompt_blocks=prompt_blocks,
                timeout_sec=float(DEFAULT_TIMEOUT_SEC),
                disconnect_check=self._is_client_disconnected,
                on_chunk=on_chunk,
            )
        except BridgeUpstreamError as exc:
            if exc.http_status == 429 and "antigravity_bridge_busy" not in exc.message:
                _apply_model_cooldown(exc.model_family or model_family, exc.retry_after, state=target_state)
            if not headers_sent:
                if exc.http_status != 499:
                    self._send_error_json(exc.http_status, exc.message, retry_after=exc.retry_after)
                return
            try:
                self._write_sse_event({"error": {"message": exc.message, "code": exc.http_status}})
                self._write_sse_event("[DONE]")
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")
            return

        if not headers_sent:
            buffered = pending_prefix_chunks
            pending_prefix_chunks = []
            for bk, bt in buffered:
                flush_chunk(bk, bt)
            if not headers_sent:
                flush_chunk("content", turn.text)

        try:
            self._write_sse_event(
                {
                    "id": chunk_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": resolved_model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": turn.usage,
                }
            )
            self._write_sse_event("[DONE]")
        except BrokenPipeError, ConnectionResetError, OSError:
            logging.getLogger("monika.suppressed").debug("suppressed")

    def _execute_buffered_turn(
        self,
        resolved_model: str,
        model_family: str,
        prompt_blocks: list[dict[str, Any]],
        *,
        stream: bool,
        tools_active: bool,
        state: BridgeState | None = None,
        worker: AntigravityACPWorker | None = None,
    ) -> None:
        target_state = state or _STATE
        target_worker = worker or _WORKER
        try:
            turn = target_worker.run_turn(
                model_id=resolved_model,
                prompt_blocks=prompt_blocks,
                timeout_sec=float(DEFAULT_TIMEOUT_SEC),
                disconnect_check=self._is_client_disconnected,
            )
        except BridgeUpstreamError as exc:
            if exc.http_status == 429 and "antigravity_bridge_busy" not in exc.message:
                _apply_model_cooldown(exc.model_family or model_family, exc.retry_after, state=target_state)
            if exc.http_status != 499:
                self._send_error_json(exc.http_status, exc.message, retry_after=exc.retry_after)
            return

        tool_calls: list[dict[str, Any]] = []
        clean_text = turn.text
        if tools_active:
            tool_calls, clean_text = _extract_tool_calls(turn.text)

        finish_reason = "tool_calls" if tool_calls else "stop"
        chunk_id = f"chatcmpl-{uuid.uuid4().hex[:20]}"
        created = int(time.time())

        if stream:
            try:
                self._begin_sse_headers()
                delta: dict[str, Any] = {"role": "assistant"}
                if turn.reasoning:
                    delta["reasoning_content"] = turn.reasoning
                if clean_text:
                    delta["content"] = clean_text
                if tool_calls:
                    delta["tool_calls"] = [{"index": idx, **tc} for idx, tc in enumerate(tool_calls)]
                self._write_sse_event(
                    {
                        "id": chunk_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": resolved_model,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                    }
                )
                self._write_sse_event(
                    {
                        "id": chunk_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": resolved_model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
                        "usage": turn.usage,
                    }
                )
                self._write_sse_event("[DONE]")
            except BrokenPipeError, ConnectionResetError, OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")
            return

        message: dict[str, Any] = {
            "role": "assistant",
            "content": clean_text if (clean_text or not tool_calls) else None,
        }
        if turn.reasoning:
            message["reasoning_content"] = turn.reasoning
        if tool_calls:
            message["tool_calls"] = tool_calls

        self._send_json(
            200,
            {
                "id": chunk_id,
                "object": "chat.completion",
                "created": created,
                "model": resolved_model,
                "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
                "usage": turn.usage,
            },
        )


def main() -> int:
    """Start the hardened Antigravity ACP HTTP bridge on loopback only."""
    global _BRIDGE_AUTH_TOKEN

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [AntigravityACPBridge] %(message)s",
    )

    _POOL.ensure_loaded()
    sandbox_dir = ensure_isolated_sandbox_dir()
    ensure_isolated_gemini_dir()
    run_dir = get_antigravity_run_dir()
    _BRIDGE_AUTH_TOKEN = write_bridge_token(run_dir)
    pid_path = _write_pid_file(run_dir)

    try:
        _WORKER.ensure_ready(probe_auth=True)
        logger.info(
            "ACP worker initialized (authenticated=%s, tier=%s).",
            _STATE.authenticated,
            _STATE.tier,
        )
    except BridgeUpstreamError as exc:
        logger.warning("ACP initial probe degraded (%s); bridge still starting in fail-closed mode.", exc.message)

    class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = _ReusableThreadingHTTPServer(("127.0.0.1", PORT), AntigravityBridgeHandler)

    def _cleanup() -> None:
        try:
            _WORKER.shutdown()
            _POOL.shutdown_all()
        finally:
            safe_unlink_private_file(pid_path)
            safe_unlink_private_file(run_dir / ".bridge_token")

    atexit.register(_cleanup)
    logger.info(
        "Antigravity ACP Bridge v%s listening on http://127.0.0.1:%d/v1 (transport=acp, sandbox=%s)",
        BRIDGE_PROTOCOL_VERSION,
        PORT,
        sandbox_dir,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logging.getLogger("monika.suppressed").debug("suppressed")
    finally:
        server.server_close()
        _cleanup()
    return 0


__all__ = [
    "ACP_CLIENT_NAME",
    "ACP_CLIENT_VERSION",
    "ACPTurnResult",
    "AntigravityACPWorker",
    "AntigravityBridgeHandler",
    "BRIDGE_PROTOCOL_VERSION",
    "BUSY_WAIT_SEC",
    "BridgeState",
    "BridgeUpstreamError",
    "DEFAULT_TIMEOUT_SEC",
    "MAX_BODY_BYTES",
    "MAX_CONCURRENT_SESSIONS",
    "MAX_QUEUE_DEPTH",
    "MAX_REQUESTS_PER_HOUR",
    "MAX_WORKER_REQUESTS",
    "MIN_SPACING_SEC",
    "PORT",
    "SPACING_JITTER_SEC",
    "_BRIDGE_AUTH_TOKEN",
    "_STATE",
    "_WORKER",
    "_apply_model_cooldown",
    "_convert_messages_to_acp_prompt",
    "_extract_model_family",
    "_extract_tool_calls",
    "_is_quota_banner_text",
    "_kill_process_tree",
    "_normalize_usage",
    "_parse_reset_seconds",
    "_select_deny_option",
    "_write_pid_file",
    "build_clean_agy_env",
    "cleanup_ephemeral_session_artifacts",
    "ensure_isolated_gemini_dir",
    "ensure_isolated_sandbox_dir",
    "find_agy_binary",
    "get_antigravity_gemini_dir",
    "get_antigravity_sandbox_dir",
    "main",
    "resolve_model_with_effort",
    "subprocess",
    "write_bridge_token",
]


if __name__ == "__main__":
    raise SystemExit(main())
