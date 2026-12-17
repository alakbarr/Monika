# ==============================================================================
# File: tests/unit/interfaces/cli/test_phase4b2_chat_session.py
# Description: 100% stmt+branch coverage tests for cli/chat/ session, session_artifacts, session_local, session_ws
# ==============================================================================

from __future__ import annotations

import asyncio
import atexit
import base64
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import psutil
import pytest
from rich.console import Console

from monika.interfaces.cli.chat import session as session_mod
from monika.interfaces.cli.chat import session_artifacts, session_local, session_ws
from monika.interfaces.cli.chat.renderer import ChatRenderer


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("DASHBOARD_API_KEY", "MONIKA_API_URL", "TRADEAGENT_API_URL", "DASHBOARD_URL"):
        monkeypatch.delenv(key, raising=False)


def _make_session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **kw: Any) -> session_mod.ChatReplSession:
    monkeypatch.chdir(tmp_path)
    from monika.core import paths as core_paths

    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(core_paths, "get_logs_dir", lambda: tmp_path / "logs")
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    s = session_mod.ChatReplSession(**kw)
    s.renderer = ChatRenderer(console=Console(file=io.StringIO(), force_terminal=False, width=100))
    return s


# ---------------------------------------------------------------------------
# session_artifacts.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_artifacts_all_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from monika.core import paths as core_paths

    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path / "data")
    renderer = ChatRenderer(console=Console(file=io.StringIO(), force_terminal=False, width=100))

    # Agent without pop_pending_* methods
    session_artifacts.save_local_agent_artifacts(SimpleNamespace(), renderer)

    # Agent with all chart & file item variants (including '..' out_dir guard)
    class _AgentWithArtifacts:
        def pop_pending_charts(self) -> list[Any]:
            return [
                {"filename": "c1.png", "data": b"PNG", "caption": "cap"},
                {"filename": "..", "data": b"BAD"},
                io.BytesIO(b"IO_PNG"),
                b"RAW_PNG",
            ]

        def pop_pending_files(self) -> list[Any]:
            return [
                {"filename": "f1.csv", "data": b"a,b"},
                {"filename": "..", "data": b"BAD"},
                ("t1.txt", io.BytesIO(b"io")),
                ("t2.bin", b"bytes"),
                ("t3.txt", "str_data"),
                io.BytesIO(b"bare_io"),
                b"bare_bytes",
                12345,
            ]

    session_artifacts.save_local_agent_artifacts(_AgentWithArtifacts(), renderer)
    assert (tmp_path / "data" / "charts" / "c1.png").read_bytes() == b"PNG"
    assert (tmp_path / "data" / "exports" / "f1.csv").read_bytes() == b"a,b"
    assert (tmp_path / "data" / "exports" / "t3.txt").read_bytes() == b"str_data"

    # format_pending_action_card: non-dict params vs dict params
    card1 = session_artifacts.format_pending_action_card(SimpleNamespace(id="a1", params="bad"))
    assert card1["action_id"] == "a1" and card1["params"] == {}
    card2 = session_artifacts.format_pending_action_card(
        SimpleNamespace(action_id="a2", params={"symbol": "EURUSD", "direction": "BUY", "lots": 0.2})
    )
    assert card2["symbol"] == "EURUSD"

    # receive_filtered_approval_reply: non-dict, heartbeat, wrong action_id, matching frame
    frames = iter(
        [
            "not-a-dict",
            {"type": "heartbeat"},
            {"type": "delta", "action_id": "other"},
            {"type": "approval_reply", "action_id": "act1", "text": "Approved"},
        ]
    )

    class _FakeWS:
        async def receive_json(self) -> Any:
            return next(frames)

    reply = await session_artifacts.receive_filtered_approval_reply(_FakeWS(), action_id="act1", timeout_s=2.0)
    assert reply["text"] == "Approved"

    # submit_approval_decision: WS success & WS error
    sess = _make_session(monkeypatch, tmp_path)
    sess.pending_action_id = "act1"

    class _AliveWS:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.sent: list[Any] = []

        async def send_json(self, p: Any) -> None:
            if self.fail:
                raise RuntimeError("ws send fail")
            self.sent.append(p)

        async def receive_json(self) -> Any:
            return {"type": "approval_reply", "action_id": "act1", "message": "Done"}

    sess.ws = _AliveWS()
    await session_artifacts.submit_approval_decision(
        sess, {"action_id": "act1", "decision": "allow_once"}, lambda ws: True
    )
    assert sess.pending_action_id is None

    sess.ws = _AliveWS(fail=True)
    await session_artifacts.submit_approval_decision(sess, {"action_id": "act1", "decision": "deny"}, lambda ws: True)

    # Local agent unavailable
    sess.ws = None
    sess.local_agent = None
    monkeypatch.setattr(sess, "_ensure_local_agent", lambda: False)
    await session_artifacts.submit_approval_decision(sess, {"action_id": "act1", "decision": "deny"}, lambda ws: False)

    # Local agent allow_once, allow_session, deny, and exception
    class _LocalAgent:
        async def confirm_action(self, aid: str) -> tuple[bool, str]:
            return True, "confirmed"

        async def approve_for_session(self, aid: str) -> tuple[bool, str]:
            return True, "session ok"

        async def reject_action(self, aid: str) -> str:
            return "rejected"

    sess.local_agent = _LocalAgent()
    for dec in ("allow_once", "allow_session", "deny"):
        await session_artifacts.submit_approval_decision(sess, {"action_id": "act1", "decision": dec}, lambda ws: False)

    async def boom_confirm(aid: str) -> tuple[bool, str]:
        raise RuntimeError("boom")

    sess.local_agent.confirm_action = boom_confirm
    await session_artifacts.submit_approval_decision(
        sess, {"action_id": "act1", "decision": "allow_once"}, lambda ws: False
    )


