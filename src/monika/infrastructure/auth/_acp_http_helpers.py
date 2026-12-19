# ==============================================================================
# Package: monika.infrastructure.auth
# File: _acp_http_helpers.py
# ==============================================================================

"""HTTP payload codecs, pacing/cooldown checks, and SSE prefix helpers for acp_server."""

from __future__ import annotations

import argparse
import collections
import json
import logging
import random
import threading
import time
from typing import Any, Callable, Protocol

from monika.infrastructure.auth.acp_protocol import (
    BridgeState,
    is_potential_banner_prefix,
)


def apply_model_cooldown(state: BridgeState, model_family: str | None, retry_after: int | None) -> int:
    """Record a bounded cooldown duration for a model family or globally on BridgeState."""
    duration = max(15, min(int(retry_after or 120), 1800))
    until = time.monotonic() + duration
    with state.state_lock:
        if model_family:
            state.model_cooldowns[model_family] = max(state.model_cooldowns.get(model_family, 0.0), until)
        else:
            state.global_cooldown_until = max(state.global_cooldown_until, until)
    return duration


def build_error_json_body(status_code: int, message: str, code: str) -> dict[str, Any]:
    """Build OpenAI-compatible JSON error body."""
    err_type = (
        "api_error" if status_code >= 500 else "rate_limit_error" if status_code == 429 else "invalid_request_error"
    )
    return {"error": {"message": message, "type": err_type, "code": code}}


def build_models_list_payload(model_ids: list[str]) -> dict[str, Any]:
    """Build OpenAI-compatible GET /v1/models list payload."""
    return {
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
    }


def parse_json_request_body(
    headers: Any, rfile: Any, max_body_bytes: int
) -> tuple[dict[str, Any] | None, tuple[int, str, str] | None]:
    """Read and validate Content-Length + JSON object payload."""
    raw_len = headers.get("Content-Length")
    if raw_len is None:
        return None, (411, "400 bad request: Content-Length header required", "missing_content_length")
    try:
        length = int(raw_len)
    except ValueError:
        return None, (400, "400 bad request: Invalid Content-Length header", "invalid_content_length")
    if length <= 0 or length > max_body_bytes:
        code = 413 if length > max_body_bytes else 400
        return None, (code, f"Request body length out of bounds: {length}", "invalid_body_length")

    raw_bytes = rfile.read(length)
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, (400, f"400 bad request: Invalid JSON payload: {exc}", "invalid_json")
    if not isinstance(parsed, dict):
        return None, (400, "400 bad request: JSON body must be an object", "invalid_json")
    return parsed, None


def reserve_execution_window_or_error(
    state: BridgeState,
    model_family: str,
    *,
    max_requests_per_hour: int,
    min_spacing_sec: float,
    spacing_jitter_sec: float,
    mono_fn: Callable[[], float] = time.monotonic,
) -> tuple[float | None, tuple[int, str, str, int | None] | None]:
    """Enforce auth halt, cooldowns, hourly budget, and spacing; return wait seconds or HTTP error info."""
    now = mono_fn()
    with state.state_lock:
        if state.auth_halted:
            halt_msg = state.auth_halt_reason or "403 permission denied: Antigravity model_entitlement halted"
            return None, (403, halt_msg, "antigravity_auth_halted", None)

        model_cd = state.model_cooldowns.get(model_family, 0.0)
        if now < model_cd:
            return None, (
                429,
                "429 rate limit: Antigravity model cooldown active",
                "antigravity_model_cooldown",
                max(1, int(model_cd - now)),
            )

        if now < state.global_cooldown_until:
            rem = max(1, int(state.global_cooldown_until - now))
            return None, (
                429,
                "429 model rate limit: Antigravity bridge global cooldown active",
                "antigravity_global_cooldown",
                rem,
            )

        if max_requests_per_hour > 0:
            fam_q = state.family_hourly_timestamps.setdefault(model_family, collections.deque())
            cutoff = now - 3600.0
            while fam_q and fam_q[0] <= cutoff:
                fam_q.popleft()
            if len(fam_q) >= max_requests_per_hour:
                rem = max(1, int(3600.0 - (now - fam_q[0])))
                return None, (
                    429,
                    f"429 model rate limit: Antigravity hourly soft-quota budget reached for {model_family}",
                    "antigravity_soft_budget_exceeded",
                    rem,
                )
            fam_q.append(now)

        wait_for = 0.0
        if min_spacing_sec > 0:
            jitter = random.uniform(0.0, spacing_jitter_sec) if spacing_jitter_sec > 0 else 0.0
            target_start = max(now, state.next_start_mono)
            wait_for = target_start - now
            state.next_start_mono = target_start + min_spacing_sec + jitter
        return wait_for, None


