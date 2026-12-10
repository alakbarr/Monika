from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import WebSocketDisconnect

from monika.core.security.http_auth import get_ws_ticket_manager
from monika.interfaces.dashboard.routes import common as common_mod
from monika.interfaces.dashboard.routes.ws import agent_chat as ac_mod
from monika.interfaces.dashboard.routes.ws import agent_chat_turn as turn_mod
from monika.interfaces.dashboard.routes.ws import common as ws_common
from monika.interfaces.dashboard.routes.ws import live_feed as lf_mod
from monika.interfaces.dashboard.routes.ws import logs as logs_mod
from monika.interfaces.dashboard.routes.ws import terminal_pty as pty_mod


class _FakeWebSocket:
    def __init__(
        self,
        *,
        headers: dict[str, str] | None = None,
        query_params: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        client_host: str = "127.0.0.1",
        incoming: list[object] | None = None,
    ):
        self.headers = headers or {}
        self.query_params = query_params or {}
        self.cookies = cookies or {}
        self.client = SimpleNamespace(host=client_host)
        self.app = SimpleNamespace(state=SimpleNamespace(container=common_mod.resolve_dashboard_container()))
        self._incoming = list(incoming or [])
        self.sent_json: list[dict] = []
        self.sent_text: list[str] = []
        self.sent_bytes: list[bytes] = []
        self.closed_codes: list[tuple[int, str]] = []
        self.accepted = False
        self.close_side_effect: Exception | None = None
        self.send_text_side_effect: Exception | None = None

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_codes.append((code, reason))
        if self.close_side_effect is not None:
            raise self.close_side_effect

    async def send_json(self, data: dict) -> None:
        self.sent_json.append(data)

    async def send_text(self, text: str) -> None:
        if self.send_text_side_effect is not None:
            raise self.send_text_side_effect
        self.sent_text.append(text)

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def receive_text(self) -> str:
        await asyncio.sleep(0.01)
        if not self._incoming:
            raise WebSocketDisconnect(code=1000)
        nxt = self._incoming.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return str(nxt)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for var in (
        "DASHBOARD_API_KEY",
        "DASHBOARD_ALLOWED_ORIGINS",
        "MONIKA_ENABLE_WEB_PTY",
        "SETTINGS_PATH",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SETTINGS_PATH", str(tmp_path / "settings.yaml"))
    common_mod._dependencies.clear()
    common_mod._active_websockets.clear()
    common_mod._client_queues.clear()
    yield
    common_mod._dependencies.clear()
    common_mod._active_websockets.clear()
    common_mod._client_queues.clear()


# ---------------------------------------------------------------------------
# ws/common.py & ws/agent_chat_turn.py
# ---------------------------------------------------------------------------


async def test_ws_common_and_turn_impl(monkeypatch: pytest.MonkeyPatch):
    ws_no_orig = _FakeWebSocket()
    assert ws_common.is_origin_allowed(ws_no_orig, True) is True
    ws_good_orig = _FakeWebSocket(headers={"origin": "http://localhost:5173"})
    assert ws_common.is_origin_allowed(ws_good_orig, True) is True
    monkeypatch.setenv("DASHBOARD_ALLOWED_ORIGINS", "https://dash.example")
    assert ws_common.is_origin_allowed(_FakeWebSocket(headers={"origin": "https://dash.example"}), False) is True
    assert ws_common.is_origin_allowed(_FakeWebSocket(headers={"origin": "https://evil.example"}), False) is False

    assert ws_common.authorize_ws_chat_session(None, None)[0] is True
    assert ws_common.authorize_ws_chat_session("bad!sid", "u1")[0] is False
    assert ws_common.authorize_ws_chat_session("telegram:999", "u1")[0] is True
    assert ws_common.authorize_ws_chat_session("dash:ops_1:abc", "ops_1")[0] is True

    # TokenCoalescingBuffer branches
    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock(side_effect=[None, RuntimeError("ws err"), RuntimeError("flush err")])
    buf = ws_common.TokenCoalescingBuffer(mock_ws, flush_interval=0.0, max_buffer_chars=4, scrub=True)
    await buf.push("")
    await buf.push("<think></think>")
    await buf.push("<think>secret1</think>")
    await buf.push("<think>secret2</think>")
    await buf.push("abc<")
    await buf.flush(final=True)
    assert mock_ws.send_json.await_count >= 2

    # overflow & stream_text with scrub=False
    ws2 = _FakeWebSocket()
    buf2 = ws_common.TokenCoalescingBuffer(ws2, flush_interval=60.0, max_buffer_chars=10000, scrub=False)
    for _ in range(buf2.MAX_PENDING_CHUNKS + 1):
        await buf2.push("a")
    buf2.flush_interval = 0.0
    await buf2.stream_text("hello world\n")
    assert any(f.get("type") == "delta" for f in ws2.sent_json)

    # run_chat_turn_impl: streaming cb, chart, file, approval, interrupted, TypeError fallback, CancelledError, generic Exception
    ws_turn = _FakeWebSocket()
    agent = MagicMock()

    async def _handle_stream(text, token_callback=None):
        if token_callback:
            await token_callback("chunk1 ")
        return "final reply", SimpleNamespace(to_dict=lambda: {"id": "ap1"})

    agent.handle = _handle_stream
    agent.pop_pending_charts.return_value = [io.BytesIO(b"png"), "bad_chart"]
    agent.pop_pending_files.return_value = [("a.txt", io.BytesIO(b"hi")), ("bad.txt", "not_io")]
    await turn_mod.run_chat_turn_impl(ws_turn, agent, "s1", "hello", ["t1"])
    types = [m["type"] for m in ws_turn.sent_json]
    assert "chart_image" in types and "file_download" in types and "approval_request" in types and "complete" in types

    # TypeError fallback + non-streamed path + interrupted path
    del agent.pop_pending_charts
    del agent.pop_pending_files

    async def _handle_no_cb(text):
        return "plain reply", None

    agent.handle = _handle_no_cb
    await turn_mod.run_chat_turn_impl(ws_turn, agent, "s1", "hello", [])

    async def _handle_interrupt(text):
        return "Turn interrupted by user", None

    agent.handle = _handle_interrupt
    await turn_mod.run_chat_turn_impl(ws_turn, agent, "s1", "hello", [])

    async def _handle_cancel(text):
        raise asyncio.CancelledError()

    agent.handle = _handle_cancel
    with pytest.raises(asyncio.CancelledError):
        await turn_mod.run_chat_turn_impl(ws_turn, agent, "s1", "hello", [])

    async def _handle_err(text):
        raise RuntimeError("llm fail")

    agent.handle = _handle_err
    await turn_mod.run_chat_turn_impl(ws_turn, agent, "s1", "hello", [])
    assert ws_turn.sent_json[-1]["type"] == "error"


# ---------------------------------------------------------------------------
# ws/agent_chat.py
# ---------------------------------------------------------------------------


async def test_ws_agent_chat_all_branches(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")

    # 1. Disallowed origin
    ws_bad_orig = _FakeWebSocket(headers={"origin": "https://evil.example"})
    await ac_mod.websocket_agent_chat(ws_bad_orig)
    assert ws_bad_orig.closed_codes[0][0] == 1008

    # 2. Query param token
    ws_qp = _FakeWebSocket(query_params={"token": "adm_k"})
    await ac_mod.websocket_agent_chat(ws_qp)
    assert ws_qp.closed_codes[0][0] == 1008

    # 3. Invalid API key in header + expired ticket without fallback header (rejected pre-accept)
    ws_bad_hdr = _FakeWebSocket(headers={"x-api-key": "wrong"})
    await ac_mod.websocket_agent_chat(ws_bad_hdr)
    assert ws_bad_hdr.closed_codes[0][0] == 1008

    ws_bad_tkt = _FakeWebSocket(query_params={"ticket": "expired_or_replayed"})
    ws_bad_tkt.close_side_effect = RuntimeError("close fail")
    await ac_mod.websocket_agent_chat(ws_bad_tkt)
    assert ws_bad_tkt.accepted is False

    # 4. Max websockets reached
    with patch.object(ac_mod, "MAX_ACTIVE_WEBSOCKETS", 0):
        ws_busy = _FakeWebSocket(headers={"x-api-key": "adm_k"})
        await ac_mod.websocket_agent_chat(ws_busy)
        assert ws_busy.closed_codes[0][0] == 1013

    # 5. Authenticated invalid session_id
    ws_bad_sid = _FakeWebSocket(headers={"x-api-key": "adm_k"}, query_params={"session_id": "bad!sid"})
    await ac_mod.websocket_agent_chat(ws_bad_sid)
    assert ws_bad_sid.closed_codes[0][0] == 1008

    # 6. Handshake auth failure variants
    mgr = get_ws_ticket_manager()
    for bad_msg in [
        [],  # WebSocketDisconnect
        ["{not json"],  # JSONDecodeError
        [json.dumps({"type": "hello"})],  # expected authenticate
        [json.dumps({"type": "authenticate", "ticket": "bad_tkt"})],  # invalid ticket
        [json.dumps({"type": "authenticate", "token": "bad_k"})],  # invalid token
    ]:
        ws_hs = _FakeWebSocket(incoming=bad_msg)
        ws_hs.close_side_effect = RuntimeError("close fail") if bad_msg == ["{not json"] else None
        await ac_mod.websocket_agent_chat(ws_hs)

    # Post-handshake invalid session_id -> 1008
    ws_hs_bad_sid = _FakeWebSocket(
        incoming=[json.dumps({"type": "authenticate", "token": "adm_k"})],
        query_params={"session_id": "bad!sid"},
    )
    await ac_mod.websocket_agent_chat(ws_hs_bad_sid)
    assert ws_hs_bad_sid.closed_codes[0][0] == 1008

    # dispatch_ui_command_to_ws with dead socket & await_ack=False (sent == 0, ack_future is None)
    dead_ws = MagicMock()
    dead_ws.send_json = AsyncMock(side_effect=RuntimeError("ws dead"))
    ac_mod._active_chat_sessions[dead_ws] = (MagicMock(), "fp", None)
    try:
        sent_cnt, ack_res = await ac_mod.dispatch_ui_command_to_ws({"action": "noop"}, await_ack=False)
        assert sent_cnt == 0 and ack_res is None
    finally:
        ac_mod._active_chat_sessions.pop(dead_ws, None)

    # Read-only principal_id property on agent exercises debug fallback cleanly
    class _ReadOnlyPrincipalAgent:
        is_admin = True
        principal_id = property(lambda self: "ro", lambda self, v: (_ for _ in ()).throw(RuntimeError("ro")))

        def set_tool_event_listener(self, _fn):
            return None

    ws_ro = _FakeWebSocket(headers={"x-api-key": "adm_k"}, incoming=[])
    with (
        patch("monika.core.config.settings.load_settings", return_value={"llm": {"task_roles": {}}}),
        patch(
            "monika.domain.risk.approval_hub.ApprovalHub.get_instance",
            return_value=MagicMock(get_open_requests=MagicMock(return_value=[{"summary": "no_aid"}])),
        ),
        patch("monika.application.agent.chat_agent.ChatAgent", return_value=_ReadOnlyPrincipalAgent()),
    ):
        await ac_mod.websocket_agent_chat(ws_ro)

    # Verify attach/read fallback map hit when websocket lacks .state
    class _NoStateWs:
        pass

    no_state_ws: Any = _NoStateWs()
    ws_common.attach_ws_security_state(no_state_ws, fingerprint="fp-1", device_id="dev-1")
    assert ws_common.read_ws_security_state(no_state_ws) == ("fp-1", "dev-1")

    # Handshake with valid ticket
    t_unk = mgr.create_ticket(user_id="u_unk")
    ws_tkt_hs = _FakeWebSocket(incoming=[json.dumps({"type": "authenticate", "ticket": t_unk})])
    await ac_mod.websocket_agent_chat(ws_tkt_hs)
    assert ws_tkt_hs.sent_json[0]["authenticated"] is True

    # 7. Full authenticated interactive session covering all message types, model prefs, tool hooks, approvals, replay, reset, interrupt
    t_adm = mgr.create_ticket(user_id="adm_1")

    class _PydanticCfg:
        def model_dump(self):
            return {"llm": {"task_roles": {}}}

    common_mod.set_dashboard_dependencies(settings=_PydanticCfg())

    fake_agent = MagicMock()
    fake_agent.is_admin = True
    fake_agent.interrupt.return_value = True
    fake_agent.reset = AsyncMock(return_value=3)
    fake_agent.confirm_action = AsyncMock(side_effect=[(True, "ok"), (False, "fail")])
    fake_agent.approve_for_session = AsyncMock(side_effect=[(True, "sess_ok"), (False, "sess_fail")])
    fake_agent.reject_action = AsyncMock(return_value="denied")

    tool_hook_holder = {}

    def _set_hook(fn):
        tool_hook_holder["fn"] = fn

    fake_agent.set_tool_event_listener.side_effect = _set_hook

    done_fut: asyncio.Future[dict[str, object]] = asyncio.get_running_loop().create_future()
    done_fut.set_result({"ok": True})
    ac_mod._pending_ui_acks["cmd_done"] = done_fut

    msgs = [
        "ping",
        "{bad_json",
        json.dumps({"type": "unknown_evt"}),
        json.dumps({"type": "ui_state", "command_id": "cmd_done", "state": "not_a_dict"}),
        json.dumps({"type": "ui_state", "command_id": "cmd_miss", "state": {"tab": "live"}}),
        json.dumps({"type": "interrupt"}),
        json.dumps({"type": "reset_session"}),
        json.dumps({"type": "authenticate", "token": "bad_tok"}),
        json.dumps({"type": "authenticate", "token": "view_k"}),
        json.dumps({"type": "interrupt"}),
        json.dumps({"type": "reset_session"}),
        json.dumps({"type": "approval_response", "action_id": "a1", "decision": "allow_once"}),
        json.dumps({"type": "message", "text": "hi"}),
        json.dumps({"type": "authenticate", "token": "adm_k"}),
        json.dumps({"type": "approval_response", "action_id": "a1", "decision": "allow_once"}),
        json.dumps({"type": "approval_response", "action_id": "a2", "decision": "allow_session"}),
        json.dumps({"type": "approval_response", "action_id": "a2b", "decision": "allow_session"}),
        json.dumps({"type": "approval_response", "action_id": "a3", "decision": "deny"}),
        json.dumps({"type": "approval_response", "action_id": "a4", "decision": "mystery"}),
        json.dumps({"type": "message", "text": "   "}),
        json.dumps({"type": "message", "text": "fast msg", "model": "fast"}),
        json.dumps({"type": "message", "text": "busy msg", "model": "deep_research"}),
        json.dumps({"type": "interrupt"}),
        json.dumps({"type": "message", "text": "fast msg 2", "model": "fast"}),
        json.dumps({"type": "reset_session"}),
        json.dumps({"type": "message", "text": "dr msg", "model": "deep_research"}),
        json.dumps({"type": "message", "text": "med msg", "model": "medium"}),
        json.dumps({"type": "message", "text": "cplx msg", "model": "complex"}),
        json.dumps({"type": "message", "text": "/help", "model": "auto"}),
    ]
    ws_full = _FakeWebSocket(
        headers={"x-api-key": "adm_k"},
        query_params={"ticket": "expired_tkt", "since_seq": "0"},
        incoming=msgs,
    )

    buffered = [
        {"seq": 1, "session_id": None, "type": "tick"},
        {"seq": 2, "session_id": "other_sid", "type": "tick"},
    ]

    async def _slow_handle(text: str, token_callback=None):
        if "fn" in tool_hook_holder:
            await tool_hook_holder["fn"]("start", {"tool": "calc", "input": {}})
            await tool_hook_holder["fn"]("start", {"tool": "calc", "input": {}})
            await tool_hook_holder["fn"]("result", {"tool": "calc", "summary": "done"})
            await tool_hook_holder["fn"]("other", {})
        if "fast" in text:
            await asyncio.sleep(0.05)
        if token_callback is not None:
            await token_callback("ok")
        return ("ok", None)

    fake_agent.handle = _slow_handle

    with (
        patch("monika.core.config.settings.load_settings", side_effect=RuntimeError("no yaml")),
        patch.object(ac_mod, "get_buffered_events_since", return_value=buffered),
        patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance") as mock_hub,
        patch("monika.application.agent.chat_agent.ChatAgent", return_value=fake_agent),
    ):
        mock_hub.return_value.get_open_requests.return_value = [{"id": "req1"}]
        mock_hub.return_value.approve = AsyncMock(side_effect=[None, RuntimeError("hub err")])
        mock_hub.return_value.reject = AsyncMock()
        await ac_mod.websocket_agent_chat(ws_full)

    # Verify invalid since_seq + ApprovalHub raising + generic exception & CancelledError exits
    ws_err = _FakeWebSocket(
        headers={"x-api-key": "adm_k"},
        query_params={"since_seq": "bad_int"},
        incoming=[RuntimeError("boom")],
    )
    with (
        patch("monika.core.config.settings.load_settings", return_value={"llm": {"task_roles": {}}}),
        patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance", side_effect=RuntimeError("hub err")),
        patch("monika.application.agent.chat_agent.ChatAgent", return_value=fake_agent),
    ):
        await ac_mod.websocket_agent_chat(ws_err)

    ws_cancel = _FakeWebSocket(
        headers={"x-api-key": "adm_k"},
        incoming=[asyncio.CancelledError()],
    )
    with (
        patch("monika.core.config.settings.load_settings", return_value={"llm": {"task_roles": {}}}),
        patch(
            "monika.domain.risk.approval_hub.ApprovalHub.get_instance",
            return_value=MagicMock(get_open_requests=MagicMock(return_value=[])),
        ),
        patch("monika.application.agent.chat_agent.ChatAgent", return_value=fake_agent),
    ):
        with pytest.raises(asyncio.CancelledError):
            await ac_mod.websocket_agent_chat(ws_cancel)

    # Verify finally cancels hanging turn_task cleanly even when turn_task fails on cancel
    ws_fin = _FakeWebSocket(
        headers={"x-api-key": "adm_k"},
        incoming=[json.dumps({"type": "message", "text": "go"})],
    )

    async def _hang_until_cancel(*_a, **_kw):
        await asyncio.sleep(5)

    cancel_agent = MagicMock(is_admin=True)
    cancel_agent.reset = AsyncMock(return_value=0)
    cancel_agent.handle = _hang_until_cancel

    with (
        patch("monika.core.config.settings.load_settings", return_value={"llm": {"task_roles": {}}}),
        patch(
            "monika.domain.risk.approval_hub.ApprovalHub.get_instance",
            return_value=MagicMock(get_open_requests=MagicMock(return_value=[])),
        ),
        patch("monika.application.agent.chat_agent.ChatAgent", return_value=cancel_agent),
    ):
        await ac_mod.websocket_agent_chat(ws_fin)


# ---------------------------------------------------------------------------
# ws/live_feed.py, ws/logs.py, ws/terminal_pty.py
# ---------------------------------------------------------------------------


async def test_ws_live_feed_all_branches(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")

    # Early rejections with close raising
    for ws_obj in (
        _FakeWebSocket(headers={"origin": "https://evil.example"}),
        _FakeWebSocket(query_params={"token": "adm_k"}),
        _FakeWebSocket(headers={"x-api-key": "wrong"}),
        _FakeWebSocket(query_params={"ticket": "expired_or_replayed"}),
    ):
        ws_obj.close_side_effect = RuntimeError("close fail")
        await lf_mod.websocket_live_feed(ws_obj)
        assert ws_obj.accepted is False

    with patch.object(lf_mod, "MAX_ACTIVE_WEBSOCKETS", 0):
        ws_busy = _FakeWebSocket(headers={"x-api-key": "adm_k"})
        ws_busy.close_side_effect = RuntimeError("close fail")
        await lf_mod.websocket_live_feed(ws_busy)

    # Handshake paths
    mgr = get_ws_ticket_manager()
    for hs_in in (
        [],
        [json.dumps({"type": "bad"})],
        [json.dumps({"type": "authenticate", "ticket": "bad_t"})],
        [json.dumps({"type": "authenticate", "token": "bad_t_tok"})],
        [json.dumps({"type": "authenticate", "token": "adm_k"})],
    ):
        ws_hs = _FakeWebSocket(incoming=hs_in)
        await lf_mod.websocket_live_feed(ws_hs)

    ws_hs_err = _FakeWebSocket(incoming=["{bad_json"])
    ws_hs_err.close_side_effect = RuntimeError("close fail")
    await lf_mod.websocket_live_feed(ws_hs_err)

    t_hs = mgr.create_ticket(user_id="u1")
    ws_hs_tkt = _FakeWebSocket(incoming=[json.dumps({"type": "authenticate", "ticket": t_hs})])
    await lf_mod.websocket_live_feed(ws_hs_tkt)

    # Full loop: since_seq, open_approvals, ping, authenticate, replay, steer/approve/reject, invalid json
    t_adm = mgr.create_ticket(user_id="u2")
    ws_view = _FakeWebSocket(
        headers={"x-api-key": "adm_k"},
        query_params={"since_seq": "0"},
        incoming=[
            "ping",
            json.dumps({"type": "authenticate"}),
            json.dumps({"type": "replay", "since_seq": 0}),
            json.dumps({"type": "steer", "message": "x"}),
            json.dumps({"type": "approve", "request_id": "r1"}),
            json.dumps({"type": "reject", "request_id": "r1"}),
            "{bad",
        ],
    )
    with (
        patch.object(lf_mod, "get_buffered_events_since", return_value=[{"seq": 1, "type": "tick"}]),
        patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance") as mock_hub,
    ):
        mock_hub.return_value.get_open_requests.return_value = [{"id": "r1"}]
        await lf_mod.websocket_live_feed(ws_view)

    ws_ops = _FakeWebSocket(
        headers={"x-api-key": "adm_k"},
        query_params={"ticket": "expired_tkt", "since_seq": "bad"},
        incoming=[
            "",
            json.dumps({"type": "steer"}),
            json.dumps({"type": "unknown_msg"}),
            json.dumps({"type": "steer", "payload": {"message": "go"}, "symbol": "EURUSD"}),
            json.dumps({"type": "approve", "request_id": "r1"}),
            json.dumps({"type": "reject", "request_id": "r2", "reason": "no"}),
        ],
    )
    with patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance") as mock_hub:
        mock_hub.return_value.get_open_requests.side_effect = RuntimeError("hub")
        mock_hub.return_value.steer = AsyncMock(return_value={"ok": True})
        mock_hub.return_value.approve = AsyncMock(return_value=(True, "approved"))
        mock_hub.return_value.reject = AsyncMock(return_value=(True, "rejected"))
        await lf_mod.websocket_live_feed(ws_ops)

    # Exercise _send_worker bytes, send failure, None sentinel, and QueueFull in finally
    class _BytesThenFullQueue(asyncio.Queue):
        def __init__(self, maxsize: int = 0):
            super().__init__(maxsize=2)
            self._count = 0

        def put_nowait(self, item):
            self._count += 1
            if item is None:
                raise asyncio.QueueFull()
            super().put_nowait(item)

    ws_bytes = _FakeWebSocket(headers={"x-api-key": "adm_k"}, query_params={"since_seq": "0"}, incoming=["ping"])
    with patch.object(lf_mod, "get_buffered_events_since", return_value=[b"raw_bytes_evt"]):
        await lf_mod.websocket_live_feed(ws_bytes)
        assert b"raw_bytes_evt" in ws_bytes.sent_bytes

    ws_worker_err = _FakeWebSocket(headers={"x-api-key": "adm_k"}, incoming=[])
    ws_worker_err.send_text_side_effect = RuntimeError("send fail")
    await lf_mod.websocket_live_feed(ws_worker_err)

    ws_qfull = _FakeWebSocket(headers={"x-api-key": "adm_k"}, incoming=[])
    with patch("asyncio.Queue", _BytesThenFullQueue):
        await lf_mod.websocket_live_feed(ws_qfull)

    # _send_worker receiving None sentinel naturally
    class _AutoNoneQueue(asyncio.Queue):
        async def get(self):
            if self.empty():
                return None
            return await super().get()

    ws_none = _FakeWebSocket(headers={"x-api-key": "adm_k"}, incoming=[])
    with patch("asyncio.Queue", _AutoNoneQueue):
        await lf_mod.websocket_live_feed(ws_none)

    # Outer exception & CancelledError & send_worker bytes/str/error
    ws_err = _FakeWebSocket(headers={"x-api-key": "adm_k"}, incoming=[RuntimeError("rx fail")])
    await lf_mod.websocket_live_feed(ws_err)

    ws_cancel = _FakeWebSocket(headers={"x-api-key": "adm_k"}, incoming=[asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        await lf_mod.websocket_live_feed(ws_cancel)


async def test_ws_logs_and_pty_all_branches(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")
    mgr = get_ws_ticket_manager()

    # ws/logs early gates
    await logs_mod.websocket_system_logs(_FakeWebSocket(headers={"origin": "https://evil.example"}))
    await logs_mod.websocket_system_logs(_FakeWebSocket(query_params={"token": "adm_k"}))
    await logs_mod.websocket_system_logs(_FakeWebSocket(headers={"x-api-key": "bad"}))
    await logs_mod.websocket_system_logs(_FakeWebSocket())

    t_ops = mgr.create_ticket(user_id="ops1")
    with patch(
        "monika.application.services.log_stream_service.LogStreamService.create_streamer",
        side_effect=ValueError("bad file"),
    ):
        await logs_mod.websocket_system_logs(_FakeWebSocket(query_params={"ticket": t_ops}))

    class _FakeStreamer:
        log_path = Path("monika.log")

        def __init__(self, mode: str):
            self.mode = mode
            self.stopped = False

        async def tail(self, poll_interval_seconds: float = 0.5):
            yield "line 1"
            if self.mode == "disconnect":
                raise WebSocketDisconnect(code=1000)
            if self.mode == "cancel":
                raise asyncio.CancelledError()
            raise RuntimeError("tail err")

        def stop(self):
            self.stopped = True

    for mode in ("disconnect", "cancel", "err"):
        st = _FakeStreamer(mode)
        with (
            patch("monika.application.services.log_stream_service.LogStreamService.create_streamer", return_value=st),
            patch(
                "monika.application.services.log_stream_service.LogStreamService.read_recent_lines",
                new_callable=AsyncMock,
                return_value={"lines": []},
            ),
        ):
            ws_l = _FakeWebSocket(headers={"x-api-key": "adm_k"}, query_params={"ticket": "expired_tkt"})
            if mode == "cancel":
                with pytest.raises(asyncio.CancelledError):
                    await logs_mod.websocket_system_logs(ws_l)
            else:
                await logs_mod.websocket_system_logs(ws_l)
            assert st.stopped is True

    # ws/terminal_pty early gates
    ws_off = _FakeWebSocket()
    ws_off.close_side_effect = RuntimeError("close fail")
    await pty_mod.websocket_terminal_pty(ws_off)

    monkeypatch.setenv("MONIKA_ENABLE_WEB_PTY", "true")
    await pty_mod.websocket_terminal_pty(_FakeWebSocket(headers={"origin": "https://evil.example"}))
    await pty_mod.websocket_terminal_pty(_FakeWebSocket(query_params={"token": "adm_k"}))
    await pty_mod.websocket_terminal_pty(_FakeWebSocket())
    await pty_mod.websocket_terminal_pty(_FakeWebSocket(headers={"x-api-key": "bad"}))
    await pty_mod.websocket_terminal_pty(_FakeWebSocket(headers={"x-forwarded-for": "198.51.100.7"}))

    # PTY interactive session (no process -> drain_output + echo bytes + resize/input/empty/disconnect)
    t_pty = mgr.create_ticket(user_id="adm1")

    class _FakePtyNoProc:
        def __init__(self):
            self.is_closed = False
            self.process = None
            self._drained = False

        def get_history(self):
            return "prev_history\n"

        async def resize(self, cols, rows):
            return None

        async def write_input(self, data):
            if data == "quit":
                self.is_closed = True

        def append_output(self, data):
            return [b"echo:" + data.encode()]

        def drain_output(self):
            if not self._drained:
                self._drained = True
                return "buffered_out"
            return ""

    fake_mgr = MagicMock()
    fake_mgr.get_or_create_session = AsyncMock(return_value=_FakePtyNoProc())
    fake_mgr.close_session = AsyncMock()
    with patch(
        "monika.application.services.onboarding_service.OnboardingService.get_pty_bridge_manager",
        return_value=fake_mgr,
    ):

        async def _slow_quit():
            await asyncio.sleep(0.08)
            return "quit"

        ws_pty1 = _FakeWebSocket(
            query_params={"ticket": t_pty},
            incoming=[
                "",
                json.dumps({"type": "resize", "cols": 100, "rows": 30}),
                json.dumps({"type": "input", "data": "ls"}),
                json.dumps({"type": "other"}),
                "{bad}",
            ],
        )
        # Ensure flusher ticks once before quit
        orig_rx = ws_pty1.receive_text

        async def _rx_with_delay():
            if not ws_pty1._incoming:
                await asyncio.sleep(0.07)
                return "quit"
            return await orig_rx()

        ws_pty1.receive_text = _rx_with_delay
        await pty_mod.websocket_terminal_pty(ws_pty1, session_id="s_noproc")
        assert ws_pty1.sent_bytes
        assert "buffered_out" in ws_pty1.sent_text

    # No-process flusher send_text raising WebSocketDisconnect
    pty_disc = _FakePtyNoProc()
    fake_mgr_disc = MagicMock()
    fake_mgr_disc.get_or_create_session = AsyncMock(return_value=pty_disc)
    fake_mgr_disc.close_session = AsyncMock()
    with patch(
        "monika.application.services.onboarding_service.OnboardingService.get_pty_bridge_manager",
        return_value=fake_mgr_disc,
    ):
        ws_pty_disc = _FakeWebSocket(headers={"x-api-key": "adm_k"}, query_params={"ticket": "expired_tkt"})

        async def _rx_disc():
            await asyncio.sleep(0.12)
            raise WebSocketDisconnect(code=1000)

        ws_pty_disc.receive_text = _rx_disc

        async def _send_disc(txt):
            if "buffered_out" in txt:
                raise WebSocketDisconnect(code=1000)
            ws_pty_disc.sent_text.append(txt)

        ws_pty_disc.send_text = _send_disc
        await pty_mod.websocket_terminal_pty(ws_pty_disc, session_id="s_disc")

    # No-process _flusher clean exit via is_closed becoming True after drain
    pty_clean = _FakePtyNoProc()
    pty_clean_orig_drain = pty_clean.drain_output

    def _drain_and_close():
        out = pty_clean_orig_drain()
        if not out:
            pty_clean.is_closed = True
        return out

    pty_clean.drain_output = _drain_and_close
    fake_mgr_clean = MagicMock()
    fake_mgr_clean.get_or_create_session = AsyncMock(return_value=pty_clean)
    fake_mgr_clean.close_session = AsyncMock()
    with patch(
        "monika.application.services.onboarding_service.OnboardingService.get_pty_bridge_manager",
        return_value=fake_mgr_clean,
    ):
        ws_pty_clean = _FakeWebSocket(headers={"x-api-key": "adm_k"})

        async def _rx_clean():
            await asyncio.sleep(0.15)
            raise WebSocketDisconnect(code=1000)

        ws_pty_clean.receive_text = _rx_clean
        await pty_mod.websocket_terminal_pty(ws_pty_clean, session_id="s_clean")

    # PTY with process.stdout + exception & cancel paths
    class _FakeStdout:
        def __init__(self, pty_ref, mode: str = "eof"):
            self._pty_ref = pty_ref
            self._mode = mode
            self._chunks = [b"out1", b""]

        async def read(self, n):
            await asyncio.sleep(0.03)
            if self._mode == "cancel":
                raise asyncio.CancelledError()
            if self._mode == "err":
                raise RuntimeError("stdout err")
            if self._mode == "close_mid":
                self._pty_ref.is_closed = True
                return b"last_chunk"
            if self._chunks:
                return self._chunks.pop(0)
            self._pty_ref.is_closed = True
            return b""

    class _FakePtyWithProc:
        def __init__(self, mode: str = "eof"):
            self.is_closed = False
            self.process = SimpleNamespace(stdout=_FakeStdout(self, mode))

        def get_history(self):
            return ""

        async def resize(self, c, r):
            return None

        async def write_input(self, data):
            return None

        def append_output(self, text):
            return []

    for mode, rx_in, slow_rx in [
        ("eof", ["cmd1", RuntimeError("rx err")], False),
        ("close_mid", ["cmd_mid"], True),
        ("err", [asyncio.CancelledError()], False),
        ("err", [], True),
        ("cancel", ["cmd2"], False),
    ]:
        fake_mgr2 = MagicMock()
        fake_mgr2.get_or_create_session = AsyncMock(return_value=_FakePtyWithProc(mode))
        fake_mgr2.close_session = AsyncMock()
        with patch(
            "monika.application.services.onboarding_service.OnboardingService.get_pty_bridge_manager",
            return_value=fake_mgr2,
        ):
            ws_pty2 = _FakeWebSocket(headers={"x-api-key": "adm_k"}, incoming=rx_in)
            if slow_rx:

                async def _slow_rx() -> str:
                    await asyncio.sleep(0.3)
                    raise WebSocketDisconnect(code=1000)

                ws_pty2.receive_text = _slow_rx
            ws_pty2.close_side_effect = RuntimeError("close err")
            await pty_mod.websocket_terminal_pty(ws_pty2)

    # Outer exception inside try (get_history raises) & empty pending in asyncio.wait & CancelledError
    fake_pty_boom = MagicMock()
    fake_pty_boom.get_history.side_effect = RuntimeError("history boom")
    fake_mgr_err = MagicMock()
    fake_mgr_err.get_or_create_session = AsyncMock(return_value=fake_pty_boom)
    fake_mgr_err.close_session = AsyncMock()
    with patch(
        "monika.application.services.onboarding_service.OnboardingService.get_pty_bridge_manager",
        return_value=fake_mgr_err,
    ):
        await pty_mod.websocket_terminal_pty(_FakeWebSocket(headers={"x-api-key": "adm_k"}))

    fake_mgr_c = MagicMock()
    fake_mgr_c.get_or_create_session = AsyncMock(return_value=_FakePtyWithProc("eof"))
    fake_mgr_c.close_session = AsyncMock()
    with patch(
        "monika.application.services.onboarding_service.OnboardingService.get_pty_bridge_manager",
        return_value=fake_mgr_c,
    ):
        ws_pty3 = _FakeWebSocket(headers={"x-api-key": "adm_k"})
        with patch("asyncio.wait", side_effect=asyncio.CancelledError()):
            with pytest.raises(asyncio.CancelledError):
                await pty_mod.websocket_terminal_pty(ws_pty3)

        ws_pty4 = _FakeWebSocket(headers={"x-api-key": "adm_k"})
        real_wait = asyncio.wait

        async def _wait_no_pending(coros, **_kw):
            done, pend = await real_wait(coros, return_when=asyncio.ALL_COMPLETED)
            return done, pend

        with patch("asyncio.wait", side_effect=_wait_no_pending):
            await pty_mod.websocket_terminal_pty(ws_pty4)

    ws_common.attach_ws_security_state(_FakeWebSocket(), fingerprint="fp-1", device_id="dev-1")
    fp_unreg, dev_unreg = ws_common.read_ws_security_state(_FakeWebSocket())
    assert fp_unreg == "" and dev_unreg is None


async def test_ws_logs_disconnect_watcher_stops_idle_streamer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify idle /ws/logs exits promptly on websocket.disconnect, non-dict frames, or no-receive mocks."""
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")

    class _IdleStreamer:
        log_path = Path("monika.log")

        def __init__(self) -> None:
            self.stopped = False

        async def tail(self, poll_interval_seconds: float = 0.5):
            while not self.stopped:
                await asyncio.sleep(poll_interval_seconds)
                yield "tick"

        def stop(self) -> None:
            self.stopped = True

    class _AsgiReceiveWebSocket(_FakeWebSocket):
        def __init__(self, frames: list[dict[str, str]]) -> None:
            super().__init__(headers={"x-api-key": "adm_k"})
            self._frames = list(frames)

        async def receive(self) -> dict[str, str]:
            await asyncio.sleep(0.01)
            return self._frames.pop(0) if self._frames else {"type": "websocket.disconnect"}

    with patch(
        "monika.application.services.log_stream_service.LogStreamService.read_recent_lines",
        new_callable=AsyncMock,
        return_value={"lines": []},
    ):
        # 1. ASGI receive() gets a non-disconnect dict followed by websocket.disconnect while tail() is idle
        st_idle = _IdleStreamer()
        with patch(
            "monika.application.services.log_stream_service.LogStreamService.create_streamer", return_value=st_idle
        ):
            ws_asgi = _AsgiReceiveWebSocket([{"type": "websocket.receive"}, {"type": "websocket.disconnect"}])
            await asyncio.wait_for(logs_mod.websocket_system_logs(ws_asgi), timeout=2.0)
        assert st_idle.stopped is True

        # 2. receive_text() emits a non-dict string frame then raises WebSocketDisconnect
        st_txt = _IdleStreamer()
        with patch(
            "monika.application.services.log_stream_service.LogStreamService.create_streamer", return_value=st_txt
        ):
            ws_txt = _FakeWebSocket(headers={"x-api-key": "adm_k"}, incoming=["ping"])
            await asyncio.wait_for(logs_mod.websocket_system_logs(ws_txt), timeout=2.0)
        assert st_txt.stopped is True

        # 3. Minimal mock without receive or receive_text falls back directly to _pump_logs()
        class _QuickEndStreamer:
            log_path = Path("monika.log")

            def __init__(self) -> None:
                self.stopped = False

            async def tail(self, poll_interval_seconds: float = 0.5):
                yield "only line"

            def stop(self) -> None:
                self.stopped = True

        st_min = _QuickEndStreamer()
        ws_no_rx = _FakeWebSocket(headers={"x-api-key": "adm_k"})
        monkeypatch.setattr(ws_no_rx, "receive_text", None)
        with patch(
            "monika.application.services.log_stream_service.LogStreamService.create_streamer", return_value=st_min
        ):
            await logs_mod.websocket_system_logs(ws_no_rx)
        assert st_min.stopped is True
        assert any(m.get("line") == "only line" for m in ws_no_rx.sent_json)

        # 4. Pending tail task that returns normally upon cancel covers finished_task.exception() retrieval
        class _GracefulCancelStreamer(_IdleStreamer):
            async def tail(self, poll_interval_seconds: float = 0.5):
                try:
                    await asyncio.sleep(poll_interval_seconds)
                except asyncio.CancelledError:
                    return
                if self.stopped:
                    return
                yield "unreachable_graceful"

        st_grace = _GracefulCancelStreamer()
        with patch(
            "monika.application.services.log_stream_service.LogStreamService.create_streamer", return_value=st_grace
        ):
            ws_grace = _AsgiReceiveWebSocket([{"type": "websocket.disconnect"}])
            await asyncio.wait_for(logs_mod.websocket_system_logs(ws_grace), timeout=2.0)
        assert st_grace.stopped is True