# ---------------------------------------------------------------------------
# session_local.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_local_all_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sess = _make_session(monkeypatch, tmp_path)

    # local_agent None
    sess.local_agent = None
    await session_local.execute_local_turn(sess, "hi", "auto", 0.0)

    # handle with token_callback streaming <think>...</think> + empty reply_text + pending
    class _StreamAgent:
        async def handle(self, text: str, token_callback: Any = None) -> tuple[str, Any]:
            assert token_callback is not None
            token_callback("<think>r1</think>")
            token_callback("<think>r2")
            token_callback("</think>")
            token_callback("hello ")
            token_callback("world")
            return "", SimpleNamespace(action_id="p1", description="buy")

    sess.local_agent = _StreamAgent()
    await session_local.execute_local_turn(sess, "hi", "auto", 0.0)
    assert sess.pending_action_id == "p1"

    # handle without token_callback, returning non-empty reply_text and no pending
    class _SyncLikeAgent:
        async def handle(self, text: str) -> tuple[str, Any]:
            return "direct reply", None

    sess.local_agent = _SyncLikeAgent()
    await session_local.execute_local_turn(sess, "hi", "auto", 0.0)

    # handle with **kwargs + inspect.signature raising ValueError + unrendered think at end
    import inspect

    class _KwargsAgent:
        async def handle(self, text: str, **kwargs: Any) -> tuple[str, Any]:
            kwargs["token_callback"]("<think>only thought")
            return "final", None

    sess.local_agent = _KwargsAgent()
    await session_local.execute_local_turn(sess, "hi", "auto", 0.0)

    # Non-callable handle & signature ValueError
    class _WeirdHandle:
        def __call__(self, text: str) -> Any:
            raise RuntimeError("handle error")

    sess.local_agent = SimpleNamespace(handle="not_callable")
    await session_local.execute_local_turn(sess, "hi", "auto", 0.0)

    orig_sig = inspect.signature
    monkeypatch.setattr(inspect, "signature", lambda fn: (_ for _ in ()).throw(ValueError("no sig")))
    sess.local_agent = _SyncLikeAgent()
    await session_local.execute_local_turn(sess, "hi", "auto", 0.0)
    monkeypatch.setattr(inspect, "signature", orig_sig)