def should_defer_sse_banner_prefix(pending_prefix_chunks: list[tuple[str, str]], kind: str, txt: str) -> bool:
    """Hold opening SSE chunks while text could still resolve into an upstream error banner."""
    combined = "".join(t for k, t in pending_prefix_chunks if k == "content")
    return bool(combined and is_potential_banner_prefix(combined)) or (
        not combined and not (kind == "reasoning" and txt.strip())
    )


def handle_buffered_tool_chunk(
    *,
    kind: str,
    txt: str,
    buffered_content_parts: list[str],
    headers_sent: bool,
    sent_role: bool,
    streamed_reasoning: bool,
    last_hb_mono: float,
    emit_delta: Callable[[dict[str, Any]], tuple[bool, bool]],
    mono_fn: Callable[[], float] = time.monotonic,
) -> tuple[bool, bool, bool, float]:
    """Emit reasoning chunks or 2s keepalive heartbeats after content clears banner-prefix gating."""
    if kind == "reasoning":
        if txt:
            headers_sent, sent_role = emit_delta({"reasoning_content": txt})
            return headers_sent, sent_role, True, mono_fn()
        return headers_sent, sent_role, streamed_reasoning, last_hb_mono
    buffered_content_parts.append(txt)
    combined = "".join(buffered_content_parts)
    if not headers_sent and is_potential_banner_prefix(combined):
        return headers_sent, sent_role, streamed_reasoning, last_hb_mono
    now = mono_fn()
    if (now - last_hb_mono) >= 2.0:
        headers_sent, sent_role = emit_delta({})
        last_hb_mono = now
    return headers_sent, sent_role, streamed_reasoning, last_hb_mono


class ShutdownableServer(Protocol):
    """Minimal HTTP server protocol required by `parent_watchdog`."""

    def shutdown(self) -> None: ...


def parse_bridge_cli_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse optional CLI flags passed to the ACP bridge entrypoint."""
    parser = argparse.ArgumentParser(description="Monika Antigravity ACP Bridge")
    parser.add_argument(
        "--parent-pid",
        type=int,
        default=None,
        help="Parent PID to monitor for automatic shutdown",
    )
    args, _unknown = parser.parse_known_args(argv)
    return args


def parent_watchdog(
    parent_pid: int,
    stop_event: threading.Event,
    server: ShutdownableServer | None = None,
    poll_interval: float = 2.0,
) -> None:
    """Signal graceful HTTP server shutdown if the owning parent process exits."""
    import psutil

    bridge_logger = logging.getLogger("monika.antigravity_bridge")
    while not stop_event.wait(poll_interval):
        try:
            proc = psutil.Process(parent_pid)
            if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                bridge_logger.warning(
                    "Parent process %d terminated. Requesting graceful ACP bridge shutdown.",
                    parent_pid,
                )
                break
        except Exception:
            bridge_logger.warning(
                "Parent process %d not found. Requesting graceful ACP bridge shutdown.",
                parent_pid,
            )
            break

    stop_event.set()
    if server is not None:
        server.shutdown()


def handle_admin_shutdown(
    bridge_auth_token: str | None,
    check_auth: Callable[[], bool],
    drain_body: Callable[[], None],
    send_json: Callable[[int, dict[str, Any]], None],
    send_error: Callable[..., None],
    shutdown_fn: Callable[[], None],
) -> None:
    """Validate bearer auth and schedule graceful HTTP server shutdown on a daemon thread."""
    if not bridge_auth_token:
        drain_body()
        send_error(
            503,
            "503 service unavailable: Antigravity bridge token not initialized",
            code="bridge_token_missing",
        )
        return
    if not check_auth():
        return
    drain_body()
    send_json(200, {"status": "shutting_down", "message": "Antigravity ACP Bridge stopping."})
    threading.Thread(target=shutdown_fn, daemon=True, name="acp-bridge-shutdown").start()
