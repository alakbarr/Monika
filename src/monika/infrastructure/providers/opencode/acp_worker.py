"""Persistent multiplexed stdio JSON-RPC 2.0 worker for local OpenCode v2 ACP inference."""

from __future__ import annotations

import asyncio
import atexit
from collections import deque
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Optional
import weakref

from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamConfig,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
)
from monika.infrastructure.providers.base_provider import MockBlock
from monika.infrastructure.providers.opencode.acp_mcp_bridge import MCPTurnRegistration, OpenCodeMCPBridge
from monika.infrastructure.providers.opencode.acp_sandbox import (
    build_clean_opencode_env,
    find_opencode_binary,
    kill_process_tree,
    write_sandbox_opencode_config,
)
from monika.infrastructure.providers.opencode.wire_formatters import format_system_prompt_text

logger = logging.getLogger("TradingAgent.Providers.OpenCode.ACPWorker")

_EFFORT_FALLBACK_ORDER: dict[str, tuple[str, ...]] = {
    "minimal": ("low", "medium"),
    "low": ("medium", "high"),
    "medium": ("low", "high"),
    "high": ("xhigh", "max", "medium"),
    "xhigh": ("high", "max"),
    "max": ("xhigh", "high"),
}


@dataclass
class ACPTurnOutput:
    """Normalized output collected from a single OpenCode ACP prompt turn."""

    text: str = ""
    thinking: str = ""
    tool_calls: list[MockBlock] = field(default_factory=list)
    stop_reason: str = "end_turn"
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    thinking_tokens: int = 0
    cost_usd: float = 0.0
    permission_denials: int = 0