# ---------------------------------------------------------------------------
# session_ws.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_ws_all_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sess = _make_session(monkeypatch, tmp_path)
    img_b64 = base64.b64encode(b"IMG").decode("ascii")
    file_b64 = base64.b64encode(b"FILE").decode("ascii")

    async def _run_frames(frames: list[Any]) -> None:
        it = iter(frames)

        class _WS:
            async def send_json(self, p: Any) -> None:
                return None

            async def receive(self) -> Any:
                nxt = next(it)
                if isinstance(nxt, BaseException):
                    raise nxt
                return nxt

        sess.ws = _WS()
        await session_ws.execute_ws_turn(sess, "hi", "m1", 0.0)

    def _txt(obj: dict[str, Any]) -> Any:
        return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(obj))

    # 1. Full flow ending in complete (with thought_delta, delta with think, tool_start/result, chart_image, file_download)
    await _run_frames(
        [
            _txt({"type": "connection_established"}),
            _txt({"type": "thought_delta", "text": ""}),
            _txt({"type": "thought_delta", "text": "t0 "}),
            _txt({"type": "delta", "text": "<think>t1</think>ans"}),
            _txt({"type": "delta", "text": "<think>t2"}),
            _txt({"type": "tool_start", "tool": "calc", "input": {"x": 1}}),
            _txt({"type": "tool_result", "tool": "calc", "summary": "2"}),
            _txt({"type": "chart_image", "filename": "c.png", "data": img_b64}),
            _txt({"type": "chart_image", "filename": "..", "data": img_b64}),
            _txt({"type": "chart_image", "filename": "empty.png", "data": ""}),
            _txt({"type": "file_download", "filename": "f.txt", "data": file_b64}),
            _txt({"type": "file_download", "filename": "..", "data": file_b64}),
            _txt({"type": "file_download", "filename": "empty.txt", "data": ""}),
            _txt({"type": "unknown_event"}),
            _txt({"type": "complete", "text": "done"}),
        ]
    )

    # 2. complete with deferred thinking_card, plain delta without think, complete without thinking, & non-TEXT frame
    await _run_frames(
        [
            _txt({"type": "thought_delta", "text": "deferred"}),
            _txt({"type": "complete", "text": "fallback"}),
        ]
    )
    await _run_frames(
        [
            _txt({"type": "delta", "text": "plain delta"}),
            _txt({"type": "complete", "text": "done"}),
        ]
    )
    await _run_frames([SimpleNamespace(type=aiohttp.WSMsgType.CLOSE, data="")])

    # 3. approval_request, interrupted, error, TimeoutError, generic Exception
    await _run_frames([_txt({"type": "approval_request", "action": {"action_id": "ap1"}})])
    assert sess.pending_action_id == "ap1"
    await _run_frames([_txt({"type": "interrupted"})])
    await _run_frames([_txt({"type": "error", "message": "boom"})])
    await _run_frames([asyncio.TimeoutError()])
    await _run_frames([RuntimeError("ws reset")])
    assert sess.ws is None


# ---------------------------------------------------------------------------
# session.py
# ---------------------------------------------------------------------------


