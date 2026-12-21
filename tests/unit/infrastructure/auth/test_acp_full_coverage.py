"""Comprehensive unit tests for acp_worker.py and acp_server.py achieving 100% stmt+branch coverage."""

from __future__ import annotations

import collections
import io
import json
from pathlib import Path
import queue
import runpy
import time
from typing import Any

import pytest

import monika.infrastructure.auth.acp_protocol as acp_proto
import monika.infrastructure.auth.acp_server as acp_srv
import monika.infrastructure.auth.acp_worker as acp_wkr


class _MemProc:
    """Minimal controllable subprocess stand-in for deterministic worker unit tests."""

    def __init__(
        self,
        *,
        pid: int = 7777,
        stdin: Any = None,
        stdout: Any = None,
        stderr: Any = None,
        rc: int | None = None,
        wait_exc: Exception | None = None,
    ) -> None:
        self.pid = pid
        self.stdin = stdin if stdin is not None else io.StringIO()
        self.stdout = stdout
        self.stderr = stderr
        self._rc = rc
        self._wait_exc = wait_exc
        self.written: list[dict[str, Any]] = []

    def poll(self) -> int | None:
        return self._rc

    def wait(self, timeout: float | None = None) -> int:
        if self._wait_exc is not None:
            raise self._wait_exc
        self._rc = 0
        return 0


def test_acp_worker_spawn_stdio_and_error_mapping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = acp_proto.BridgeState()
    worker = acp_wkr.AntigravityACPWorker(state, max_requests=2)

    # _server_hook fallback when module missing from sys.modules
    saved_srv = acp_wkr.sys.modules.pop("monika.infrastructure.auth.acp_server", None)
    try:
        assert acp_wkr._server_hook("nonexistent_hook", "fb") == "fb"
    finally:
        if saved_srv is not None:
            acp_wkr.sys.modules["monika.infrastructure.auth.acp_server"] = saved_srv

    # _spawn_process: no agy binary -> 503
    monkeypatch.setattr(acp_srv, "find_agy_binary", lambda: None)
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei:
        worker._spawn_process()
    assert ei.value.http_status == 503

    # _spawn_process on linux
    fake_agy = tmp_path / "agy"
    fake_agy.write_text("x", encoding="utf-8")
    monkeypatch.setattr(acp_srv, "find_agy_binary", lambda: fake_agy)
    monkeypatch.setattr(acp_srv, "ensure_isolated_gemini_dir", lambda: tmp_path / "gem")
    monkeypatch.setattr(acp_srv, "ensure_isolated_sandbox_dir", lambda: tmp_path / "sbx")
    monkeypatch.setattr(acp_srv, "build_clean_agy_env", lambda: {"PATH": "/bin"})
    monkeypatch.setattr(acp_wkr.sys, "platform", "linux")
    fake_proc = _MemProc(stdout=iter([]), stderr=iter(["warn line\n", "\n"]))
    monkeypatch.setattr(acp_srv.subprocess, "Popen", lambda *_a, **_kw: fake_proc)
    proc, epoch = worker._spawn_process()
    assert proc is fake_proc and epoch == 1
    monkeypatch.setattr(acp_srv, "_kill_process_tree", lambda _pid: None)
    worker.shutdown()

    # _write_jsonrpc: stdin None & exited proc
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_stdin:
        p_no_in = _MemProc()
        p_no_in.stdin = None
        worker._write_jsonrpc(p_no_in, {"a": 1})  # type: ignore[arg-type]
    assert ei_stdin.value.http_status == 502

    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_dead:
        worker._write_jsonrpc(_MemProc(rc=1), {"a": 1})
    assert ei_dead.value.http_status == 502

    # _stdout_reader_loop: None stdout, blank/non-JSON/non-dict, permission without sid, unknown id, update without sid, exception
    worker._stdout_reader_loop(_MemProc(stdout=None), 99)  # type: ignore[arg-type]

    class _ExplodingStdout:
        def __iter__(self) -> _ExplodingStdout:
            return self

        def __next__(self) -> str:
            raise OSError("pipe broken")

    lines = [
        "\n",
        "not-json\n",
        "[1, 2]\n",
        json.dumps({"jsonrpc": "2.0", "id": 10, "method": "session/request_permission", "params": {}}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 11, "method": "unknown/method", "params": {}}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 999, "result": {}}) + "\n",
        json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {}}) + "\n",
        json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "unknown_sid"}}) + "\n",
        json.dumps({"jsonrpc": "2.0", "method": "other/notify", "params": {}}) + "\n",
    ]
    p_lines = _MemProc(stdout=iter(lines))
    # Make _write_jsonrpc fail on _handle_server_request to cover its except branches
    monkeypatch.setattr(worker, "_write_jsonrpc", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("write fail")))
    worker._stdout_reader_loop(p_lines, worker._epoch)
    worker._stdout_reader_loop(_MemProc(stdout=_ExplodingStdout()), worker._epoch)  # type: ignore[arg-type]

    # _stderr_drainer_loop: None & exploding stderr
    worker._stderr_drainer_loop(_MemProc(stderr=None), 1)  # type: ignore[arg-type]
    worker._stderr_drainer_loop(_MemProc(stderr=_ExplodingStdout()), 1)  # type: ignore[arg-type]

    # _handle_server_request permission write error + unsupported write error
    worker._handle_server_request(
        _MemProc(),  # type: ignore[arg-type]
        {"id": 1, "method": "session/request_permission", "params": {"sessionId": "s1", "options": "bad"}},
    )
    worker._handle_server_request(_MemProc(), {"id": 2, "method": "bad/method", "params": {}})  # type: ignore[arg-type]

    # _fail_waiters_for_epoch with stale epoch vs active waiters
    stale_q: queue.Queue[dict[str, Any]] = queue.Queue()
    worker._pending_rpc[1234] = stale_q
    worker._fail_waiters_for_epoch(worker._epoch + 500)
    assert stale_q.empty()
    turn_q: queue.Queue[tuple[str, Any]] = queue.Queue()
    worker._turn_queues["s_eof"] = turn_q
    worker._fail_waiters_for_epoch(worker._epoch)
    assert not stale_q.empty() and turn_q.get_nowait()[0] == "eof"

    # _call_rpc timeout and rpc error
    monkeypatch.setattr(worker, "_write_jsonrpc", lambda *_a, **_kw: None)
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_to:
        worker._call_rpc(_MemProc(), "initialize", {}, timeout=0.01)  # type: ignore[arg-type]
    assert ei_to.value.http_status == 504

    orig_next_id = worker._next_id()
    pending_err_q: queue.Queue[dict[str, Any]] = queue.Queue()
    pending_err_q.put({"id": orig_next_id + 1, "error": {"message": "bad upstream"}})

    def _inject_err_resp(_p: Any, payload: dict[str, Any]) -> None:
        worker._pending_rpc[payload["id"]].put({"error": {"message": "bad upstream"}})

    monkeypatch.setattr(worker, "_write_jsonrpc", _inject_err_resp)
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_rpc_err:
        worker._call_rpc(_MemProc(), "initialize", {}, timeout=1.0)  # type: ignore[arg-type]
    assert ei_rpc_err.value.http_status == 502

    # _map_rpc_error all branches
    assert worker._map_rpc_error({"message": "unauthenticated"}, "gemini-4-argon").http_status == 401
    assert worker._map_rpc_error({"message": "PERMISSION_DENIED"}, "gemini-4-argon").http_status == 403
    assert worker._map_rpc_error({"message": "RESOURCE_EXHAUSTED resets in 40s"}, "gemini-4-argon").http_status == 429
    assert worker._map_rpc_error({"message": "deadline_exceeded"}, "gemini-4-argon").http_status == 504
    assert worker._map_rpc_error("raw string error", None).http_status == 502