def _extract_image_block(blk: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Extract an ACP base64 image content block from OpenAI/Anthropic multimodal blocks."""
    btype = blk.get("type")
    if btype == "image_url":
        img_obj = blk.get("image_url")
        raw_url = img_obj.get("url", "") if isinstance(img_obj, dict) else str(img_obj or "")
        if raw_url.startswith("data:") and ";base64," in raw_url:
            header, b64_data = raw_url.split(";base64,", 1)
            mime_type = header[len("data:") :] or "image/png"
            return {"type": "image", "data": b64_data, "mimeType": mime_type}
        return None

    if btype == "image":
        src = blk.get("source")
        if isinstance(src, dict) and src.get("type") == "base64" and src.get("data"):
            return {
                "type": "image",
                "data": str(src["data"]),
                "mimeType": str(src.get("media_type") or "image/png"),
            }
    return None


def build_acp_prompt_blocks(messages: list[Any], system_prompt: Any = None) -> list[dict[str, Any]]:
    """Build ACP ``session/prompt`` content blocks with assistant-audience system instructions and images."""
    blocks: list[dict[str, Any]] = []
    sys_text = format_system_prompt_text(system_prompt)
    if sys_text:
        blocks.append({"type": "text", "text": sys_text, "annotations": {"audience": ["assistant"]}})

    if len(messages) == 1 and isinstance(messages[0], dict) and isinstance(messages[0].get("content"), str):
        blocks.append({"type": "text", "text": messages[0]["content"]})
        return blocks

    text_parts: list[str] = []
    image_blocks: list[dict[str, Any]] = []

    for msg in messages:
        if not isinstance(msg, dict):
            text_parts.append(str(msg))
            continue

        role = str(msg.get("role", "user")).upper()
        content = msg.get("content", "")
        rendered: list[str] = []

        if isinstance(content, list):
            for blk in content:
                if not isinstance(blk, dict):
                    rendered.append(str(blk))
                    continue
                img_block = _extract_image_block(blk)
                if img_block is not None:
                    image_blocks.append(img_block)
                    continue
                btype = blk.get("type")
                if btype == "text":
                    rendered.append(str(blk.get("text", "")))
                elif btype == "tool_use":
                    rendered.append(
                        f"[TOOL_CALL {blk.get('name', '')} id={blk.get('id', '')}] {json.dumps(blk.get('input', {}))}"
                    )
                elif btype == "tool_result":
                    rendered.append(f"[TOOL_RESULT id={blk.get('tool_use_id', '')}] {blk.get('content', '')}")
                else:
                    rendered.append(json.dumps(blk))
        elif content:
            rendered.append(str(content))

        for tc in msg.get("tool_calls") or []:
            if isinstance(tc, dict):
                raw_fn = tc.get("function")
                fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else {}
                rendered.append(f"[TOOL_CALL {fn.get('name', '')} id={tc.get('id', '')}] {fn.get('arguments', '{}')}")

        if rendered:
            text_parts.append(f"{role}:\n" + "\n".join(rendered))

    if text_parts:
        blocks.append({"type": "text", "text": "\n\n".join(text_parts)})
    blocks.extend(image_blocks)
    if not blocks:
        blocks.append({"type": "text", "text": ""})
    return blocks


def clamp_acp_effort(config_options: list[dict[str, Any]], requested_effort: Optional[str]) -> Optional[str]:
    """Clamp requested reasoning effort against the options advertised by OpenCode ACP."""
    if not requested_effort:
        return None
    req = requested_effort.strip().lower()
    if req in ("", "none", "off", "disabled"):
        return None

    for opt in config_options:
        if not isinstance(opt, dict) or opt.get("id") != "effort":
            continue
        raw_opts = opt.get("options")
        if not isinstance(raw_opts, list):
            return None
        values = [str(item.get("value")) for item in raw_opts if isinstance(item, dict) and item.get("value")]
        if not values:
            return None
        if req in values:
            return req
        for cand in _EFFORT_FALLBACK_ORDER.get(req, ()):
            if cand in values:
                return cand
        return values[-1]
    return None


def map_acp_rpc_error(err: dict[str, Any]) -> APIStatusError:
    """Map an OpenCode ACP JSON-RPC error object into Monika's structured APIStatusError."""
    msg = str(err.get("message") or "OpenCode ACP RPC error")
    raw_data = err.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
    err_name = str(data.get("errorName") or "")
    raw_status = data.get("status")
    status_val = int(raw_status) if isinstance(raw_status, int) and not isinstance(raw_status, bool) else None
    retry_ms = data.get("retryAfterMs")
    retry_after = (
        float(retry_ms) / 1000.0
        if isinstance(retry_ms, (int, float)) and not isinstance(retry_ms, bool) and retry_ms > 0
        else None
    )
    body = json.dumps(data) if data else msg

    if err_name == "provider.free-limit":
        return APIStatusError(status=429, message=f"provider.free-limit: {msg}", url="opencode-acp", body=body)
    if err_name == "provider.rate-limit":
        return APIStatusError(
            status=status_val or 429,
            message=f"provider.rate-limit: {msg}",
            url="opencode-acp",
            retry_after=retry_after,
            body=body,
        )
    if err_name == "auth_required" or err.get("code") == -32000:
        return APIStatusError(status=401, message=f"auth_required: {msg}", url="opencode-acp", body=body)
    if err_name == "provider.invalid-request":
        return APIStatusError(
            status=status_val or 400,
            message=f"provider.invalid-request: {msg}",
            url="opencode-acp",
            body=body,
        )

    eff_status = status_val if (status_val is not None and 100 <= status_val < 600) else 502
    label = err_name or "acp_error"
    return APIStatusError(status=eff_status, message=f"{label}: {msg}", url="opencode-acp", body=body)


class OpenCodeACPWorker:
    """Persistent multiplexed ``opencode acp`` worker with isolated sandbox and unconditional permission reject."""

    def __init__(
        self,
        *,
        cli_path: Optional[str] = None,
        api_key: Optional[str] = None,
        max_concurrent_sessions: int = 4,
        max_requests: int = 250,
        rpc_timeout_seconds: float = 15.0,
        process_factory: Optional[Callable[..., Any]] = None,
        mcp_bridge: Optional[OpenCodeMCPBridge] = None,
    ) -> None:
        self._cli_path = cli_path
        self._api_key = api_key
        self._max_concurrent_sessions = max(1, int(max_concurrent_sessions))
        self._max_requests = max(1, int(max_requests))
        self._rpc_timeout = float(rpc_timeout_seconds)
        self._process_factory = process_factory or subprocess.Popen
        self._owns_mcp_bridge = mcp_bridge is None
        self._mcp_bridge = mcp_bridge if mcp_bridge is not None else OpenCodeMCPBridge()

        self._proc_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._proc: Any = None
        self._sandbox_root: Optional[Path] = None
        self._rpc_seq: int = 0
        self._pending_rpc: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._session_sinks: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Queue[Optional[dict[str, Any]]]]] = {}
        self._prompt_rpc_to_session: dict[int, str] = {}
        self._permission_denials: dict[str, int] = {}
        self._stderr_tail: deque[str] = deque(maxlen=200)
        self._active_turns: int = 0
        self._request_count: int = 0
        self._recycle_pending: bool = False
        self._loop_semaphores: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
            weakref.WeakKeyDictionary()
        )

    def _get_loop_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._loop_semaphores.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(self._max_concurrent_sessions)
            self._loop_semaphores[loop] = sem
        return sem

    def _next_rpc_id(self) -> int:
        with self._proc_lock:
            self._rpc_seq += 1
            return self._rpc_seq

    def _write_json_line(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, separators=(",", ":")) + "\n"
        with self._write_lock:
            proc = self._proc
            if proc is None or proc.stdin is None:
                raise APIStatusError(status=502, message="OpenCode ACP stdin is closed.", url="opencode-acp")
            proc.stdin.write(line)
            proc.stdin.flush()

    def _handle_server_request(self, msg: dict[str, Any]) -> None:
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        if method == "session/request_permission":
            raw_params = msg.get("params")
            params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
            sid = str(params.get("sessionId") or "")
            with self._proc_lock:
                self._permission_denials[sid] = self._permission_denials.get(sid, 0) + 1
            logger.warning("OpenCode ACP permission request unconditionally rejected (sid=%s).", sid)
            response: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"outcome": {"outcome": "selected", "optionId": "reject"}},
            }
        else:
            response = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
            }
        try:
            self._write_json_line(response)
        except Exception as exc:
            logger.debug("Failed replying to ACP server request %s: %s", method, exc)

    def _push_session_event(self, session_id: str, item: Optional[dict[str, Any]]) -> None:
        with self._proc_lock:
            sink = self._session_sinks.get(session_id)
        if sink is None:
            return
        loop, async_q = sink
        if not loop.is_closed():
            loop.call_soon_threadsafe(async_q.put_nowait, item)

    def _read_loop(self, proc: Any) -> None:
        try:
            stdout = proc.stdout
            if stdout is not None:
                for raw_line in stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue

                    if "method" in msg and "id" in msg:
                        self._handle_server_request(msg)
                        continue

                    if "id" in msg:
                        raw_id = msg.get("id")
                        if isinstance(raw_id, int):
                            with self._proc_lock:
                                prompt_sid = self._prompt_rpc_to_session.pop(raw_id, None)
                                pending_q = self._pending_rpc.pop(raw_id, None)
                            if prompt_sid is not None:
                                self._push_session_event(prompt_sid, {"__rpc_response__": msg})
                            elif pending_q is not None:
                                pending_q.put(msg)
                        continue

                    if msg.get("method") == "session/update":
                        params = msg.get("params")
                        if isinstance(params, dict):
                            sid = str(params.get("sessionId") or "")
                            if sid:
                                self._push_session_event(sid, params)
        finally:
            self._fail_pending_waiters("OpenCode ACP process exited unexpectedly")

    def _stderr_loop(self, proc: Any) -> None:
        stderr = proc.stderr
        if stderr is None:
            return
        for raw_line in stderr:
            text = raw_line.rstrip()
            if text:
                self._stderr_tail.append(text)

    def _fail_pending_waiters(self, reason: str) -> None:
        with self._proc_lock:
            pending = list(self._pending_rpc.values())
            self._pending_rpc.clear()
            self._prompt_rpc_to_session.clear()
            sinks = list(self._session_sinks.values())

        err_payload: dict[str, Any] = {"error": {"code": -32099, "message": reason}}
        for q_obj in pending:
            q_obj.put(err_payload)
        for loop, async_q in sinks:
            if not loop.is_closed():
                loop.call_soon_threadsafe(async_q.put_nowait, None)

    def _call_rpc_sync(self, method: str, params: dict[str, Any], timeout: Optional[float] = None) -> dict[str, Any]:
        req_id = self._next_rpc_id()
        reply_q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._proc_lock:
            self._pending_rpc[req_id] = reply_q
        try:
            self._write_json_line({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            resp = reply_q.get(timeout=timeout or self._rpc_timeout)
        except queue.Empty as exc:
            with self._proc_lock:
                self._pending_rpc.pop(req_id, None)
            raise APIStatusError(
                status=504,
                message=f"OpenCode ACP RPC '{method}' timed out.",
                url="opencode-acp",
            ) from exc

        if "error" in resp and isinstance(resp["error"], dict):
            raise map_acp_rpc_error(resp["error"])
        result = resp.get("result")
        return result if isinstance(result, dict) else {}

    def _send_notification_sync(self, method: str, params: dict[str, Any]) -> None:
        try:
            self._write_json_line({"jsonrpc": "2.0", "method": method, "params": params})
        except Exception as exc:
            logger.debug("OpenCode ACP notification '%s' failed: %s", method, exc)

    def _terminate_process_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except Exception:
                logger.debug("Ignoring error closing ACP stdin")
        if proc.poll() is None:
            kill_process_tree(int(proc.pid))
            try:
                proc.wait(timeout=2.0)
            except Exception:
                logger.debug("Ignoring wait error after killing ACP PID %s", proc.pid)

    def _ensure_started(self) -> Path:
        with self._proc_lock:
            if self._proc is not None and self._proc.poll() is None and self._sandbox_root is not None:
                return self._sandbox_root

            self._terminate_process_locked()

            binary = find_opencode_binary(self._cli_path)
            if not binary:
                raise APIStatusError(
                    status=503,
                    message="OpenCode CLI binary not found. Install '@opencode/cli' v2 or set OPENCODE_CLI_PATH.",
                    url="opencode-acp",
                )

            if self._sandbox_root is None or not self._sandbox_root.exists():
                self._sandbox_root = Path(tempfile.mkdtemp(prefix="monika_oc_acp_"))
            base_dir = self._sandbox_root / "base"
            base_dir.mkdir(parents=True, exist_ok=True)
            write_sandbox_opencode_config(base_dir)

            env = build_clean_opencode_env(in_memory_db=True, api_key=self._api_key)
            popen_kwargs: dict[str, Any] = {
                "cwd": str(base_dir),
                "env": env,
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "bufsize": 1,
            }
            create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if create_no_window:
                popen_kwargs["creationflags"] = create_no_window

            proc = self._process_factory([binary, "acp"], **popen_kwargs)
            self._proc = proc
            self._request_count = 0
            self._recycle_pending = False
            sandbox_root = self._sandbox_root

        threading.Thread(target=self._read_loop, args=(proc,), name="opencode-acp-stdout", daemon=True).start()
        threading.Thread(target=self._stderr_loop, args=(proc,), name="opencode-acp-stderr", daemon=True).start()

        try:
            self._call_rpc_sync(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientInfo": {"name": "monika", "version": "1.0"},
                    "clientCapabilities": {},
                },
                timeout=self._rpc_timeout,
            )
        except Exception:
            with self._proc_lock:
                self._terminate_process_locked()
            raise

        return sandbox_root

    def _recycle_if_idle(self) -> None:
        with self._proc_lock:
            if self._active_turns == 0 and (self._recycle_pending or self._request_count >= self._max_requests):
                self._terminate_process_locked()
                self._recycle_pending = False

    async def execute_turn(
        self,
        *,
        wire_model: str,
        messages: list[Any],
        system_prompt: Any = None,
        tools: Optional[list[Any]] = None,
        effort: Optional[str] = None,
        stream_config: Optional[StreamConfig] = None,
        on_delta: Optional[Callable[[str], None]] = None,
        touch_callback: Optional[Callable[[], None]] = None,
    ) -> ACPTurnOutput:
        """Execute one isolated, sandboxed OpenCode ACP turn with streaming and tool capture."""
        cfg = stream_config or StreamConfig()
        sem = self._get_loop_semaphore()
        async with sem:
            with self._proc_lock:
                self._active_turns += 1

            reg: Optional[MCPTurnRegistration] = None
            turn_dir: Optional[Path] = None
            session_id: Optional[str] = None
            prompt_req_id: Optional[int] = None
            try:
                sandbox_root = await asyncio.to_thread(self._ensure_started)
                with self._proc_lock:
                    self._request_count += 1
                    if self._request_count >= self._max_requests:
                        self._recycle_pending = True
                mcp_servers: list[dict[str, Any]] = []
                if tools:
                    reg = self._mcp_bridge.register_turn(tools)
                    turn_dir = sandbox_root / "turns" / reg.turn_id
                    turn_dir.mkdir(parents=True, exist_ok=True)
                    write_sandbox_opencode_config(turn_dir, allow_mcp_server_name=reg.server_name)
                    cwd_dir = turn_dir
                    mcp_servers.append(
                        {
                            "type": "http",
                            "name": reg.server_name,
                            "url": reg.url,
                            "headers": [{"name": "Authorization", "value": f"Bearer {reg.auth_token}"}],
                        }
                    )
                else:
                    cwd_dir = sandbox_root / "base"

                new_res = await asyncio.to_thread(
                    self._call_rpc_sync,
                    "session/new",
                    {"cwd": str(cwd_dir), "mcpServers": mcp_servers},
                )
                session_id = str(new_res.get("sessionId") or "")
                if not session_id:
                    raise APIStatusError(
                        status=502,
                        message="OpenCode ACP session/new returned empty sessionId.",
                        url="opencode-acp",
                    )

                loop = asyncio.get_running_loop()
                async_q: asyncio.Queue[Optional[dict[str, Any]]] = asyncio.Queue()
                with self._proc_lock:
                    self._session_sinks[session_id] = (loop, async_q)
                    self._permission_denials[session_id] = 0

                raw_cfg_opts = new_res.get("configOptions")
                config_options: list[dict[str, Any]] = raw_cfg_opts if isinstance(raw_cfg_opts, list) else []
                model_res = await asyncio.to_thread(
                    self._call_rpc_sync,
                    "session/set_config_option",
                    {"sessionId": session_id, "configId": "model", "value": f"opencode/{wire_model}"},
                )
                raw_model_opts = model_res.get("configOptions")
                if isinstance(raw_model_opts, list):
                    config_options = raw_model_opts

                clamped_effort = clamp_acp_effort(config_options, effort)
                if clamped_effort:
                    await asyncio.to_thread(
                        self._call_rpc_sync,
                        "session/set_config_option",
                        {"sessionId": session_id, "configId": "effort", "value": clamped_effort},
                    )

                prompt_blocks = build_acp_prompt_blocks(messages, system_prompt)
                prompt_req_id = self._next_rpc_id()
                with self._proc_lock:
                    self._prompt_rpc_to_session[prompt_req_id] = session_id
                await asyncio.to_thread(
                    self._write_json_line,
                    {
                        "jsonrpc": "2.0",
                        "id": prompt_req_id,
                        "method": "session/prompt",
                        "params": {"sessionId": session_id, "prompt": prompt_blocks},
                    },
                )

                start_ts = time.monotonic()
                last_event_time = start_ts
                is_first_chunk = True
                chunks_received = 0
                text_parts: list[str] = []
                thinking_parts: list[str] = []
                cost_usd = 0.0
                input_tokens = 0
                output_tokens = 0
                cached_tokens = 0
                thinking_tokens = 0
                stop_reason = "end_turn"

                while True:
                    effective_timeout = cfg.first_chunk_timeout if is_first_chunk else cfg.idle_timeout
                    try:
                        event = await asyncio.wait_for(async_q.get(), timeout=effective_timeout)
                    except asyncio.TimeoutError as exc:
                        await asyncio.to_thread(
                            self._send_notification_sync, "session/cancel", {"sessionId": session_id}
                        )
                        now = time.monotonic()
                        timeout_type = "first chunk" if is_first_chunk else "idle"
                        raise StreamTimeoutError(
                            f"OpenCode ACP {timeout_type} timeout ({effective_timeout:.0f}s) for {wire_model}",
                            idle_seconds=now - last_event_time,
                            chunks_received=chunks_received,
                            partial_text="".join(text_parts),
                        ) from exc
                    except asyncio.CancelledError:
                        await asyncio.shield(
                            asyncio.to_thread(self._send_notification_sync, "session/cancel", {"sessionId": session_id})
                        )
                        raise

                    if event is None:
                        raise APIStatusError(
                            status=502,
                            message="OpenCode ACP process terminated during active turn.",
                            url="opencode-acp",
                        )

                    now = time.monotonic()
                    if (now - start_ts) > cfg.safety_timeout:
                        await asyncio.to_thread(
                            self._send_notification_sync, "session/cancel", {"sessionId": session_id}
                        )
                        raise StreamSafetyTimeoutError(
                            f"OpenCode ACP safety timeout ({cfg.safety_timeout:.0f}s) exceeded for {wire_model}",
                            idle_seconds=now - last_event_time,
                            chunks_received=chunks_received,
                            partial_text="".join(text_parts),
                        )

                    if "__rpc_response__" in event:
                        rpc_msg = event["__rpc_response__"]
                        if "error" in rpc_msg and isinstance(rpc_msg["error"], dict):
                            raise map_acp_rpc_error(rpc_msg["error"])
                        raw_res = rpc_msg.get("result")
                        result: dict[str, Any] = raw_res if isinstance(raw_res, dict) else {}
                        stop_reason = str(result.get("stopReason") or "end_turn")
                        raw_usage = result.get("usage")
                        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
                        input_tokens = int(usage.get("inputTokens") or 0)
                        output_tokens = int(usage.get("outputTokens") or 0)
                        cached_tokens = int(usage.get("cachedReadTokens") or 0)
                        thinking_tokens = int(usage.get("thoughtTokens") or 0)
                        break

                    last_event_time = now
                    chunks_received += 1
                    is_first_chunk = False
                    if touch_callback is not None:
                        touch_callback()

                    raw_update = event.get("update")
                    update: dict[str, Any] = raw_update if isinstance(raw_update, dict) else {}
                    utype = str(update.get("sessionUpdate") or "")
                    if utype == "agent_message_chunk":
                        raw_content = update.get("content")
                        content_obj: dict[str, Any] = raw_content if isinstance(raw_content, dict) else {}
                        chunk_txt = str(content_obj.get("text") or "")
                        if chunk_txt:
                            text_parts.append(chunk_txt)
                            if on_delta is not None:
                                on_delta(chunk_txt)
                    elif utype == "agent_thought_chunk":
                        raw_content = update.get("content")
                        content_obj = raw_content if isinstance(raw_content, dict) else {}
                        thk_txt = str(content_obj.get("text") or "")
                        if thk_txt:
                            thinking_parts.append(thk_txt)
                    elif utype == "usage_update":
                        raw_cost = update.get("cost")
                        cost_obj: dict[str, Any] = raw_cost if isinstance(raw_cost, dict) else {}
                        raw_amt = cost_obj.get("amount")
                        if isinstance(raw_amt, (int, float)) and not isinstance(raw_amt, bool):
                            cost_usd = float(raw_amt)

                captured_calls: list[MockBlock] = []
                if reg is not None:
                    with reg.lock:
                        captured_calls = list(reg.captured_calls)

                with self._proc_lock:
                    denials = self._permission_denials.get(session_id, 0)

                return ACPTurnOutput(
                    text="".join(text_parts),
                    thinking="".join(thinking_parts),
                    tool_calls=captured_calls,
                    stop_reason=stop_reason,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached_tokens=cached_tokens,
                    thinking_tokens=thinking_tokens,
                    cost_usd=cost_usd,
                    permission_denials=denials,
                )
            finally:
                if prompt_req_id is not None:
                    with self._proc_lock:
                        self._prompt_rpc_to_session.pop(prompt_req_id, None)
                if session_id is not None:
                    with self._proc_lock:
                        self._session_sinks.pop(session_id, None)
                        self._permission_denials.pop(session_id, None)
                        proc_alive = self._proc is not None and self._proc.poll() is None
                    if proc_alive:
                        try:
                            await asyncio.shield(
                                asyncio.to_thread(self._call_rpc_sync, "session/delete", {"sessionId": session_id}, 2.0)
                            )
                        except Exception as del_exc:
                            logger.debug("Ignoring OpenCode ACP session/delete error: %s", del_exc)
                if reg is not None:
                    self._mcp_bridge.unregister_turn(reg.turn_id)
                if turn_dir is not None:
                    await asyncio.shield(asyncio.to_thread(shutil.rmtree, turn_dir, ignore_errors=True))
                with self._proc_lock:
                    self._active_turns -= 1
                await asyncio.shield(asyncio.to_thread(self._recycle_if_idle))

    def close(self) -> None:
        """Terminate the ACP subprocess, stop owned MCP bridge, and clean up sandbox directory."""
        with self._proc_lock:
            self._terminate_process_locked()
            sandbox_root = self._sandbox_root
            self._sandbox_root = None

        if self._owns_mcp_bridge:
            self._mcp_bridge.close()
        if sandbox_root is not None:
            shutil.rmtree(sandbox_root, ignore_errors=True)


_SHARED_WORKERS_LOCK = threading.Lock()
_SHARED_WORKERS: dict[tuple[str, Optional[str]], OpenCodeACPWorker] = {}


def get_shared_opencode_acp_worker(
    cli_path: Optional[str] = None,
    *,
    api_key: Optional[str] = None,
) -> OpenCodeACPWorker:
    """Return a shared persistent OpenCodeACPWorker keyed by resolved binary path and API key."""
    resolved = find_opencode_binary(cli_path) or (cli_path or "")
    key = (resolved, api_key.strip() if isinstance(api_key, str) and api_key.strip() else None)
    with _SHARED_WORKERS_LOCK:
        worker = _SHARED_WORKERS.get(key)
        if worker is None:
            worker = OpenCodeACPWorker(cli_path=cli_path, api_key=key[1])
            _SHARED_WORKERS[key] = worker
        return worker


def shutdown_shared_opencode_acp_worker() -> None:
    """Close all shared OpenCode ACP workers and release their subprocesses and temp directories."""
    with _SHARED_WORKERS_LOCK:
        workers = list(_SHARED_WORKERS.values())
        _SHARED_WORKERS.clear()
    for worker in workers:
        worker.close()


atexit.register(shutdown_shared_opencode_acp_worker)

__all__ = [
    "ACPTurnOutput",
    "OpenCodeACPWorker",
    "build_acp_prompt_blocks",
    "clamp_acp_effort",
    "get_shared_opencode_acp_worker",
    "map_acp_rpc_error",
    "shutdown_shared_opencode_acp_worker",
]