def test_session_ws_alive_and_locks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    assert session_mod._is_ws_alive(None) is False
    assert session_mod._is_ws_alive(SimpleNamespace(closed=True)) is False
    assert session_mod._is_ws_alive(SimpleNamespace(closed=False, _writer=None)) is True
    assert session_mod._is_ws_alive(SimpleNamespace(closed=False, _writer=SimpleNamespace(transport=None))) is False
    assert (
        session_mod._is_ws_alive(
            SimpleNamespace(closed=False, _writer=SimpleNamespace(transport=SimpleNamespace(is_closing=lambda: True)))
        )
        is False
    )
    assert (
        session_mod._is_ws_alive(
            SimpleNamespace(closed=False, _writer=SimpleNamespace(transport=SimpleNamespace(is_closing=lambda: False)))
        )
        is True
    )

    # Lock acquisition & cleanup callbacks
    registered_cleanups: list[Any] = []
    monkeypatch.setattr(atexit, "register", lambda fn: registered_cleanups.append(fn))

    # 1. Existing lock with live python PID -> returns existing PID
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path / "data")
    lock_dir = tmp_path / "data" / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_file = lock_dir / "cli_chat_cli_s1.pid"
    lock_file.write_text("99999", encoding="utf-8")
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
    monkeypatch.setattr(
        psutil,
        "Process",
        lambda pid: SimpleNamespace(is_running=lambda: True, name=lambda: "python.exe"),
    )
    assert session_mod.acquire_cli_session_lock("cli:s1") == 99999

    # 2. Existing lock with non-python / NoSuchProcess / bad int / empty
    monkeypatch.setattr(
        psutil,
        "Process",
        lambda pid: SimpleNamespace(is_running=lambda: True, name=lambda: "notepad.exe"),
    )
    assert session_mod.acquire_cli_session_lock("cli:s1") is None

    def no_proc(pid: int) -> Any:
        raise psutil.NoSuchProcess(pid)

    lock_file.write_text("99998", encoding="utf-8")
    monkeypatch.setattr(psutil, "Process", no_proc)
    assert session_mod.acquire_cli_session_lock("cli:s1") is None

    lock_file.write_text("not-an-int", encoding="utf-8")
    assert session_mod.acquire_cli_session_lock("cli:s1") is None

    lock_file.write_text("", encoding="utf-8")
    assert session_mod.acquire_cli_session_lock("cli:s1") is None

    # Test _cleanup atexit callback branches (matching PID, mismatch PID, missing file, exception)
    cleanup_fn = registered_cleanups[-1]
    lock_file.write_text("1", encoding="utf-8")
    cleanup_fn()  # mismatch PID -> keeps file
    assert lock_file.exists()
    lock_file.write_text(str(os.getpid()), encoding="utf-8")
    cleanup_fn()  # matching PID -> unlinks
    assert not lock_file.exists()
    cleanup_fn()  # missing file

    # Release lock branches (matching, mismatch, missing, exception)
    session_mod.release_cli_session_lock("cli:s1")  # missing
    lock_file.write_text("1", encoding="utf-8")
    session_mod.release_cli_session_lock("cli:s1")  # mismatch
    lock_file.write_text(str(os.getpid()), encoding="utf-8")
    session_mod.release_cli_session_lock("cli:s1")  # matching
    assert not lock_file.exists()

    orig_read = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(OSError("perm")))
    lock_file.write_text("1", encoding="utf-8")
    cleanup_fn()
    session_mod.release_cli_session_lock("cli:s1")
    monkeypatch.setattr(Path, "read_text", orig_read)

    # Failure to write lock file returns None
    monkeypatch.setattr(Path, "write_text", lambda self, *a, **k: (_ for _ in ()).throw(OSError("ro")))
    assert session_mod.acquire_cli_session_lock("cli:s2") is None