def test_acp_worker_lifecycle_probe_and_run_turn_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = acp_proto.BridgeState()
    worker = acp_wkr.AntigravityACPWorker(state, max_requests=1)

    # ensure_ready when active_turns > 0 and recycle needed
    p_alive = _MemProc(rc=None)
    worker._proc = p_alive  # type: ignore[assignment]
    worker._initialized = True
    worker._requests_served = 1
    worker._active_turns = 1
    res_rec = worker.ensure_ready(probe_auth=False)
    assert worker._recycle_pending is True and "authenticated" in res_rec

    # ensure_ready when need_spawn=True and active_turns > 0 and proc alive
    worker._initialized = False
    worker._recycle_pending = False
    res_rec2 = worker.ensure_ready(probe_auth=False)
    assert worker._recycle_pending is True and "authenticated" in res_rec2

    # ensure_ready when probe_auth=False after spawn
    worker._active_turns = 0

    def _spawn_set(*_a: Any, **_kw: Any) -> tuple[Any, int]:
        worker._proc = p_alive  # type: ignore[assignment]
        return p_alive, 2

    monkeypatch.setattr(worker, "_spawn_process", _spawn_set)
    monkeypatch.setattr(worker, "_call_rpc", lambda *_a, **_kw: {"protocolVersion": 1})
    assert worker.ensure_ready(probe_auth=False) == {"protocolVersion": 1}

    # ensure_ready when probe_auth=False with already initialized proc (no respawn)
    p_alive_fresh = _MemProc(rc=None)
    worker._proc = p_alive_fresh  # type: ignore[assignment]
    worker._initialized = True
    worker._requests_served = 0
    worker._recycle_pending = False
    assert worker.ensure_ready(probe_auth=False) == {"authenticated": state.authenticated, "tier": state.tier}

    # ensure_ready when _requests_served >= _max_requests and active_turns == 0 -> shutdown & respawn
    worker._requests_served = 1
    assert worker.ensure_ready(probe_auth=False) == {"protocolVersion": 1}

    # ensure_ready when probe_auth=True with live initialized proc
    worker._proc = _MemProc(rc=None)  # type: ignore[assignment]
    worker._initialized = True
    worker._requests_served = 0
    worker._recycle_pending = False
    orig_probe = worker.probe_auth_session
    monkeypatch.setattr(worker, "probe_auth_session", lambda: {"authenticated": True})
    assert worker.ensure_ready(probe_auth=True)["authenticated"] is True
    monkeypatch.setattr(worker, "probe_auth_session", orig_probe)

    # ensure_ready with _proc=None after spawn when probe_auth=True -> 503
    def _clear_proc(*_a: Any, **_kw: Any) -> tuple[Any, int]:
        worker._proc = None
        return p_alive, 3

    worker._initialized = False
    monkeypatch.setattr(worker, "_spawn_process", _clear_proc)
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_503:
        worker.ensure_ready(probe_auth=True)
    assert ei_503.value.http_status == 503

    # _enter_active_turn timeout waiting on _recycle_pending (waits once, then times out)
    worker._proc = _MemProc(rc=None)  # type: ignore[assignment]
    worker._initialized = True
    worker._requests_served = 1
    worker._active_turns = 1
    worker._recycle_pending = True
    drain_calls = {"n": 0}

    def _mono_drain() -> float:
        drain_calls["n"] += 1
        return 0.0 if drain_calls["n"] <= 2 else 20.0

    monkeypatch.setattr(acp_wkr.time, "monotonic", _mono_drain)
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_drain:
        worker._enter_active_turn(timeout_sec=1.0)
    assert ei_drain.value.http_status == 429

    # _enter_active_turn when ensure_ready leaves valid proc vs dead proc
    worker._active_turns = 0
    worker._recycle_pending = True
    monkeypatch.setattr(acp_wkr.time, "monotonic", time.monotonic)
    monkeypatch.setattr(worker, "ensure_ready", lambda probe_auth=False: {})
    worker._proc = _MemProc(rc=None)  # type: ignore[assignment]
    entered_p, _ = worker._enter_active_turn(timeout_sec=1.0)
    assert entered_p is worker._proc
    worker._exit_active_turn()

    worker._recycle_pending = True
    worker._proc = None
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_dead_enter:
        worker._enter_active_turn(timeout_sec=1.0)
    assert ei_dead_enter.value.http_status == 503

    # _exit_active_turn when still > 0
    worker._active_turns = 2
    worker._exit_active_turn()
    assert worker.active_turns_count() == 1
    worker._exit_active_turn()
    assert worker.active_turns_count() == 0

    # recycle_if_epoch branches
    worker._epoch = 10
    worker._active_turns = 1
    worker.recycle_if_epoch(999)  # mismatch
    worker.recycle_if_epoch(10)
    assert worker._recycle_pending is True
    worker._active_turns = 0
    worker.recycle_if_epoch(10)

    # shutdown with stdin=None and with stdin close error, wait error, kill hook
    no_stdin_p = _MemProc(rc=0)
    no_stdin_p.stdin = None
    worker._proc = no_stdin_p  # type: ignore[assignment]
    worker.shutdown()

    class _BadStdin:
        def close(self) -> None:
            raise OSError("close err")

    bad_stdin = _MemProc(rc=None, stdin=_BadStdin(), wait_exc=RuntimeError("wait timeout"))
    worker._proc = bad_stdin  # type: ignore[assignment]
    monkeypatch.setattr(acp_srv, "_kill_process_tree", lambda _pid: None)
    worker.shutdown()
    assert worker._proc is None

    # probe_auth_session: empty sid + session/close exception + 401 error
    monkeypatch.setattr(acp_srv, "get_antigravity_sandbox_dir", lambda: tmp_path / "sbx")
    monkeypatch.setattr(acp_srv, "ensure_isolated_sandbox_dir", lambda *_a: tmp_path / "sbx")
    monkeypatch.setattr(acp_srv, "get_antigravity_gemini_dir", lambda: tmp_path / "gem")
    monkeypatch.setattr(worker, "_enter_active_turn", lambda timeout_sec=15.0: (p_alive, 1))

    monkeypatch.setattr(worker, "_call_rpc", lambda *_a, **_kw: {"sessionId": ""})
    assert worker.probe_auth_session()["authenticated"] is False

    def _probe_rpc(_proc: Any, method: str, *_a: Any, **_kw: Any) -> dict[str, Any]:
        if method == "session/new":
            return {"sessionId": "sid_p", "models": {"availableModels": [{"modelId": "m1"}]}}
        raise RuntimeError("close fail")

    monkeypatch.setattr(worker, "_call_rpc", _probe_rpc)
    p_res = worker.probe_auth_session()
    assert p_res["authenticated"] is True and p_res["available_models"] == ["m1"]

    def _probe_401(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise acp_proto.BridgeUpstreamError(401, "unauth")

    monkeypatch.setattr(worker, "_call_rpc", _probe_401)
    with pytest.raises(acp_proto.BridgeUpstreamError):
        worker.probe_auth_session()
    assert state.authenticated is False

    monkeypatch.setattr(
        worker,
        "_call_rpc",
        lambda *_a, **_kw: (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(502, "bad gw")),
    )
    with pytest.raises(acp_proto.BridgeUpstreamError):
        worker.probe_auth_session()

    # run_turn branches
    # 1. Empty sessionId -> 502
    monkeypatch.setattr(worker, "_call_rpc", lambda *_a, **_kw: {"sessionId": ""})
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_empty_sid:
        worker.run_turn("gemini-4-argon-high", [{"type": "text", "text": "hi"}], timeout_sec=5.0)
    assert ei_empty_sid.value.http_status == 502

    # 2. prompt error + 5xx dead proc recycle + close exception with dead proc + 429 on live proc
    p_dying = _MemProc(rc=None)
    monkeypatch.setattr(worker, "_enter_active_turn", lambda timeout_sec=15.0: (p_dying, worker._epoch))

    def _rpc_new_ok(_proc: Any, method: str, *_a: Any, **_kw: Any) -> dict[str, Any]:
        if method == "session/new":
            return {"sessionId": "s_err"}
        if method == "session/close":
            raise OSError("proc gone")
        return {}

    monkeypatch.setattr(worker, "_call_rpc", _rpc_new_ok)
    monkeypatch.setattr(worker, "_write_jsonrpc", lambda *_a, **_kw: None)

    def _collect_err(*_a: Any, **_kw: Any) -> dict[str, Any]:
        p_dying._rc = 1
        return {"error": {"message": "internal error"}, "_text_parts": [], "_thought_parts": []}

    orig_collect = worker._collect_turn_events
    monkeypatch.setattr(worker, "_collect_turn_events", _collect_err)
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_502:
        worker.run_turn("gemini-4-argon-high", [], timeout_sec=5.0)
    assert ei_502.value.http_status == 502 and worker._recycle_pending is True

    # 2b. run_turn succeeds with non-dict result and hits max_requests recycle
    p_ok_rec = _MemProc(rc=None)
    worker._requests_served = 0
    worker._max_requests = 1
    monkeypatch.setattr(worker, "_enter_active_turn", lambda timeout_sec=15.0: (p_ok_rec, worker._epoch))
    monkeypatch.setattr(
        worker,
        "_call_rpc",
        lambda _p, m, *_a, **_kw: (
            {"sessionId": "s_ok", "_meta": {"antigravity": {"tier": {"name": "Pro"}}}} if m == "session/new" else {}
        ),
    )
    monkeypatch.setattr(
        worker,
        "_collect_turn_events",
        lambda *_a, **_kw: {"result": "not-dict", "_text_parts": ["hi"], "_thought_parts": []},
    )
    ok_turn = worker.run_turn("gemini-4-argon-high", [], timeout_sec=5.0)
    assert ok_turn.text == "hi" and worker._recycle_pending is True

    # 2b2. session/close raises while proc alive vs proc died (same epoch vs epoch changed)
    def _close_fails(alive_proc: _MemProc, kill_on_close: bool, bump_epoch: bool) -> Any:
        def _rpc(_p: Any, m: str, *_a: Any, **_kw: Any) -> dict[str, Any]:
            if m == "session/new":
                return {"sessionId": "s_close"}
            if m == "session/close":
                if kill_on_close:
                    alive_proc._rc = 1
                if bump_epoch:
                    worker._epoch += 1
                raise OSError("close failed")
            return {}

        return _rpc

    for kill_on_close, bump_epoch in [(False, False), (True, False), (True, True)]:
        p_cf = _MemProc(rc=None)
        worker._recycle_pending = False
        monkeypatch.setattr(worker, "_enter_active_turn", lambda timeout_sec=15.0, p=p_cf: (p, worker._epoch))
        monkeypatch.setattr(worker, "_call_rpc", _close_fails(p_cf, kill_on_close, bump_epoch))
        worker.run_turn("gemini-4-argon-high", [], timeout_sec=5.0)

    # 2c. 429 BridgeUpstreamError on still-alive proc does not set recycle_pending
    monkeypatch.setattr(worker, "_enter_active_turn", lambda timeout_sec=15.0: (p_ok_rec, worker._epoch))
    monkeypatch.setattr(
        worker,
        "_call_rpc",
        lambda _p, m, *_a, **_kw: {"sessionId": "s_429"} if m == "session/new" else {},
    )
    worker._recycle_pending = False
    monkeypatch.setattr(
        worker,
        "_collect_turn_events",
        lambda *_a, **_kw: (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(429, "limit")),
    )
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_429_live:
        worker.run_turn("gemini-4-argon-high", [], timeout_sec=5.0)
    assert ei_429_live.value.http_status == 429 and worker._recycle_pending is False

    # 3. Generic exception in run_turn -> wrapped in BridgeUpstreamError(502), on live vs dead proc vs epoch mismatch
    p_alive2 = _MemProc(rc=None)
    monkeypatch.setattr(worker, "_enter_active_turn", lambda timeout_sec=15.0: (p_alive2, worker._epoch))
    monkeypatch.setattr(worker, "_write_jsonrpc", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("non-os")))
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_wrap_live:
        worker.run_turn("gemini-4-argon-high", [], timeout_sec=5.0)
    assert ei_wrap_live.value.http_status == 502

    def _epoch_bump_err(*_a: Any, **_kw: Any) -> None:
        worker._epoch += 1
        raise ValueError("epoch mismatch")

    monkeypatch.setattr(worker, "_write_jsonrpc", _epoch_bump_err)
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_wrap_ep:
        worker.run_turn("gemini-4-argon-high", [], timeout_sec=5.0)
    assert ei_wrap_ep.value.http_status == 502

    monkeypatch.setattr(worker, "_write_jsonrpc", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("broken")))
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_wrap:
        worker.run_turn("gemini-4-argon-high", [], timeout_sec=5.0)
    assert ei_wrap.value.http_status == 502

    # 4. _collect_turn_events: disconnect, timeout, proc exited, eof, thought+text, rpc
    monkeypatch.setattr(worker, "_collect_turn_events", orig_collect)
    tq: queue.Queue[tuple[str, Any]] = queue.Queue()
    cancelled: list[str] = []
    monkeypatch.setattr(worker, "_cancel_session", lambda _p, sid: cancelled.append(sid))

    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_disc:
        worker._collect_turn_events(p_alive2, "s1", tq, 5.0, lambda: True, None)  # type: ignore[arg-type]
    assert ei_disc.value.http_status == 499 and cancelled == ["s1"]

    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_tmo:
        tmo_calls = {"n": 0}

        def _mono_tmo() -> float:
            tmo_calls["n"] += 1
            return 0.0 if tmo_calls["n"] == 1 else 100.0

        monkeypatch.setattr(acp_wkr.time, "monotonic", _mono_tmo)
        worker._collect_turn_events(p_alive2, "s2", tq, 1.0, None, None)  # type: ignore[arg-type]
    assert ei_tmo.value.http_status == 504

    monkeypatch.setattr(acp_wkr.time, "monotonic", time.monotonic)
    p_dead2 = _MemProc(rc=1)
    # queue.Empty when proc exited -> raise 502
    orig_get = tq.get
    monkeypatch.setattr(tq, "get", lambda timeout=0.2: (_ for _ in ()).throw(queue.Empty()))
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_exited:
        worker._collect_turn_events(p_dead2, "s3", tq, 5.0, None, None)  # type: ignore[arg-type]
    assert ei_exited.value.http_status == 502
    monkeypatch.setattr(tq, "get", orig_get)

    tq_eof: queue.Queue[tuple[str, Any]] = queue.Queue()
    tq_eof.put(("eof", None))
    with pytest.raises(acp_proto.BridgeUpstreamError):
        worker._collect_turn_events(p_alive2, "s4", tq_eof, 5.0, None, None)  # type: ignore[arg-type]

    tq_mix = queue.Queue()
    tq_mix.put(("other", None))
    tq_mix.put(("update", {"update": {"sessionUpdate": "unknown_kind", "content": {"text": "x"}}}))
    tq_mix.put(("update", {"update": {"sessionUpdate": "agent_thought_chunk", "content": {"text": "hmm"}}}))
    tq_mix.put(("update", {"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "ok"}}}))
    tq_mix.put(("rpc", {"result": {"stopReason": "end_turn"}}))
    emitted: list[tuple[str, str]] = []
    collected = worker._collect_turn_events(
        p_alive2,
        "s5",
        tq_mix,
        5.0,
        None,
        lambda k, t: emitted.append((k, t)),  # type: ignore[arg-type]
    )
    assert collected["_thought_parts"] == ["hmm"] and collected["_text_parts"] == ["ok"]
    assert emitted == [("reasoning", "hmm"), ("content", "ok")]

    # _emit_stream_chunk socket error -> 499
    with pytest.raises(acp_proto.BridgeUpstreamError) as ei_sock:
        worker._emit_stream_chunk(
            p_alive2,
            "s6",
            lambda _k, _t: (_ for _ in ()).throw(BrokenPipeError("closed")),
            "content",
            "x",  # type: ignore[arg-type]
        )
    assert ei_sock.value.http_status == 499

    # Real _cancel_session exception swallow
    worker_real = acp_wkr.AntigravityACPWorker(state)
    worker_real._cancel_session(_MemProc(rc=1), "s7")  # type: ignore[arg-type]


def _make_handler_instance(
    *,
    path: str = "/v1/chat/completions",
    headers: dict[str, str] | None = None,
    body: bytes = b"",
    conn: Any = None,
) -> tuple[acp_srv.AntigravityBridgeHandler, io.BytesIO]:
    h = acp_srv.AntigravityBridgeHandler.__new__(acp_srv.AntigravityBridgeHandler)
    h.path = path
    h.request_version = "HTTP/1.1"
    h.requestline = f"POST {path} HTTP/1.1"
    h.client_address = ("127.0.0.1", 12345)
    h.headers = collections.UserDict(headers or {})  # type: ignore[assignment]
    # BaseHTTPRequestHandler uses email.message.Message-like .get()
    hdr_dict = {k.lower(): v for k, v in (headers or {}).items()}

    class _Hdr:
        def get(self, k: str, default: Any = None) -> Any:
            return hdr_dict.get(k.lower(), default)

    h.headers = _Hdr()  # type: ignore[assignment]
    h.rfile = io.BytesIO(body)
    h.wfile = io.BytesIO()
    h.connection = conn
    h._headers_buffer = []  # type: ignore[attr-defined]
    h.responses_sent: list[int] = []  # type: ignore[attr-defined]

    def _send_response(code: int, message: str | None = None) -> None:
        h.responses_sent.append(code)  # type: ignore[attr-defined]

    h.send_response = _send_response  # type: ignore[method-assign]
    h.send_header = lambda _k, _v: None  # type: ignore[method-assign]
    h.end_headers = lambda: None  # type: ignore[method-assign]
    return h, h.wfile


def test_acp_server_handler_error_and_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # _apply_model_cooldown global branch
    monkeypatch.setattr(acp_srv, "_STATE", acp_proto.BridgeState())
    assert acp_srv._apply_model_cooldown(None, 20) == 20
    assert acp_srv._STATE.global_cooldown_until > 0

    # _send_json OSError swallow
    h, wbuf = _make_handler_instance()
    monkeypatch.setattr(wbuf, "write", lambda _b: (_ for _ in ()).throw(BrokenPipeError("pipe")))
    h._send_json(200, {"ok": True})

    # _drain_request_body bad Content-Length and zero Content-Length
    h_drain, _ = _make_handler_instance(headers={"Content-Length": "bad"})
    h_drain._drain_request_body()
    h_drain0, _ = _make_handler_instance(headers={"Content-Length": "0"})
    h_drain0._drain_request_body()

    # _check_bearer_auth when _BRIDGE_AUTH_TOKEN is set
    monkeypatch.setattr(acp_srv, "_BRIDGE_AUTH_TOKEN", "secret-tok")
    h_noauth, w_noauth = _make_handler_instance(headers={"Content-Length": "2"}, body=b"{}")
    assert h_noauth._check_bearer_auth() is False and h_noauth.responses_sent == [401]  # type: ignore[attr-defined]
    h_badauth, _ = _make_handler_instance(headers={"Authorization": "Bearer wrong", "Content-Length": "2"}, body=b"{}")
    assert h_badauth._check_bearer_auth() is False and h_badauth.responses_sent == [401]  # type: ignore[attr-defined]
    h_okauth, _ = _make_handler_instance(headers={"Authorization": "Bearer secret-tok"})
    assert h_okauth._check_bearer_auth() is True
    monkeypatch.setattr(acp_srv, "_BRIDGE_AUTH_TOKEN", None)

    # _read_json_body error cases: missing CL, invalid CL, negative CL, oversized CL, bad JSON, non-dict JSON
    for hdrs, body_b, expected_code in [
        ({}, b"", 411),
        ({"Content-Length": "abc"}, b"", 400),
        ({"Content-Length": "0"}, b"", 400),
        ({"Content-Length": str(acp_proto.MAX_BODY_BYTES + 1)}, b"", 413),
        ({"Content-Length": "3"}, b"{x!", 400),
        ({"Content-Length": "5"}, b"[1,2]", 400),
    ]:
        hb, _ = _make_handler_instance(headers=hdrs, body=body_b)
        assert hb._read_json_body() is None
        assert hb.responses_sent == [expected_code]  # type: ignore[attr-defined]

    # _is_client_disconnected branches
    h_noconn, _ = _make_handler_instance(conn=None)
    assert h_noconn._is_client_disconnected() is False

    class _FakeSock:
        def __init__(self, data: bytes | Exception) -> None:
            self._data = data

        def recv(self, _n: int, _flags: int = 0) -> bytes:
            if isinstance(self._data, Exception):
                raise self._data
            return self._data

    monkeypatch.setattr(acp_srv.select, "select", lambda *_a: ([_FakeSock(b"x")], [], []))
    h_nonempty, _ = _make_handler_instance(conn=_FakeSock(b"x"))
    assert h_nonempty._is_client_disconnected() is False
    monkeypatch.setattr(acp_srv.select, "select", lambda *_a: ([_FakeSock(b"")], [], []))
    h_eof, _ = _make_handler_instance(conn=_FakeSock(b""))
    assert h_eof._is_client_disconnected() is True
    monkeypatch.setattr(acp_srv.select, "select", lambda *_a: (_ for _ in ()).throw(OSError("bad fd")))
    assert h_eof._is_client_disconnected() is True
    monkeypatch.setattr(acp_srv.select, "select", lambda *_a: ([], [], []))
    assert h_eof._is_client_disconnected() is False

    # do_GET: /v1/models and 404
    h_mod, w_mod = _make_handler_instance(path="/v1/models")
    h_mod.do_GET()
    assert b"model" in w_mod.getvalue()
    h_404g, _ = _make_handler_instance(path="/unknown")
    h_404g.do_GET()
    assert h_404g.responses_sent == [404]  # type: ignore[attr-defined]

    # do_POST: /v1/auth/verify auth fail, ok, error; 404; bad body; empty messages; saturated admission; slot fail; cooldown wait
    monkeypatch.setattr(acp_srv, "_BRIDGE_AUTH_TOKEN", "tok")
    h_vfail, _ = _make_handler_instance(path="/v1/auth/verify")
    h_vfail.do_POST()
    assert h_vfail.responses_sent == [401]  # type: ignore[attr-defined]
    monkeypatch.setattr(acp_srv, "_BRIDGE_AUTH_TOKEN", None)

    monkeypatch.setattr(acp_srv._WORKER, "probe_auth_session", lambda: {"authenticated": True})
    h_vok, _ = _make_handler_instance(path="/v1/auth/verify")
    h_vok.do_POST()
    assert h_vok.responses_sent == [200]  # type: ignore[attr-defined]

    monkeypatch.setattr(
        acp_srv._WORKER,
        "probe_auth_session",
        lambda: (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(503, "no agy")),
    )
    h_verr, _ = _make_handler_instance(path="/v1/auth/verify")
    h_verr.do_POST()
    assert h_verr.responses_sent == [503]  # type: ignore[attr-defined]

    h_404p, _ = _make_handler_instance(path="/nope")
    h_404p.do_POST()
    assert h_404p.responses_sent == [404]  # type: ignore[attr-defined]

    h_badbody, _ = _make_handler_instance(path="/v1/chat/completions", headers={})
    h_badbody.do_POST()
    assert h_badbody.responses_sent == [411]  # type: ignore[attr-defined]

    empty_msg_b = json.dumps({"messages": []}).encode("utf-8")
    h_empty, _ = _make_handler_instance(
        path="/v1/chat/completions", headers={"Content-Length": str(len(empty_msg_b))}, body=empty_msg_b
    )
    h_empty.do_POST()
    assert h_empty.responses_sent == [400]  # type: ignore[attr-defined]

    # Saturated admission_sem
    valid_b = json.dumps({"messages": [{"role": "user", "content": "hi"}]}).encode("utf-8")
    while acp_srv._STATE.admission_sem.acquire(blocking=False):
        pass
    h_sat, _ = _make_handler_instance(
        path="/v1/chat/completions", headers={"Content-Length": str(len(valid_b))}, body=valid_b
    )
    h_sat.do_POST()
    assert h_sat.responses_sent == [429]  # type: ignore[attr-defined]
    acp_srv._STATE = acp_proto.BridgeState()

    # _resolve_wait_budget valid, out-of-range, & invalid header
    h_wb1, _ = _make_handler_instance(headers={"X-Monika-Busy-Wait-Sec": "1.0"})
    assert h_wb1._resolve_wait_budget() == 1.0
    h_wb_oor, _ = _make_handler_instance(headers={"X-Monika-Busy-Wait-Sec": "9999"})
    assert h_wb_oor._resolve_wait_budget() == acp_srv.BUSY_WAIT_SEC
    h_wb2, _ = _make_handler_instance(headers={"X-Monika-Busy-Wait-Sec": "bad"})
    assert h_wb2._resolve_wait_budget() == acp_srv.BUSY_WAIT_SEC

    # _acquire_execution_slot disconnect & post-acquire disconnect & timeout
    h_disc1, _ = _make_handler_instance()
    monkeypatch.setattr(h_disc1, "_is_client_disconnected", lambda: True)
    assert h_disc1._acquire_execution_slot(1.0) is False

    h_disc2, _ = _make_handler_instance()
    disc_seq = iter([False, True])
    monkeypatch.setattr(h_disc2, "_is_client_disconnected", lambda: next(disc_seq))
    assert h_disc2._acquire_execution_slot(1.0) is False

    h_busy, _ = _make_handler_instance()
    while acp_srv._STATE.execution_sem.acquire(blocking=False):
        pass
    slot_calls = {"n": 0}

    def _mono_slot() -> float:
        slot_calls["n"] += 1
        return 0.0 if slot_calls["n"] == 1 else 10.0

    monkeypatch.setattr(acp_srv.time, "monotonic", _mono_slot)
    assert h_busy._acquire_execution_slot(0.5) is False
    assert h_busy.responses_sent == [429]  # type: ignore[attr-defined]
    acp_srv._STATE = acp_proto.BridgeState()
    monkeypatch.setattr(acp_srv.time, "monotonic", time.monotonic)

    # _reserve_execution_window: auth_halted, model_cooldown, global_cooldown, hourly budget, spacing wait
    acp_srv._STATE.auth_halted = True
    h_w1, _ = _make_handler_instance()
    assert h_w1._reserve_execution_window("gemini-3.8-flash") is None
    assert h_w1.responses_sent == [403]  # type: ignore[attr-defined]

    acp_srv._STATE.auth_halted = False
    acp_srv._STATE.model_cooldowns["gemini-3.8-flash"] = time.monotonic() + 30.0
    h_w2, _ = _make_handler_instance()
    assert h_w2._reserve_execution_window("gemini-3.8-flash") is None
    assert h_w2.responses_sent == [429]  # type: ignore[attr-defined]

    acp_srv._STATE.model_cooldowns.clear()
    acp_srv._STATE.global_cooldown_until = time.monotonic() + 30.0
    h_w3, _ = _make_handler_instance()
    assert h_w3._reserve_execution_window("gemini-3.8-flash") is None
    assert h_w3.responses_sent == [429]  # type: ignore[attr-defined]

    acp_srv._STATE.global_cooldown_until = 0.0
    monkeypatch.setattr(acp_srv, "MAX_REQUESTS_PER_HOUR", 1)
    acp_srv._STATE.family_hourly_timestamps["gemini-3.8-flash"] = collections.deque(
        [time.monotonic() - 4000, time.monotonic()]
    )
    h_w4, _ = _make_handler_instance()
    assert h_w4._reserve_execution_window("gemini-3.8-flash") is None
    assert h_w4.responses_sent == [429]  # type: ignore[attr-defined]
    monkeypatch.setattr(acp_srv, "MAX_REQUESTS_PER_HOUR", 0)

    monkeypatch.setattr(acp_srv, "MIN_SPACING_SEC", 0.5)
    monkeypatch.setattr(acp_srv, "SPACING_JITTER_SEC", 0.0)
    acp_srv._STATE.next_start_mono = time.monotonic() + 0.2
    h_w5, _ = _make_handler_instance()
    wait_v = h_w5._reserve_execution_window("gemini-3.8-flash")
    assert wait_v is not None and wait_v >= 0.0
    monkeypatch.setattr(acp_srv, "MIN_SPACING_SEC", 0.0)

    # do_POST with wait_for > 0 and _reserve_execution_window returning None
    monkeypatch.setattr(acp_srv.time, "sleep", lambda _s: None)
    h_post_wait, _ = _make_handler_instance(
        path="/v1/chat/completions", headers={"Content-Length": str(len(valid_b))}, body=valid_b
    )
    monkeypatch.setattr(h_post_wait, "_reserve_execution_window", lambda _fam, **_kw: 0.1)
    monkeypatch.setattr(h_post_wait, "_execute_buffered_turn", lambda *_a, **_kw: None)
    h_post_wait.do_POST()
    assert h_post_wait._acquire_execution_slot(1.0) is True

    h_post_abort, _ = _make_handler_instance(
        path="/v1/chat/completions", headers={"Content-Length": str(len(valid_b))}, body=valid_b
    )
    monkeypatch.setattr(h_post_abort, "_reserve_execution_window", lambda _fam, **_kw: None)
    h_post_abort.do_POST()
    assert h_post_abort.responses_sent == []  # type: ignore[attr-defined]


def test_acp_server_streaming_buffered_and_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(acp_srv, "_STATE", acp_proto.BridgeState())

    # _execute_streaming_turn: pre-header 429 & 499, post-header SSE error, quota prefix flush + empty turn fallback, BrokenPipe
    h_s429, _ = _make_handler_instance()
    monkeypatch.setattr(
        acp_srv._WORKER,
        "run_turn",
        lambda **_kw: (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(429, "rate limit", retry_after=20)),
    )
    h_s429._execute_streaming_turn("m", "fam", [])
    assert h_s429.responses_sent == [429]  # type: ignore[attr-defined]

    h_s499, _ = _make_handler_instance()
    monkeypatch.setattr(
        acp_srv._WORKER,
        "run_turn",
        lambda **_kw: (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(499, "client gone")),
    )
    h_s499._execute_streaming_turn("m", "fam", [])
    assert h_s499.responses_sent == []  # type: ignore[attr-defined]

    # Post-header SSE error + OSError on write_sse_event + reasoning flush
    def _run_emit_then_fail(**kw: Any) -> acp_proto.ACPTurnResult:
        on_chunk = kw["on_chunk"]
        on_chunk("content", "")  # empty content stays buffered
        on_chunk("reasoning", "   ")  # buffered whitespace reasoning
        on_chunk("content", "Hello world")  # flushes prefix & sets headers_sent
        on_chunk("reasoning", "think")  # direct reasoning flush (headers_sent=True)
        raise acp_proto.BridgeUpstreamError(502, "mid-stream fail")

    monkeypatch.setattr(acp_srv._WORKER, "run_turn", _run_emit_then_fail)
    h_sse_err, w_sse_err = _make_handler_instance()
    h_sse_err._execute_streaming_turn("m", "fam", [])
    assert b"mid-stream fail" in w_sse_err.getvalue()

    h_sse_oserr, _ = _make_handler_instance()
    monkeypatch.setattr(
        h_sse_oserr,
        "_write_sse_event",
        lambda p: (_ for _ in ()).throw(OSError("pipe")) if isinstance(p, dict) and "error" in p else None,
    )
    h_sse_oserr._execute_streaming_turn("m", "fam", [])

    # Turn completes with buffered warning prefix only (or zero chunks) + trailing SSE BrokenPipe
    def _run_buffered_only(**kw: Any) -> acp_proto.ACPTurnResult:
        kw["on_chunk"]("content", "individual")
        return acp_proto.ACPTurnResult(text="individual reply", reasoning="", usage={"total_tokens": 1})

    monkeypatch.setattr(acp_srv._WORKER, "run_turn", _run_buffered_only)
    h_flush_end, w_flush_end = _make_handler_instance()
    h_flush_end._execute_streaming_turn("m", "fam", [])
    assert b"individual" in w_flush_end.getvalue()

    monkeypatch.setattr(
        acp_srv._WORKER,
        "run_turn",
        lambda **_kw: acp_proto.ACPTurnResult(text="fallback", reasoning="", usage={}),
    )
    h_nochunks, w_nochunks = _make_handler_instance()
    h_nochunks._execute_streaming_turn("m", "fam", [])
    assert b"fallback" in w_nochunks.getvalue()

    h_pipe_end, _ = _make_handler_instance()
    monkeypatch.setattr(
        h_pipe_end,
        "_write_sse_event",
        lambda p: (_ for _ in ()).throw(BrokenPipeError("closed")) if p == "[DONE]" else None,
    )
    h_pipe_end._execute_streaming_turn("m", "fam", [])

    # _execute_buffered_turn: 429 & 499 error, stream=True with empty delta + reasoning+text+tools & BrokenPipe, stream=False with reasoning
    monkeypatch.setattr(
        acp_srv._WORKER,
        "run_turn",
        lambda **_kw: (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(429, "limit", retry_after=15)),
    )
    h_b429, _ = _make_handler_instance()
    h_b429._execute_buffered_turn("m", "fam", [], stream=False, tools_active=False)
    assert h_b429.responses_sent == [429]  # type: ignore[attr-defined]

    monkeypatch.setattr(
        acp_srv._WORKER,
        "run_turn",
        lambda **_kw: (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(499, "gone")),
    )
    h_b499, _ = _make_handler_instance()
    h_b499._execute_buffered_turn("m", "fam", [], stream=False, tools_active=False)
    assert h_b499.responses_sent == []  # type: ignore[attr-defined]

    monkeypatch.setattr(
        acp_srv._WORKER,
        "run_turn",
        lambda **_kw: acp_proto.ACPTurnResult(text="", reasoning="", usage={"total_tokens": 1}),
    )
    h_bstream_empty, w_bstream_empty = _make_handler_instance()
    h_bstream_empty._execute_buffered_turn("m", "fam", [], stream=True, tools_active=False)
    assert b'"delta": {"role": "assistant"}' in w_bstream_empty.getvalue()

    monkeypatch.setattr(
        acp_srv._WORKER,
        "run_turn",
        lambda **_kw: acp_proto.ACPTurnResult(
            text='hi\n```tool_call\n{"name":"f","arguments":{}}\n```',
            reasoning="thought",
            usage={"total_tokens": 2},
        ),
    )
    h_bstream, w_bstream = _make_handler_instance()
    h_bstream._execute_buffered_turn("m", "fam", [], stream=True, tools_active=True)
    assert b"tool_calls" in w_bstream.getvalue()

    h_bstream_pipe, _ = _make_handler_instance()
    monkeypatch.setattr(h_bstream_pipe, "_begin_sse_headers", lambda: (_ for _ in ()).throw(BrokenPipeError("eof")))
    h_bstream_pipe._execute_buffered_turn("m", "fam", [], stream=True, tools_active=True)

    h_bjson, w_bjson = _make_handler_instance()
    h_bjson._execute_buffered_turn("m", "fam", [], stream=False, tools_active=True)
    assert b"reasoning_content" in w_bjson.getvalue()

    # main() & __main__ entrypoint
    sbx = tmp_path / "srv_sbx"
    gem = tmp_path / "srv_gem"
    monkeypatch.setattr(acp_srv, "ensure_isolated_sandbox_dir", lambda: sbx)
    monkeypatch.setattr(acp_srv, "ensure_isolated_gemini_dir", lambda: gem)
    sbx.mkdir(parents=True, exist_ok=True)
    gem.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        acp_srv._WORKER,
        "ensure_ready",
        lambda probe_auth=True: (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(503, "degraded")),
    )
    monkeypatch.setattr(acp_srv._WORKER, "shutdown", lambda: None)

    class _FakeHTTPServer:
        def __init__(self, addr: Any, handler: Any) -> None:
            self.addr = addr

        def serve_forever(self) -> None:
            raise KeyboardInterrupt()

        def server_close(self) -> None:
            return None

    monkeypatch.setattr(acp_srv, "ThreadingHTTPServer", _FakeHTTPServer)
    monkeypatch.setattr(acp_srv.atexit, "register", lambda _fn: None)
    assert acp_srv.main() == 0

    # Cover `if __name__ == "__main__":` cleanly via runpy with patched HTTP server & sandbox
    monkeypatch.setattr("http.server.ThreadingHTTPServer", _FakeHTTPServer)
    monkeypatch.setattr(acp_proto, "ensure_isolated_sandbox_dir", lambda: sbx)
    monkeypatch.setattr(acp_proto, "ensure_isolated_gemini_dir", lambda: gem)
    monkeypatch.setattr(
        acp_wkr.AntigravityACPWorker, "ensure_ready", lambda self, probe_auth=True: {"authenticated": False}
    )
    monkeypatch.setattr(acp_wkr.AntigravityACPWorker, "shutdown", lambda self: None)
    monkeypatch.setattr("atexit.register", lambda _fn: None)
    with pytest.raises(SystemExit) as sysexit:
        runpy.run_path(acp_srv.__file__, run_name="__main__")
    assert sysexit.value.code == 0

    # Multi-profile header/query routing & error branches in acp_server
    monkeypatch.setattr(acp_srv, "_BRIDGE_AUTH_TOKEN", None)
    h_prof_def, _ = _make_handler_instance(headers={"X-Monika-Antigravity-Profile": "default"})
    assert h_prof_def._resolve_request_target() == (acp_srv._STATE, acp_srv._WORKER)

    fake_rt = type(
        "FakeRT",
        (),
        {"profile_id": "acct_b", "state": acp_proto.BridgeState(profile_id="acct_b"), "worker": acp_srv._WORKER},
    )()
    monkeypatch.setattr(
        acp_srv._POOL,
        "get_runtime",
        lambda pid: (
            fake_rt if pid == "acct_b" else (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(404, "unknown"))
        ),
    )
    h_prof_b, _ = _make_handler_instance(headers={"X-Monika-Antigravity-Profile": "acct_b"})
    assert h_prof_b._resolve_request_target()[0] is fake_rt.state

    h_mod_404, _ = _make_handler_instance(path="/v1/models?profile=unknown")
    h_mod_404.do_GET()
    assert h_mod_404.responses_sent == [404]  # type: ignore[attr-defined]

    v_body = json.dumps({"profile": "acct_b"}).encode("utf-8")
    monkeypatch.setattr(acp_srv._WORKER, "probe_auth_session", lambda: {"authenticated": True})
    h_vbody, _ = _make_handler_instance(
        path="/v1/auth/verify", headers={"Content-Length": str(len(v_body))}, body=v_body
    )
    h_vbody.do_POST()
    assert h_vbody.responses_sent == [200]  # type: ignore[attr-defined]

    h_vbad, _ = _make_handler_instance(path="/v1/auth/verify", headers={"Content-Length": "3"}, body=b"{x!")
    h_vbad.do_POST()
    assert h_vbad.responses_sent == [400]  # type: ignore[attr-defined]

    c_body = json.dumps({"messages": [{"role": "user", "content": "hi"}]}).encode("utf-8")
    h_c404, _ = _make_handler_instance(
        path="/v1/chat/completions",
        headers={"Content-Length": str(len(c_body)), "X-Monika-Antigravity-Profile": "unknown"},
        body=c_body,
    )
    h_c404.do_POST()
    assert h_c404.responses_sent == [404]  # type: ignore[attr-defined]
    assert acp_proto.resolve_model_family_and_effort("gemini-4-hydrogen-medium") == (
        "gemini-4-hydrogen",
        "medium",
        "gemini-4-hydrogen-medium",
    )


def test_acp_worker_v3_isolated_profile_and_guardrail_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import patch
    from monika.core.config.antigravity_spec import AntigravityProfileConfig
    from monika.infrastructure.auth.antigravity_profiles import resolve_profile_paths

    paths = resolve_profile_paths("iso_p", run_dir=tmp_path / "run")
    spec = AntigravityProfileConfig(auth_method="gemini-api-key", api_key_env="ANTIGRAVITY_GEMINI_API_KEY")
    st = acp_proto.BridgeState(profile_id="iso_p", auth_method="gemini-api-key", storage_mode="isolated_file")
    w = acp_wkr.AntigravityACPWorker(st, profile=spec, paths=paths)

    assert w._resolve_sandbox_dir() == paths.sandbox_dir
    assert w._resolve_profile_root_and_app_dir() == (paths.profile_root, paths.app_data_dir)

    # update_profile_config when _proc running sets _recycle_pending
    w._proc = SimpleNamespace(poll=lambda: None)  # type: ignore[assignment]
    w.update_profile_config(spec)
    assert w._recycle_pending is True
    w._proc = None
    w._recycle_pending = False

    # _spawn_process isolated profile: hygiene error -> 503, missing secret -> 401, happy path + runtime_temp cleanup
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("x", encoding="utf-8")
    monkeypatch.setattr(acp_wkr, "find_agy_binary", lambda: fake_agy)
    monkeypatch.setattr("monika.infrastructure.auth.acp_server.find_agy_binary", lambda: fake_agy)
    monkeypatch.setattr("monika.infrastructure.auth.antigravity_profiles.harden_private_path", lambda *a, **kw: None)

    with patch(
        "monika.infrastructure.auth.antigravity_profiles.verify_profile_hygiene", side_effect=ValueError("bad hooks")
    ):
        with pytest.raises(acp_proto.BridgeUpstreamError) as exc_hyg:
            w._spawn_process()
        assert exc_hyg.value.http_status == 503

    monkeypatch.delenv("ANTIGRAVITY_GEMINI_API_KEY", raising=False)
    with pytest.raises(acp_proto.BridgeUpstreamError) as exc_sec:
        w._spawn_process()
    assert exc_sec.value.http_status == 401

    monkeypatch.setenv("ANTIGRAVITY_GEMINI_API_KEY", "AIzaWorkerTest123")
    dummy_proc = SimpleNamespace(
        pid=9999,
        stdin=SimpleNamespace(close=lambda: None),
        stdout=iter([]),
        stderr=iter([]),
        poll=lambda: 0,
        wait=lambda timeout=None: 0,
    )
    monkeypatch.setattr(acp_wkr.subprocess, "Popen", lambda *_a, **_kw: dummy_proc)
    proc_out, spawn_epoch = w._spawn_process()
    assert proc_out is dummy_proc
    assert w._runtime_temp_dir is not None and w._runtime_temp_dir.exists()
    w._proc = dummy_proc  # type: ignore[assignment]
    w.shutdown()

    # stdout & stderr ANTIGRAVITY_AUTH_STDOUT_PREFIX intercept -> auth_required (401)
    q_auth: queue.Queue[tuple[str, Any]] = queue.Queue()
    w._turn_queues["sid_auth"] = q_auth
    auth_proc_out = SimpleNamespace(
        stdout=iter([f"{acp_proto.ANTIGRAVITY_AUTH_STDOUT_PREFIX}https://auth.test\n"]), stderr=None
    )
    w._stdout_reader_loop(auth_proc_out, epoch=w._epoch)  # type: ignore[arg-type]
    assert q_auth.get_nowait()[0] == "auth_required"

    q_auth2: queue.Queue[tuple[str, Any]] = queue.Queue()
    w._turn_queues["sid_auth2"] = q_auth2
    auth_proc_err = SimpleNamespace(stderr=iter([f"{acp_proto.ANTIGRAVITY_AUTH_STDOUT_PREFIX}https://auth.test\n"]))
    w._stderr_drainer_loop(auth_proc_err, epoch=w._epoch)  # type: ignore[arg-type]
    assert q_auth2.get_nowait()[0] == "auth_required"
    w._turn_queues.clear()

    # _handle_server_request non-permission method injects abort into turn queue
    q_abort: queue.Queue[tuple[str, Any]] = queue.Queue()
    w._turn_queues["sid_ab"] = q_abort
    monkeypatch.setattr(w, "_write_jsonrpc", lambda *_a, **_kw: None)
    w._handle_server_request(dummy_proc, {"id": 9, "method": "fs/readTextFile", "params": {"sessionId": "sid_ab"}})  # type: ignore[arg-type]
    assert q_abort.get_nowait()[0] == "abort"
    w._handle_server_request(dummy_proc, {"id": 10, "method": "fs/readTextFile", "params": {"sessionId": "no_q"}})  # type: ignore[arg-type]
    w._turn_queues.clear()

    # _map_rpc_error with trip_halt=True & mark_unauth=False
    with patch.object(
        acp_wkr, "map_acp_rpc_error", return_value=(acp_proto.BridgeUpstreamError(403, "halted"), False, True)
    ):
        w._map_rpc_error({"message": "entitlement"})
        assert st.auth_halted is True

    # _initialize_process: v2->v1 fallback + authenticate, and non-fallback error re-raise
    calls_init: list[tuple[str, dict[str, Any]]] = []

    def _fake_call_rpc_v1(_proc: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        calls_init.append((method, params))
        if method == "initialize" and params["protocolVersion"] == 2:
            raise acp_proto.BridgeUpstreamError(400, "v2 invalid", rpc_code=-32602)
        return {"ok": True}

    monkeypatch.setattr(w, "_call_rpc", _fake_call_rpc_v1)
    assert w._initialize_process(dummy_proc) == {"ok": True}  # type: ignore[arg-type]
    assert [m for m, _ in calls_init] == ["initialize", "initialize", "authenticate"]

    monkeypatch.setattr(
        w,
        "_call_rpc",
        lambda *_a, **_kw: (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(500, "boom", rpc_code=-32001)),
    )
    with pytest.raises(acp_proto.BridgeUpstreamError):
        w._initialize_process(dummy_proc)  # type: ignore[arg-type]

    # _apply_turn_model_selection: set_config_option ok (with thought_level), -32601 fallback, non-fallback error re-raise
    sel_calls: list[tuple[str, dict[str, Any]]] = []

    def _sel_ok(_proc: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        sel_calls.append((method, params))
        return {}

    monkeypatch.setattr(w, "_call_rpc", _sel_ok)
    w._apply_turn_model_selection(
        dummy_proc,  # type: ignore[arg-type]
        "s1",
        "gemini-4-hydrogen-medium",
        {"configOptions": [{"id": "model"}, {"id": "thought_level"}]},
    )
    assert [m for m, _ in sel_calls] == ["session/set_config_option", "session/set_config_option"]

    sel_calls.clear()
    w._apply_turn_model_selection(
        dummy_proc,  # type: ignore[arg-type]
        "s1",
        "gemini-4-hydrogen-medium",
        {"configOptions": [{"id": "model"}]},
    )
    assert [m for m, _ in sel_calls] == ["session/set_config_option"]

    sel_calls.clear()

    def _sel_fb(_proc: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        sel_calls.append((method, params))
        if method == "session/set_config_option":
            raise acp_proto.BridgeUpstreamError(400, "method not found", rpc_code=-32601)
        return {}

    monkeypatch.setattr(w, "_call_rpc", _sel_fb)
    w._apply_turn_model_selection(
        dummy_proc,  # type: ignore[arg-type]
        "s1",
        "gemini-4-hydrogen-medium",
        {"configOptions": [{"id": "model"}]},
    )
    assert [m for m, _ in sel_calls] == ["session/set_config_option", "session/set_model"]

    sel_calls.clear()
    w._apply_turn_model_selection(
        dummy_proc,  # type: ignore[arg-type]
        "s1",
        "gemini-4-hydrogen-medium",
        {"configOptions": [{"id": "other"}]},
    )
    assert [m for m, _ in sel_calls] == ["session/set_model"]

    monkeypatch.setattr(
        w,
        "_call_rpc",
        lambda *_a, **_kw: (_ for _ in ()).throw(acp_proto.BridgeUpstreamError(500, "fatal", rpc_code=-32099)),
    )
    with pytest.raises(acp_proto.BridgeUpstreamError):
        w._apply_turn_model_selection(
            dummy_proc,  # type: ignore[arg-type]
            "s1",
            "gemini-4-hydrogen-medium",
            {"configOptions": [{"id": "model"}]},
        )

    # _collect_turn_events: auth_required (401), abort (502), tool_call (502)
    monkeypatch.setattr(w, "_cancel_session", lambda *_a, **_kw: None)
    for evt, expected_status in [
        (("auth_required", None), 401),
        (("abort", "blocked"), 502),
        (("update", {"update": {"sessionUpdate": "tool_call"}}), 502),
    ]:
        tq: queue.Queue[tuple[str, Any]] = queue.Queue()
        tq.put(evt)
        with pytest.raises(acp_proto.BridgeUpstreamError) as exc_evt:
            w._collect_turn_events(dummy_proc, "s1", tq, time.monotonic() + 5.0, None, None)  # type: ignore[arg-type]
        assert exc_evt.value.http_status == expected_status

    # run_turn silent SQLite error (403 auth_halted + 429 non-403)
    w._proc = dummy_proc  # type: ignore[assignment]
    monkeypatch.setattr(w, "_enter_active_turn", lambda timeout_sec=15.0: (dummy_proc, w._epoch))
    monkeypatch.setattr(w, "_exit_active_turn", lambda: None)
    monkeypatch.setattr(w, "_apply_turn_model_selection", lambda *_a, **_kw: None)
    monkeypatch.setattr(w, "_write_jsonrpc", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        w,
        "_call_rpc",
        lambda _p, m, *_a, **_kw: {"sessionId": "sid_db"} if m == "session/new" else {},
    )
    monkeypatch.setattr(
        w,
        "_collect_turn_events",
        lambda *_a, **_kw: {"result": {"stopReason": "end_turn"}, "_text_parts": [], "_thought_parts": []},
    )
    with patch.object(acp_wkr, "inspect_session_db_error", return_value=(403, "403 VALIDATION_REQUIRED", None)):
        with pytest.raises(acp_proto.BridgeUpstreamError) as exc_db403:
            w.run_turn("gemini-3.8-flash", [{"type": "text", "text": "hi"}], 5.0)
        assert exc_db403.value.http_status == 403
        assert st.auth_halted is True

    with patch.object(acp_wkr, "inspect_session_db_error", return_value=(429, "429 quota", 30)):
        with pytest.raises(acp_proto.BridgeUpstreamError) as exc_db429:
            w.run_turn("gemini-3.8-flash", [{"type": "text", "text": "hi"}], 5.0)
        assert exc_db429.value.http_status == 429 and exc_db429.value.retry_after == 30


def test_acp_sandbox_constraints_and_blocked_tool_error_formatting():
    """Verify ACP tool/JSON prompts explicitly forbid native tools while plain chat stays minimal, and blocked tool errors include details."""
    plain_blocks = acp_proto._convert_messages_to_acp_prompt([{"role": "user", "content": "hello"}], tools=None)
    assert plain_blocks[0]["text"] == "<user>\nhello\n</user>"

    tool_blocks = acp_proto._convert_messages_to_acp_prompt(
        [{"role": "user", "content": "Analyze USD"}],
        tools=[{"type": "function", "function": {"name": "submit_fundamental_brief"}}],
    )
    assert "NEVER invoke native host tools" in tool_blocks[0]["text"]
    assert "ZERO native IDE/CLI/OS tools" in tool_blocks[0]["text"]

    json_blocks = acp_proto._convert_messages_to_acp_prompt(
        [{"role": "user", "content": "Return JSON"}],
        tools=None,
        response_format={"type": "json_object"},
    )
    assert "NEVER invoke native host tools" in json_blocks[0]["text"]

    assert acp_proto.format_blocked_tool_error({}) == "Unexpected tool invocation blocked in stateless trading sandbox"
    detailed = acp_proto.format_blocked_tool_error({"title": "read_file", "kind": "read"})
    assert detailed.startswith("Unexpected tool invocation blocked in stateless trading sandbox")
    assert "tool=read_file" in detailed and "kind=read" in detailed


def test_acp_shutdown_endpoint_watchdog_and_launcher_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import contextlib
    import threading
    from types import SimpleNamespace
    from unittest.mock import patch
    import psutil
    from monika.infrastructure.auth import antigravity_bridge as ag_bridge
    from monika.infrastructure.auth import antigravity_bridge_launcher as launcher

    # 1. /v1/admin/shutdown fail-closed (503 missing token, 401 bad token) and 200 valid token
    shutdown_called = threading.Event()

    class _FakeSrv:
        def shutdown(self) -> None:
            shutdown_called.set()

    monkeypatch.setattr(acp_srv, "_BRIDGE_AUTH_TOKEN", None)
    h_503, _ = _make_handler_instance(path="/v1/admin/shutdown")
    h_503.do_POST()
    assert getattr(h_503, "responses_sent") == [503]

    monkeypatch.setattr(acp_srv, "_BRIDGE_AUTH_TOKEN", "secret-tok")
    h_401, _ = _make_handler_instance(path="/v1/admin/shutdown", headers={"Authorization": "Bearer wrong"})
    h_401.do_POST()
    assert getattr(h_401, "responses_sent") == [401]

    h_200, _ = _make_handler_instance(path="/v1/admin/shutdown", headers={"Authorization": "Bearer secret-tok"})
    setattr(h_200, "server", _FakeSrv())
    h_200.do_POST()
    assert getattr(h_200, "responses_sent") == [200]
    assert shutdown_called.wait(timeout=2.0)

    # 2. parent_watchdog branches: running -> exited, zombie, lookup exception, pre-set stop_event with server=None
    stop_ev = threading.Event()
    srv_mock = _FakeSrv()
    shutdown_called.clear()
    fake_proc = SimpleNamespace(
        is_running=lambda: False,
        status=lambda: "running",
    )
    with patch.object(psutil, "Process", return_value=fake_proc):
        acp_srv.parent_watchdog(1234, stop_ev, server=srv_mock, poll_interval=0.001)
    assert shutdown_called.is_set() and stop_ev.is_set()

    stop_ev_z = threading.Event()
    shutdown_called.clear()
    states = iter([True, True])
    statuses = iter(["running", psutil.STATUS_ZOMBIE])
    fake_zombie = SimpleNamespace(is_running=lambda: next(states), status=lambda: next(statuses))
    with patch.object(psutil, "Process", return_value=fake_zombie):
        acp_srv.parent_watchdog(1234, stop_ev_z, server=srv_mock, poll_interval=0.001)
    assert shutdown_called.is_set()

    stop_ev_err = threading.Event()
    with patch.object(psutil, "Process", side_effect=psutil.NoSuchProcess(1234)):
        acp_srv.parent_watchdog(1234, stop_ev_err, server=None, poll_interval=0.001)
    assert stop_ev_err.is_set()

    stop_ev_set = threading.Event()
    stop_ev_set.set()
    acp_srv.parent_watchdog(1234, stop_ev_set, server=None, poll_interval=0.001)

    # 3. acp_server.main(["--parent-pid", "999999"]) starts watchdog thread
    sbx = tmp_path / "sbx_wd"
    gem = tmp_path / "gem_wd"
    sbx.mkdir()
    gem.mkdir()
    monkeypatch.setattr(acp_srv, "ensure_isolated_sandbox_dir", lambda: sbx)
    monkeypatch.setattr(acp_srv, "ensure_isolated_gemini_dir", lambda: gem)
    monkeypatch.setattr(acp_srv._WORKER, "ensure_ready", lambda probe_auth=True: {"authenticated": True})
    monkeypatch.setattr(acp_srv._WORKER, "shutdown", lambda: None)

    class _LoopSrv:
        def __init__(self, _addr: Any, _handler: Any) -> None:
            return None

        def serve_forever(self) -> None:
            raise KeyboardInterrupt()

        def server_close(self) -> None:
            return None

        def shutdown(self) -> None:
            return None

    started_threads: list[str] = []

    class _FakeThread:
        def __init__(self, *_a: Any, **kw: Any) -> None:
            started_threads.append(str(kw.get("name")))

        def start(self) -> None:
            return None

    monkeypatch.setattr(acp_srv, "ThreadingHTTPServer", _LoopSrv)
    monkeypatch.setattr(acp_srv.threading, "Thread", _FakeThread)
    monkeypatch.setattr(acp_srv.atexit, "register", lambda _fn: None)
    assert acp_srv.main(["--parent-pid", "999999"]) == 0
    assert "acp-parent-watchdog" in started_threads

    # 4. stop_antigravity_bridge branches
    monkeypatch.setattr(launcher, "_OWNED_BRIDGE_TARGET", None)
    assert launcher.stop_antigravity_bridge(only_if_owned=True) is False
    assert launcher.stop_antigravity_bridge("ftp://bad", only_if_owned=False) is False
    assert launcher.stop_antigravity_bridge("http://example.com:8877/v1", only_if_owned=False) is False

    monkeypatch.setattr(ag_bridge, "get_antigravity_bridge_token", lambda: "tok123")
    monkeypatch.setattr(ag_bridge, "get_antigravity_sandbox_dir", lambda: sbx)
    monkeypatch.setattr(ag_bridge.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        ag_bridge.urllib.request,
        "urlopen",
        lambda *_a, **_kw: contextlib.nullcontext(),
    )
    monkeypatch.setattr(launcher, "_OWNED_BRIDGE_TARGET", ("http://127.0.0.1:8877/v1", 5555))
    monkeypatch.setattr(ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: {"running": False})
    assert launcher.stop_antigravity_bridge() is True
    assert launcher._OWNED_BRIDGE_TARGET is None

    # No token + HTTP error + polling until stopped + different URL leaves owner intact
    monkeypatch.setattr(ag_bridge, "get_antigravity_bridge_token", lambda: None)
    monkeypatch.setattr(
        ag_bridge.urllib.request,
        "urlopen",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("down")),
    )
    monkeypatch.setattr(launcher, "_OWNED_BRIDGE_TARGET", ("http://127.0.0.1:8877/v1", 5555))
    poll_seq = iter([{"running": True}, {"running": False}])
    mono_seq = iter([0.0, 0.1, 0.2])
    monkeypatch.setattr(ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: next(poll_seq))
    monkeypatch.setattr(ag_bridge.time, "monotonic", lambda: next(mono_seq, 5.0))
    assert launcher.stop_antigravity_bridge("http://127.0.0.1:8899/v1", only_if_owned=False, timeout=1.0) is True
    assert launcher._OWNED_BRIDGE_TARGET == ("http://127.0.0.1:8877/v1", 5555)

    # Fallback kill via _kill_tracked_bridge_pid, then via owned_pid (True & False)
    monkeypatch.setattr(ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: {"running": True})
    monkeypatch.setattr(ag_bridge.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(ag_bridge, "_kill_tracked_bridge_pid", lambda _d: True)
    assert launcher.stop_antigravity_bridge(timeout=0.0) is True
    assert launcher._OWNED_BRIDGE_TARGET is None

    monkeypatch.setattr(launcher, "_OWNED_BRIDGE_TARGET", ("http://127.0.0.1:8877/v1", 7777))
    monkeypatch.setattr(ag_bridge, "_kill_tracked_bridge_pid", lambda _d: False)
    monkeypatch.setattr(ag_bridge, "_is_antigravity_bridge_pid", lambda _pid: True)
    monkeypatch.setattr(ag_bridge, "_terminate_pid_tree", lambda _pid: True)
    assert launcher.stop_antigravity_bridge(timeout=0.0) is True

    monkeypatch.setattr(launcher, "_OWNED_BRIDGE_TARGET", ("http://127.0.0.1:8877/v1", 7777))
    monkeypatch.setattr(ag_bridge, "_is_antigravity_bridge_pid", lambda _pid: False)
    assert launcher.stop_antigravity_bridge(timeout=0.0) is False

    # Owner mutated mid-shutdown preserves new owner
    def _mutate_owner(*_a: Any, **_kw: Any) -> Any:
        launcher._OWNED_BRIDGE_TARGET = ("http://127.0.0.1:8877/v1", 9999)
        return contextlib.nullcontext()

    monkeypatch.setattr(launcher, "_OWNED_BRIDGE_TARGET", ("http://127.0.0.1:8877/v1", 1111))
    monkeypatch.setattr(ag_bridge.urllib.request, "urlopen", _mutate_owner)
    monkeypatch.setattr(ag_bridge, "check_antigravity_bridge_health", lambda *_a, **_kw: {"running": False})
    assert launcher.stop_antigravity_bridge() is True
    assert launcher._OWNED_BRIDGE_TARGET == ("http://127.0.0.1:8877/v1", 9999)
    monkeypatch.setattr(launcher, "_OWNED_BRIDGE_TARGET", None)
