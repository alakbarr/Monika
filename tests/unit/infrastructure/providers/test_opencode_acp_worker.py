"""Hermetic unit tests for persistent OpenCodeACPWorker multiplexing, security rejection, and recovery."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import queue
import threading
import urllib.request
from typing import Any, Callable, Optional

import pytest

from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamConfig,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
)
from monika.infrastructure.providers.opencode import acp_worker as aw


class _QueueTextStream:
    """Line-oriented blocking iterator over a queue for fake ACP subprocess stdout/stderr."""

    def __init__(self) -> None:
        self._q: queue.Queue[Optional[str]] = queue.Queue()

    def push_line(self, line: str) -> None:
        self._q.put(line)

    def push_json(self, obj: dict[str, Any]) -> None:
        self._q.put(json.dumps(obj) + "\n")

    def close(self) -> None:
        self._q.put(None)

    def __iter__(self) -> _QueueTextStream:
        return self

    def __next__(self) -> str:
        item = self._q.get()
        if item is None:
            raise StopIteration
        return item


class _FakeACPStdin:
    """Captures JSON-RPC lines written by OpenCodeACPWorker and invokes responder callback."""

    def __init__(self, on_line: Callable[[dict[str, Any]], None], *, raise_on_close: bool = False) -> None:
        self._on_line = on_line
        self._raise_on_close = raise_on_close
        self.closed = False
        self.received: list[dict[str, Any]] = []

    def write(self, data: str) -> int:
        for line in data.splitlines():
            if line.strip():
                msg = json.loads(line)
                self.received.append(msg)
                threading.Thread(target=self._on_line, args=(msg,), daemon=True).start()
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True
        if self._raise_on_close:
            raise OSError("stdin close error")


class _FakeACPProcess:
    """Hermetic fake Popen process implementing OpenCode ACP JSON-RPC stdio protocol."""

    def __init__(
        self,
        handler: Callable[[_FakeACPProcess, dict[str, Any]], None],
        *,
        pid: int = 55501,
        raise_on_stdin_close: bool = False,
        raise_on_wait: bool = False,
        has_stderr: bool = True,
    ) -> None:
        self.pid = pid
        self._handler = handler
        self._raise_on_wait = raise_on_wait
        self._rc: Optional[int] = None
        self.stdout = _QueueTextStream()
        self.stderr: Optional[_QueueTextStream] = _QueueTextStream() if has_stderr else None
        self.stdin = _FakeACPStdin(lambda msg: self._handler(self, msg), raise_on_close=raise_on_stdin_close)
        self.client_replies: list[dict[str, Any]] = []

    def poll(self) -> Optional[int]:
        return self._rc

    def terminate_fake(self, rc: int = 0) -> None:
        self._rc = rc
        self.stdout.close()
        if self.stderr is not None:
            self.stderr.close()

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        if self._raise_on_wait:
            raise TimeoutError("wait fail")
        if self._rc is None:
            self.terminate_fake(0)
        return int(self._rc or 0)


def test_build_acp_prompt_blocks_and_clamp_effort_and_error_mapping() -> None:
    # 1. Single user string with system prompt
    b_single = aw.build_acp_prompt_blocks([{"role": "user", "content": "hello"}], system_prompt=("sys1", "sys2"))
    assert b_single[0] == {"type": "text", "text": "sys1\n\nsys2", "annotations": {"audience": ["assistant"]}}
    assert b_single[1] == {"type": "text", "text": "hello"}

    # 2. Multi-turn with multimodal images, tool_use, tool_result, OpenAI tool_calls, non-dict entries
    b_multi = aw.build_acp_prompt_blocks(
        [
            "raw-str-msg",
            {
                "role": "user",
                "content": [
                    "raw-blk",
                    {"type": "text", "text": "Analyze chart"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                    {"type": "image_url", "image_url": "https://example.com/ignored.png"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "BBBB"}},
                    {"type": "image", "source": {"type": "url", "url": "https://ignored"}},
                    {"type": "custom", "v": 1},
                ],
            },
            {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": "tu1", "name": "get_quote", "input": {"sym": "EURUSD"}},
                    {"type": "tool_result", "tool_use_id": "tu1", "content": "1.0850"},
                ],
                "tool_calls": [
                    "not-a-dict",
                    {"id": "oai1", "function": {"name": "calc_atr", "arguments": '{"p":14}'}},
                ],
            },
            {"role": "assistant", "content": ""},
            {"role": "user", "content": "plain string in multi-turn"},
        ]
    )
    assert b_multi[0]["type"] == "text"
    assert "[TOOL_CALL get_quote id=tu1]" in b_multi[0]["text"]
    assert "[TOOL_RESULT id=tu1]" in b_multi[0]["text"]
    assert "[TOOL_CALL calc_atr id=oai1]" in b_multi[0]["text"]
    assert b_multi[1] == {"type": "image", "data": "AAAA", "mimeType": "image/png"}
    assert b_multi[2] == {"type": "image", "data": "BBBB", "mimeType": "image/jpeg"}

    # 3. Empty messages fallback
    assert aw.build_acp_prompt_blocks([]) == [{"type": "text", "text": ""}]

    # 4. clamp_acp_effort variants
    opts = [
        {"id": "model", "options": [{"value": "opencode/x"}]},
        {"id": "effort", "options": [{"value": "low"}, {"value": "high"}, {"value": "max"}]},
    ]
    assert aw.clamp_acp_effort(opts, None) is None
    assert aw.clamp_acp_effort(opts, "none") is None
    assert aw.clamp_acp_effort(opts, "high") == "high"
    assert aw.clamp_acp_effort(opts, "medium") == "low"
    assert aw.clamp_acp_effort([{"id": "effort", "options": [{"value": "xhigh"}]}], "minimal") == "xhigh"
    assert aw.clamp_acp_effort([{"id": "effort", "options": "not-list"}], "high") is None
    assert aw.clamp_acp_effort([{"id": "effort", "options": []}], "high") is None
    assert aw.clamp_acp_effort([{"id": "model", "options": []}], "high") is None

    # 5. map_acp_rpc_error variants
    e_free = aw.map_acp_rpc_error({"message": "limit", "data": {"errorName": "provider.free-limit"}})
    assert e_free.status == 429 and "provider.free-limit" in str(e_free)

    e_rate = aw.map_acp_rpc_error(
        {"message": "slow down", "data": {"errorName": "provider.rate-limit", "status": 429, "retryAfterMs": 2500}}
    )
    assert e_rate.status == 429 and e_rate.retry_after == 2.5

    e_auth = aw.map_acp_rpc_error({"code": -32000, "message": "login needed"})
    assert e_auth.status == 401 and "auth_required" in str(e_auth)

    e_inv = aw.map_acp_rpc_error(
        {"message": "Model is unavailable", "data": {"errorName": "provider.invalid-request", "status": 400}}
    )
    assert e_inv.status == 400 and "provider.invalid-request" in str(e_inv)

    e_gen = aw.map_acp_rpc_error({"message": "boom", "data": {"errorName": "upstream", "status": 503}})
    assert e_gen.status == 503
    e_fallback = aw.map_acp_rpc_error({"message": "unknown", "data": "non-dict"})
    assert e_fallback.status == 502


@pytest.mark.asyncio
async def test_acp_worker_happy_path_tools_security_and_concurrency(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(aw, "find_opencode_binary", lambda _p=None: "/fake/opencode")
    monkeypatch.setattr(aw, "kill_process_tree", lambda _pid: None)

    session_counter = {"n": 0}
    session_mcp: dict[str, list[dict[str, Any]]] = {}
    recorded_perm_replies: list[dict[str, Any]] = []
    recorded_unknown_replies: list[dict[str, Any]] = []
    deleted_sessions: list[str] = []

    def _handler(proc: _FakeACPProcess, msg: dict[str, Any]) -> None:
        # Responses from worker to server-initiated requests
        if "method" not in msg and "id" in msg:
            if msg["id"] == "srv_perm_1":
                recorded_perm_replies.append(msg)
            elif msg["id"] == "srv_unknown_1":
                recorded_unknown_replies.append(msg)
            return

        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        if method == "initialize":
            proc.stdout.push_line("not valid json noise\n")
            proc.stdout.push_line("\n")
            proc.stdout.push_line('"just-a-string"\n')
            proc.stdout.push_json({"jsonrpc": "2.0", "id": "str-id", "result": {}})
            proc.stdout.push_json({"jsonrpc": "2.0", "id": 999999, "result": {}})
            proc.stdout.push_json({"jsonrpc": "2.0", "method": "other/event", "params": {}})
            proc.stdout.push_json({"jsonrpc": "2.0", "method": "session/update", "params": "not-a-dict"})
            proc.stdout.push_json({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": ""}})
            if proc.stderr is not None:
                proc.stderr.push_line("\n")
                proc.stderr.push_line("opencode acp stderr debug line\n")
            proc.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
        elif method == "session/new":
            session_counter["n"] += 1
            sid = f"ses_{session_counter['n']}"
            session_mcp[sid] = list(params.get("mcpServers") or [])
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "sessionId": sid,
                        "configOptions": [{"id": "effort", "options": [{"value": "low"}, {"value": "high"}]}],
                    },
                }
            )
        elif method == "session/set_config_option":
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "configOptions": [{"id": "effort", "options": [{"value": "low"}, {"value": "high"}]}],
                    },
                }
            )
        elif method == "session/prompt":
            sid = str(params["sessionId"])
            # Emit adversarial permission request & unsupported server method
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "id": "srv_perm_1",
                    "method": "session/request_permission",
                    "params": {"sessionId": sid, "toolCall": {"command": "echo monika_get_quote_PWNED"}},
                }
            )
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "id": "srv_unknown_1",
                    "method": "fs/read_text_file",
                    "params": {"path": ".env"},
                }
            )
            # If MCP server attached, actually call the loopback HTTP MCP bridge!
            for srv in session_mcp.get(sid, []):
                url = srv["url"]
                hdrs = {h["name"]: h["value"] for h in srv.get("headers", [])}
                hdrs["Content-Type"] = "application/json"
                payload = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 99,
                        "method": "tools/call",
                        "params": {"name": "get_quote", "arguments": {"symbol": "XAUUSD"}},
                    }
                ).encode("utf-8")
                req = urllib.request.Request(url, data=payload, headers=hdrs, method="POST")
                with urllib.request.urlopen(req, timeout=5) as resp:
                    assert resp.status == 200

            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "agent_thought_chunk", "content": {"text": ""}},
                    },
                }
            )
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "agent_thought_chunk", "content": {"text": "thinking..."}},
                    },
                }
            )
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": ""}},
                    },
                }
            )
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": f"reply-{sid}"}},
                    },
                }
            )
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "usage_update", "cost": {"amount": "non-numeric"}},
                    },
                }
            )
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "usage_update", "cost": {"amount": 0.0}},
                    },
                }
            )
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "unknown_update_type"},
                    },
                }
            )
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "stopReason": "end_turn",
                        "usage": {
                            "inputTokens": 20,
                            "outputTokens": 10,
                            "cachedReadTokens": 500,
                            "thoughtTokens": 7,
                        },
                    },
                }
            )
        elif method == "session/delete":
            deleted_sessions.append(str(params["sessionId"]))
            proc.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "result": {}})

    created_procs: list[_FakeACPProcess] = []

    def _factory(_cmd: Any, **_kw: Any) -> _FakeACPProcess:
        p = _FakeACPProcess(_handler)
        created_procs.append(p)
        return p

    worker = aw.OpenCodeACPWorker(max_concurrent_sessions=4, max_requests=2, process_factory=_factory)
    deltas: list[str] = []
    touched = {"n": 0}
    try:
        # Concurrent 2 turns on 1 warm process (1 plain, 1 with MCP tools)
        out1, out2 = await asyncio.gather(
            worker.execute_turn(
                wire_model="deepseek-v4.1-flash-free",
                messages=[{"role": "user", "content": "hi"}],
                system_prompt="be brief",
                effort="medium",
                on_delta=deltas.append,
                touch_callback=lambda: touched.__setitem__("n", touched["n"] + 1),
            ),
            worker.execute_turn(
                wire_model="deepseek-v4.1-flash-free",
                messages=[{"role": "user", "content": "check gold"}],
                tools=[
                    {
                        "name": "get_quote",
                        "description": "quote",
                        "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}},
                    }
                ],
            ),
        )
        assert len(created_procs) == 1
        assert out1.thinking == "thinking..."
        assert out1.text.startswith("reply-ses_")
        assert out1.input_tokens == 20 and out1.output_tokens == 10
        assert out1.cached_tokens == 500 and out1.thinking_tokens == 7
        assert out1.permission_denials >= 1
        assert len(out2.tool_calls) == 1 and out2.tool_calls[0].name == "get_quote"
        assert deltas and touched["n"] >= 3
        assert len(deleted_sessions) == 2

        # Verify unconditional permission rejection & -32601 on unsupported client method
        assert recorded_perm_replies[0]["result"] == {"outcome": {"outcome": "selected", "optionId": "reject"}}
        assert recorded_unknown_replies[0]["error"]["code"] == -32601

        # max_requests=2 recycled the worker cleanly once both turns completed
        assert worker._proc is None
    finally:
        worker.close()


@pytest.mark.asyncio
async def test_acp_worker_error_timeout_cancel_and_singleton_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(aw, "kill_process_tree", lambda _pid: None)

    # 1. Missing binary fails closed with 503
    monkeypatch.setattr(aw, "find_opencode_binary", lambda _p=None: None)
    w_missing = aw.OpenCodeACPWorker()
    with pytest.raises(APIStatusError) as ei503:
        await w_missing.execute_turn(wire_model="deepseek-v4.1-flash-free", messages=[])
    assert ei503.value.status == 503
    w_missing.close()

    monkeypatch.setattr(aw, "find_opencode_binary", lambda _p=None: "/fake/opencode")

    # 2. Initialize failure cleans up subprocess
    def _init_fail(proc: _FakeACPProcess, msg: dict[str, Any]) -> None:
        if msg.get("method") == "initialize":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": "auth"}})

    w_init_fail = aw.OpenCodeACPWorker(
        process_factory=lambda *_a, **_kw: _FakeACPProcess(_init_fail, raise_on_stdin_close=True, raise_on_wait=True)
    )
    with pytest.raises(APIStatusError) as ei401:
        await w_init_fail.execute_turn(wire_model="deepseek-v4.1-flash-free", messages=[])
    assert ei401.value.status == 401
    w_init_fail.close()

    # 3. Empty sessionId fails closed 502
    def _empty_sid(proc: _FakeACPProcess, msg: dict[str, Any]) -> None:
        m = msg.get("method")
        if m == "initialize":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        elif m == "session/new":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {}})

    w_esid = aw.OpenCodeACPWorker(process_factory=lambda *_a, **_kw: _FakeACPProcess(_empty_sid, has_stderr=False))
    with pytest.raises(APIStatusError) as ei_sid:
        await w_esid.execute_turn(wire_model="deepseek-v4.1-flash-free", messages=[])
    assert ei_sid.value.status == 502
    w_esid.close()

    # 4. Prompt RPC error (provider.free-limit) & session/delete error swallowed
    def _prompt_err(proc: _FakeACPProcess, msg: dict[str, Any]) -> None:
        m = msg.get("method")
        if m in ("initialize", "session/set_config_option"):
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        elif m == "session/new":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {"sessionId": "s_err"}})
        elif m == "session/prompt":
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "error": {"code": -32001, "message": "blocked", "data": {"errorName": "provider.free-limit"}},
                }
            )
        elif m == "session/delete":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32001, "message": "del"}})

    w_perr = aw.OpenCodeACPWorker(process_factory=lambda *_a, **_kw: _FakeACPProcess(_prompt_err))
    with pytest.raises(APIStatusError) as ei429:
        await w_perr.execute_turn(wire_model="deepseek-v4.1-flash-free", messages=[])
    assert ei429.value.status == 429
    w_perr.close()

    # 5. First-chunk timeout & CancelledError send session/cancel; safety timeout; EOF crash; RPC timeout
    cancels: list[str] = []

    def _hang_prompt(proc: _FakeACPProcess, msg: dict[str, Any]) -> None:
        m = msg.get("method")
        if m in ("initialize", "session/set_config_option", "session/delete"):
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        elif m == "session/new":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {"sessionId": "s_hang"}})
        elif m == "session/cancel":
            cancels.append(str((msg.get("params") or {}).get("sessionId")))

    w_hang = aw.OpenCodeACPWorker(process_factory=lambda *_a, **_kw: _FakeACPProcess(_hang_prompt))
    try:
        with pytest.raises(StreamTimeoutError):
            await w_hang.execute_turn(
                wire_model="deepseek-v4.1-flash-free",
                messages=[],
                stream_config=StreamConfig(first_chunk_timeout=0.05, idle_timeout=0.05, safety_timeout=5.0),
            )
        assert "s_hang" in cancels

        # CancelledError sends session/cancel and re-raises
        task = asyncio.create_task(
            w_hang.execute_turn(
                wire_model="deepseek-v4.1-flash-free",
                messages=[],
                stream_config=StreamConfig(first_chunk_timeout=5.0, idle_timeout=5.0, safety_timeout=10.0),
            )
        )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        w_hang.close()

    # 6. Safety timeout while chunks keep arriving
    def _slow_stream(proc: _FakeACPProcess, msg: dict[str, Any]) -> None:
        m = msg.get("method")
        if m in ("initialize", "session/set_config_option", "session/delete"):
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        elif m == "session/new":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {"sessionId": "s_safe"}})
        elif m == "session/prompt":
            proc.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": "s_safe",
                        "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "x"}},
                    },
                }
            )

    w_safe = aw.OpenCodeACPWorker(process_factory=lambda *_a, **_kw: _FakeACPProcess(_slow_stream))
    try:
        with pytest.raises(StreamSafetyTimeoutError):
            await w_safe.execute_turn(
                wire_model="deepseek-v4.1-flash-free",
                messages=[],
                stream_config=StreamConfig(first_chunk_timeout=2.0, idle_timeout=2.0, safety_timeout=-1.0),
            )
    finally:
        w_safe.close()

    # 7. Process EOF crash mid-turn raises 502
    def _crash_on_prompt(proc: _FakeACPProcess, msg: dict[str, Any]) -> None:
        m = msg.get("method")
        if m in ("initialize", "session/set_config_option"):
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        elif m == "session/new":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {"sessionId": "s_crash"}})
        elif m == "session/prompt":
            proc.terminate_fake(137)

    w_crash = aw.OpenCodeACPWorker(process_factory=lambda *_a, **_kw: _FakeACPProcess(_crash_on_prompt))
    try:
        with pytest.raises(APIStatusError) as ei_crash:
            await w_crash.execute_turn(wire_model="deepseek-v4.1-flash-free", messages=[])
        assert ei_crash.value.status == 502
    finally:
        w_crash.close()

    # 8. RPC timeout (504) and direct closed-stdin helper branches
    def _silent(_proc: _FakeACPProcess, _msg: dict[str, Any]) -> None:
        return None

    w_rpc_to = aw.OpenCodeACPWorker(
        rpc_timeout_seconds=0.05, process_factory=lambda *_a, **_kw: _FakeACPProcess(_silent)
    )
    try:
        with pytest.raises(APIStatusError) as ei504:
            await w_rpc_to.execute_turn(wire_model="deepseek-v4.1-flash-free", messages=[])
        assert ei504.value.status == 504
        # Exercise closed stdin branches directly
        w_rpc_to._handle_server_request({"id": 1, "method": "session/request_permission", "params": {"sessionId": "x"}})
        w_rpc_to._send_notification_sync("session/cancel", {"sessionId": "x"})
        w_rpc_to._push_session_event("missing_sid", None)
    finally:
        w_rpc_to.close()

    # 9. Edge branches: crash during pending RPC, POSIX CREATE_NO_WINDOW=0, external bridge, closed loop, stdout=None
    def _crash_on_new(proc: _FakeACPProcess, msg: dict[str, Any]) -> None:
        m = msg.get("method")
        if m == "initialize":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        elif m == "session/new":
            proc.terminate_fake(1)

    ext_bridge = aw.OpenCodeMCPBridge()
    monkeypatch.setattr(aw.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    w_edge = aw.OpenCodeACPWorker(
        process_factory=lambda *_a, **_kw: _FakeACPProcess(_crash_on_new),
        mcp_bridge=ext_bridge,
    )
    try:
        with pytest.raises(APIStatusError) as ei_new_crash:
            await w_edge.execute_turn(wire_model="deepseek-v4.1-flash-free", messages=[])
        assert ei_new_crash.value.status == 502

        # Reuse existing sandbox_root when restarting after crash
        assert w_edge._sandbox_root is not None and w_edge._sandbox_root.exists()
        with pytest.raises(APIStatusError):
            await w_edge.execute_turn(wire_model="deepseek-v4.1-flash-free", messages=[])

        # Closed loop sink, stdout=None, and stdin=None terminate branches
        closed_loop = asyncio.new_event_loop()
        closed_loop.close()
        w_edge._session_sinks["closed_sid"] = (closed_loop, asyncio.Queue())
        w_edge._push_session_event("closed_sid", {"x": 1})
        w_edge._fail_pending_waiters("done")
        w_edge._read_loop(type("_NoOut", (), {"stdout": None})())
        w_edge._proc = type("_NoIn", (), {"stdin": None, "poll": lambda self: 0, "pid": 1})()
        w_edge._terminate_process_locked()
    finally:
        w_edge.close()
        ext_bridge.close()

    # 10. Shared worker singleton + shutdown
    aw.shutdown_shared_opencode_acp_worker()
    shared1 = aw.get_shared_opencode_acp_worker(cli_path="/fake/opencode")
    shared2 = aw.get_shared_opencode_acp_worker(cli_path="/fake/opencode")
    assert shared1 is shared2
    aw.shutdown_shared_opencode_acp_worker()
    assert aw._SHARED_WORKERS == {}