@pytest.mark.asyncio
async def test_session_interrupt_connect_local_teardown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sess = _make_session(monkeypatch, tmp_path, api_key="k1")

    # _handle_interrupt: open WS, local_agent.interrupt raises, active task cancelled
    sent_int: list[Any] = []

    class _FakeWS:
        closed = False

        async def send_json(self, p: Any) -> None:
            sent_int.append(p)

        async def close(self) -> None:
            self.closed = True

    sess.ws = _FakeWS()
    sess.local_agent = SimpleNamespace(interrupt=lambda msg: (_ for _ in ()).throw(RuntimeError("int err")))
    sess.current_turn_task = asyncio.create_task(asyncio.sleep(5))
    sess._handle_interrupt()
    await asyncio.sleep(0)
    assert sent_int == [{"type": "interrupt"}]
    assert sess.current_turn_task.cancelled()

    # _handle_interrupt when ws=None, loop not running, local_agent is None, & get_event_loop raises
    sess.ws = None
    sess.local_agent = None
    sess.current_turn_task = None
    sess._handle_interrupt()

    sess.ws = _FakeWS()
    monkeypatch.setattr(
        asyncio,
        "get_event_loop",
        lambda: SimpleNamespace(is_running=lambda: False),
    )
    sess._handle_interrupt()

    monkeypatch.setattr(asyncio, "get_event_loop", lambda: (_ for _ in ()).throw(RuntimeError("no loop")))
    called_int: list[str] = []
    sess.local_agent = SimpleNamespace(interrupt=lambda msg: called_int.append(msg))
    sess._handle_interrupt()
    assert len(called_int) == 1

    # _connect_ws offline
    sess.offline = True
    assert await sess._connect_ws() is False

    # _connect_ws success with welcome, empty open_approvals, and populated open_approvals
    sess.offline = False
    ws_msgs = iter(
        [
            {"type": "welcome"},
            {"type": "open_approvals", "requests": [{"action_id": "oa1"}]},
        ]
    )

    class _ConnWS:
        closed = False

        async def receive_json(self) -> Any:
            return next(ws_msgs)

        async def close(self) -> None:
            self.closed = True

    class _FakeHTTP:
        closed = False

        async def ws_connect(self, *a: Any, **k: Any) -> Any:
            return _ConnWS()

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: _FakeHTTP())
    assert await sess._connect_ws() is True
    assert sess.pending_action_id == "oa1"

    ws_msgs_empty = iter([{"type": "open_approvals", "requests": []}, {"type": "ping"}])
    ws_msgs = ws_msgs_empty
    assert await sess._connect_ws() is True

    # _connect_ws with TimeoutError during drain & failure with open ws cleanup
    class _TimeoutWS(_ConnWS):
        async def receive_json(self) -> Any:
            raise asyncio.TimeoutError()

    sess.http_session = SimpleNamespace(
        closed=False, ws_connect=lambda *a, **k: asyncio.sleep(0, result=_TimeoutWS()), close=lambda: asyncio.sleep(0)
    )
    assert await sess._connect_ws() is True

    class _FailNoWSHTTP:
        closed = False

        async def ws_connect(self, *a: Any, **k: Any) -> Any:
            raise ConnectionError("boom")

        async def close(self) -> None:
            raise RuntimeError("close err")

    sess.ws = None
    sess.http_session = _FailNoWSHTTP()
    assert await sess._connect_ws() is False

    class _BoomHTTP:
        closed = False

        async def ws_connect(self, *a: Any, **k: Any) -> Any:
            sess.ws = _ConnWS()
            raise ConnectionError("boom")

        async def close(self) -> None:
            raise RuntimeError("close err")

    sess.http_session = _BoomHTTP()
    assert await sess._connect_ws() is False
    assert sess.ws is None

    # _teardown with closing errors
    class _BoomWS:
        closed = False

        async def close(self) -> None:
            raise RuntimeError("ws close err")

    sess.ws = _BoomWS()
    sess.http_session = _BoomHTTP()
    await sess._teardown()
    assert sess.ws is None and sess.http_session is None

    # _ensure_local_agent: already set, success + tool hook, exception
    sess.local_agent = object()
    assert sess._ensure_local_agent() is True

    import monika.application.agent.chat_agent as chat_agent_mod

    captured_hook: list[Any] = []

    class _MockChatAgent:
        def __init__(self, **kw: Any) -> None:
            pass

        def set_tool_event_listener(self, fn: Any) -> None:
            captured_hook.append(fn)

    sess.local_agent = None
    sess._settings_loader = lambda: {"paper_trading": {"enabled": True}}
    monkeypatch.setattr(chat_agent_mod, "ChatAgent", _MockChatAgent)
    assert sess._ensure_local_agent() is True
    await captured_hook[0]("start", {"tool": "t", "input": {}})
    await captured_hook[0]("result", {"tool": "t", "summary": "ok"})
    await captured_hook[0]("other", {})

    sess.local_agent = None
    monkeypatch.setattr(chat_agent_mod, "ChatAgent", lambda **kw: (_ for _ in ()).throw(RuntimeError("init fail")))
    assert sess._ensure_local_agent() is False


