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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import select
import socket
import subprocess
import time
from typing import Any
import uuid

from monika.infrastructure.auth.acp_protocol import (
    ACP_CLIENT_NAME,
    ACP_CLIENT_VERSION,
    ACPTurnResult,
    AVAILABLE_ACP_MODELS,
    BRIDGE_PROTOCOL_VERSION,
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

logger = logging.getLogger("monika.antigravity_bridge")

_BRIDGE_AUTH_TOKEN: str | None = None
_SERVER_START_TIME = time.monotonic()

_STATE = BridgeState()
_WORKER = AntigravityACPWorker(_STATE)


def _apply_model_cooldown(model_family: str | None, retry_after: int | None) -> int:
    duration = max(15, min(int(retry_after or 120), 1800))
    until = time.monotonic() + duration
    with _STATE.state_lock:
        if model_family:
            _STATE.model_cooldowns[model_family] = max(_STATE.model_cooldowns.get(model_family, 0.0), until)
        else:
            _STATE.global_cooldown_until = max(_STATE.global_cooldown_until, until)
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
        if not hmac_compare(provided, expected):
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

    def _health_payload(self) -> dict[str, Any]:
        now = time.monotonic()
        with _STATE.state_lock:
            active_cooldowns = [max(0.0, ts - now) for ts in _STATE.model_cooldowns.values() if ts > now]
            if _STATE.global_cooldown_until > now:
                active_cooldowns.append(_STATE.global_cooldown_until - now)
            max_cd = round(max(active_cooldowns, default=0.0), 2)
            authenticated = _STATE.authenticated
            auth_halted = _STATE.auth_halted
            auth_halt_reason = _STATE.auth_halt_reason
            tier = _STATE.tier
            agy_path = _STATE.agy_path or (str(find_agy_binary()) if find_agy_binary() else None)

        healthy = bool(agy_path) and authenticated and not auth_halted
        status = "healthy" if healthy else "degraded"
        msg = "OK" if healthy else (auth_halt_reason or "CLI not authenticated or agy binary unavailable")
        active_fn = getattr(_WORKER, "active_turns_count", None)
        raw_active = active_fn() if callable(active_fn) else 0
        active_sessions = int(raw_active) if isinstance(raw_active, (int, float)) else 0
        return {
            "status": status,
            "healthy": healthy,
            "authenticated": authenticated,
            "auth_halted": auth_halted,
            "tier": tier,
            "agy_path": agy_path,
            "version": BRIDGE_PROTOCOL_VERSION,
            "transport": "acp",
            "max_concurrent": MAX_CONCURRENT_SESSIONS,
            "active_sessions": active_sessions,
            "cooldown_remaining": max_cd,
            "uptime_seconds": round(now - _SERVER_START_TIME, 1),
            "message": msg,
        }

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path in ("/health", "/v1/health"):
            self._send_json(200, self._health_payload())
            return
        if path in ("/models", "/v1/models"):
            with _STATE.state_lock:
                model_ids = list(_STATE.available_models)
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
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/v1/auth/verify":
            if not self._check_bearer_auth():
                return
            try:
                res = _WORKER.probe_auth_session()
                self._send_json(200, {**self._health_payload(), **res})
            except BridgeUpstreamError as exc:
                self._send_error_json(exc.http_status, exc.message, retry_after=exc.retry_after)
            return

        if path not in ("/chat/completions", "/v1/chat/completions"):
            self._send_error_json(404, f"Unknown POST endpoint: {self.path}", code="not_found")
            return

        if not self._check_bearer_auth():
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

        if not _STATE.admission_sem.acquire(blocking=False):
            self._send_error_json(
                429,
                "429 model rate limit: Antigravity bridge queue saturated",
                code="antigravity_bridge_busy",
                retry_after=5,
            )
            return

        wait_budget = self._resolve_wait_budget()
        try:
            if not self._acquire_execution_slot(wait_budget):
                return
            try:
                wait_for = self._reserve_execution_window(model_family)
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
                    self._execute_streaming_turn(resolved_model, model_family, prompt_blocks)
                else:
                    self._execute_buffered_turn(
                        resolved_model, model_family, prompt_blocks, stream=stream, tools_active=tools_active
                    )
            finally:
                _STATE.execution_sem.release()
        finally:
            _STATE.admission_sem.release()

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

    def _acquire_execution_slot(self, wait_budget: float) -> bool:
        deadline = time.monotonic() + wait_budget
        while True:
            if self._is_client_disconnected():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if _STATE.execution_sem.acquire(timeout=min(0.25, remaining)):
                if self._is_client_disconnected():
                    _STATE.execution_sem.release()
                    return False
                return True
        self._send_error_json(
            429,
            "429 model rate limit: Antigravity bridge busy serving another role",
            code="antigravity_bridge_busy",
            retry_after=5,
        )
        return False

    def _reserve_execution_window(self, model_family: str) -> float | None:
        import random

        now = time.monotonic()
        with _STATE.state_lock:
            if _STATE.auth_halted:
                self._send_error_json(
                    403,
                    "403 permission denied: Antigravity model_entitlement halted",
                    code="antigravity_auth_halted",
                )
                return None

            model_cd = _STATE.model_cooldowns.get(model_family, 0.0)
            if now < model_cd:
                rem = max(1, int(model_cd - now))
                self._send_error_json(
                    429,
                    "429 rate limit: Antigravity model cooldown active",
                    code="antigravity_model_cooldown",
                    retry_after=rem,
                )
                return None

            if now < _STATE.global_cooldown_until:
                rem = max(1, int(_STATE.global_cooldown_until - now))
                self._send_error_json(
                    429,
                    "429 model rate limit: Antigravity bridge global cooldown active",
                    code="antigravity_global_cooldown",
                    retry_after=rem,
                )
                return None

            if MAX_REQUESTS_PER_HOUR > 0:
                fam_q = _STATE.family_hourly_timestamps.setdefault(model_family, collections.deque())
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
                target_start = max(now, _STATE.next_start_mono)
                wait_for = target_start - now
                _STATE.next_start_mono = target_start + MIN_SPACING_SEC + jitter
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
        self.end_headers()

    def _execute_streaming_turn(
        self,
        resolved_model: str,
        model_family: str,
        prompt_blocks: list[dict[str, Any]],
    ) -> None:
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
            turn = _WORKER.run_turn(
                model_id=resolved_model,
                prompt_blocks=prompt_blocks,
                timeout_sec=float(DEFAULT_TIMEOUT_SEC),
                disconnect_check=self._is_client_disconnected,
                on_chunk=on_chunk,
            )
        except BridgeUpstreamError as exc:
            if exc.http_status == 429:
                _apply_model_cooldown(exc.model_family or model_family, exc.retry_after)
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
    ) -> None:
        try:
            turn = _WORKER.run_turn(
                model_id=resolved_model,
                prompt_blocks=prompt_blocks,
                timeout_sec=float(DEFAULT_TIMEOUT_SEC),
                disconnect_check=self._is_client_disconnected,
            )
        except BridgeUpstreamError as exc:
            if exc.http_status == 429:
                _apply_model_cooldown(exc.model_family or model_family, exc.retry_after)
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


def hmac_compare(provided: str, expected: str) -> bool:
    """Constant-time string comparison helper wrapping `hmac.compare_digest`."""
    import hmac

    return hmac.compare_digest(provided, expected)


def main() -> int:
    """Start the hardened Antigravity ACP HTTP bridge on loopback only."""
    global _BRIDGE_AUTH_TOKEN

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [AntigravityACPBridge] %(message)s",
    )

    sandbox_dir = ensure_isolated_sandbox_dir()
    ensure_isolated_gemini_dir()
    _BRIDGE_AUTH_TOKEN = write_bridge_token(sandbox_dir)
    pid_path = _write_pid_file(sandbox_dir)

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
        finally:
            pid_path.unlink(missing_ok=True)
            (sandbox_dir / ".bridge_token").unlink(missing_ok=True)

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
    "AVAILABLE_ACP_MODELS",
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