@pytest.mark.asyncio
async def test_session_run_and_execute_turn_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sess = _make_session(monkeypatch, tmp_path)

    # Lock held by another PID -> immediate return
    monkeypatch.setattr(session_mod, "acquire_cli_session_lock", lambda sid: 88888)
    await sess.run()

    # Main loop paths
    monkeypatch.setattr(session_mod, "acquire_cli_session_lock", lambda sid: None)
    monkeypatch.setattr(session_mod, "release_cli_session_lock", lambda sid: None)

    async def fake_connect_false() -> bool:
        return False

    monkeypatch.setattr(sess, "_connect_ws", fake_connect_false)
    monkeypatch.setattr(sess, "_ensure_local_agent", lambda: True)

    submitted: list[Any] = []

    async def fake_submit(payload: dict[str, Any]) -> None:
        submitted.append(payload)
        sess.pending_action_id = None

    monkeypatch.setattr(sess, "_submit_decision", fake_submit)

    # Exercise: empty line, /fast message, pending quick 1/2/3, pending fallthrough normal turn, /allow payload, normal turn (ok, cancelled, error), /exit
    inputs = iter(
        [
            "   ",
            "/fast check eurusd",
            "1",
            "2",
            "3",
            "normal while pending",
            "/allow act_cmd",
            "cancelled turn",
            "error turn",
            "/help",
            "/exit",
        ]
    )

    async def fake_prompt() -> Any:
        val = next(inputs, None)
        if val in ("1", "2", "3", "normal while pending"):
            sess.pending_action_id = "pend_1"
        if val == "/allow act_cmd":
            sess.pending_action_id = "act_cmd"
        return val

    monkeypatch.setattr(sess.prompt_manager, "prompt_async", fake_prompt)

    async def fake_exec_turn(txt: str) -> None:
        if txt == "cancelled turn":
            raise asyncio.CancelledError()
        if txt == "error turn":
            raise RuntimeError("turn err")

    monkeypatch.setattr(sess, "_execute_turn", fake_exec_turn)
    await sess.run()
    assert [p["decision"] for p in submitted] == ["allow_once", "allow_session", "deny", "allow_once"]

    # Connected WS True + EOF (None) exit
    sess2 = _make_session(monkeypatch, tmp_path)

    async def fake_connect_true() -> bool:
        return True

    monkeypatch.setattr(sess2, "_connect_ws", fake_connect_true)

    async def eof_prompt() -> None:
        return None

    monkeypatch.setattr(sess2.prompt_manager, "prompt_async", eof_prompt)
    await sess2.run()

    # _execute_turn, _execute_ws_turn, _execute_local_turn, _submit_decision delegation
    sess3 = _make_session(monkeypatch, tmp_path, offline=False)
    monkeypatch.setattr(session_mod, "_is_ws_alive", lambda ws: ws == "LIVE_WS")
    ws_called: list[str] = []
    local_called: list[str] = []

    async def fake_connect_live() -> bool:
        sess3.ws = "LIVE_WS"
        return True

    monkeypatch.setattr(sess3, "_connect_ws", fake_connect_live)
    monkeypatch.setattr(session_ws, "execute_ws_turn", lambda s, t, m, t0: asyncio.sleep(0, result=ws_called.append(t)))
    await sess3._execute_turn("via ws")
    assert ws_called == ["via ws"]

    sess3.offline = True
    sess3.ws = None
    monkeypatch.setattr(sess3, "_ensure_local_agent", lambda: True)
    monkeypatch.setattr(
        session_local, "execute_local_turn", lambda s, t, m, t0: asyncio.sleep(0, result=local_called.append(t))
    )
    await sess3._execute_turn("via local")
    assert local_called == ["via local"]

    sub_called: list[Any] = []
    monkeypatch.setattr(
        session_artifacts,
        "submit_approval_decision",
        lambda s, p, fn: asyncio.sleep(0, result=sub_called.append(p)),
    )
    await sess3._submit_decision({"decision": "deny"})
    assert sub_called == [{"decision": "deny"}]

    # run_cli_chat entrypoint in chat/__init__.py
    from monika.interfaces.cli.chat import run_cli_chat

    ran: list[bool] = []

    class _FakeRepl:
        def __init__(self, **kw: Any) -> None:
            pass

        async def run(self) -> None:
            ran.append(True)

    import monika.interfaces.cli.chat as chat_pkg

    monkeypatch.setattr(chat_pkg, "ChatReplSession", _FakeRepl)
    await run_cli_chat(offline=True)
    assert ran == [True]
