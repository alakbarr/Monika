"""Tests for mkd_* middleware auth, 409 Target-Node guard, IP lockout, and 4-channel WS revocation."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from fastapi import Response
from httpx import ASGITransport, AsyncClient
import pytest

from monika.core.container import get_container
from monika.core.security.device_tokens import get_or_create_node_identity, get_pairing_ip_limiter
from monika.core.security.http_auth import LOCAL_SESSION_COOKIE_NAME, LocalAdminTokenManager, get_ws_ticket_manager
from monika.interfaces.dashboard import api as api_mod
from monika.interfaces.dashboard import middleware as mw_mod
from monika.interfaces.dashboard.routes.ws import agent_chat as ws_chat_mod
from monika.interfaces.dashboard.routes.ws import common as ws_common_mod
from monika.interfaces.dashboard.routes.ws import live_feed as ws_live_mod
from monika.interfaces.dashboard.routes.ws import logs as ws_logs_mod
from monika.interfaces.dashboard.routes.ws import terminal_pty as ws_pty_mod


class _StubPairingStore:
    def __init__(self, valid_token: str = "mkd_valid_device_token_123", device_id: str = "dev_abc") -> None:
        self.valid_token = valid_token
        self.device_id = device_id
        self.seen_calls: list[tuple[str, str | None]] = []
        self.raise_on_verify = False
        self.raise_on_touch = False

    async def verify_device_token(self, token: str) -> str | None:
        if self.raise_on_verify:
            raise RuntimeError("verify error")
        return self.device_id if token == self.valid_token else None

    async def touch_device_seen(self, *, device_id: str, client_ip: str | None = None) -> None:
        if self.raise_on_touch:
            raise RuntimeError("touch error")
        self.seen_calls.append((device_id, client_ip))

    async def create_challenge(self, **_kw: object) -> object:
        raise NotImplementedError

    async def consume_challenge(self, **_kw: object) -> tuple[bool, str | None, str]:
        raise NotImplementedError

    async def create_device(self, **_kw: object) -> object:
        raise NotImplementedError

    async def list_devices(self, **_kw: object) -> list[object]:
        return []

    async def revoke_device(self, _device_id: str) -> bool:
        return True

    async def update_push_token(self, **_kw: object) -> bool:
        return True

    async def get_onboarding_state(self) -> object:
        raise NotImplementedError

    async def upsert_onboarding_state(self, **_kw: object) -> object:
        raise NotImplementedError


@pytest.mark.asyncio
async def test_middleware_device_auth_409_guard_and_pair_lockout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_mw"))
    monkeypatch.delenv("DASHBOARD_API_KEY", raising=False)
    monkeypatch.delenv("DASHBOARD_ALLOWED_IPS", raising=False)
    get_pairing_ip_limiter().clear()

    container = get_container()
    stub_store = _StubPairingStore()
    container.register_instance("device_pairing_store", stub_store)

    try:
        local_node = get_or_create_node_identity(label="PC Lokal", deployment_mode="local")
        transport = ASGITransport(app=api_mod.app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Remote request without DASHBOARD_API_KEY and without mkd_* still fails closed with 403
            r403 = await client.get("/api/v1/auth/status", headers={"X-Forwarded-For": "100.64.0.10"})
            assert r403.status_code == 403

            # 2. Remote request WITH valid X-Device-Token: mkd_* succeeds even if DASHBOARD_API_KEY is unset
            r200 = await client.get(
                "/api/v1/auth/status",
                headers={"X-Forwarded-For": "100.64.0.10", "X-Device-Token": "mkd_valid_device_token_123"},
            )
            assert r200.status_code == 200
            assert stub_store.seen_calls[-1] == ("dev_abc", "100.64.0.10")

            # 3. Invalid/revoked mkd_* fails closed 401
            r401 = await client.get(
                "/api/v1/auth/status",
                headers={"X-Forwarded-For": "100.64.0.10", "X-Device-Token": "mkd_revoked_token_999"},
            )
            assert r401.status_code == 401

            # 4. DB verification exception fails closed 401; touch_device_seen failure stays non-fatal
            stub_store.raise_on_verify = True
            r401_err = await client.get(
                "/api/v1/auth/status",
                headers={"X-Forwarded-For": "100.64.0.10", "X-Device-Token": "mkd_valid_device_token_123"},
            )
            assert r401_err.status_code == 401
            stub_store.raise_on_verify = False

            stub_store.raise_on_touch = True
            r200_touch_err = await client.get(
                "/api/v1/auth/status",
                headers={"X-Forwarded-For": "100.64.0.10", "X-Device-Token": "mkd_valid_device_token_123"},
            )
            assert r200_touch_err.status_code == 200
            stub_store.raise_on_touch = False

            # 5. X-Monika-Target-Node-Id mismatch -> 409 Conflict; matching node_id -> allowed to route
            r409 = await client.post(
                "/api/v1/kill",
                headers={
                    "X-Device-Token": "mkd_valid_device_token_123",
                    "X-Monika-Target-Node-Id": "nd_deadbeefcafe",
                },
            )
            assert r409.status_code == 409

            # 6. Tauri / Android native origin accepted with local session CSRF cookie on localhost
            monkeypatch.setattr(LocalAdminTokenManager, "verify_token", staticmethod(lambda t: t == "loc_sess_tok"))

            async def _fake_call_next(_req: Any) -> Response:
                return Response(status_code=200)

            fake_req_native: Any = SimpleNamespace(
                client=SimpleNamespace(host="127.0.0.1"),
                headers={"Origin": "tauri://localhost", "X-Monika-Target-Node-Id": local_node.node_id},
                url=SimpleNamespace(path="/api/v1/some-action"),
                method="POST",
                query_params={},
                cookies={LOCAL_SESSION_COOKIE_NAME: "loc_sess_tok"},
                state=SimpleNamespace(),
            )
            res_native = await mw_mod.verify_api_key_request(fake_req_native, _fake_call_next)
            assert res_native.status_code == 200

            # 7. /api/v1/remote/pair/exchange bypasses API key gate when unlocked, returns 429 when locked out
            fake_pair_req: Any = SimpleNamespace(
                client=SimpleNamespace(host="100.64.0.88"),
                headers={"X-Forwarded-For": "100.64.0.88"},
                url=SimpleNamespace(path="/api/v1/remote/pair/exchange"),
                method="POST",
                query_params={},
                cookies={},
                state=SimpleNamespace(),
            )
            res_pair_open = await mw_mod.verify_api_key_request(fake_pair_req, _fake_call_next)
            assert res_pair_open.status_code == 200
            limiter = get_pairing_ip_limiter()
            for _ in range(3):
                limiter.record_failure("100.64.0.88")
            res_pair_locked = await mw_mod.verify_api_key_request(fake_pair_req, _fake_call_next)
            assert res_pair_locked.status_code == 429
            assert int(res_pair_locked.headers["Retry-After"]) >= 1
    finally:
        get_pairing_ip_limiter().clear()
        container.reset()


class _FakeWebSocket:
    def __init__(
        self,
        *,
        headers: dict[str, str] | None = None,
        query_params: dict[str, str] | None = None,
        client_host: str = "100.64.0.22",
        recv_messages: list[str] | None = None,
    ) -> None:
        self.headers = headers or {}
        self.query_params = query_params or {}
        self.cookies: dict[str, str] = {}
        self.client = SimpleNamespace(host=client_host)
        self.state = SimpleNamespace()
        self.accepted = False
        self.closed_codes: list[tuple[int, str]] = []
        self.sent_json: list[dict[str, object]] = []
        self._recv = list(recv_messages or [])

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_codes.append((code, reason))

    async def send_json(self, payload: dict[str, object]) -> None:
        self.sent_json.append(payload)

    async def send_text(self, _text: str) -> None:
        return None

    async def receive_text(self) -> str:
        from fastapi import WebSocketDisconnect

        if self._recv:
            return self._recv.pop(0)
        raise WebSocketDisconnect()


@pytest.mark.asyncio
async def test_ws_4_channel_device_token_auth_and_instant_revoke(monkeypatch: pytest.MonkeyPatch) -> None:
    container = get_container()
    stub_store = _StubPairingStore(valid_token="mkd_ws_owner_tok", device_id="dev_ws_1")
    container.register_instance("device_pairing_store", stub_store)
    ws_common_mod._DEVICE_WS_CONNECTIONS.clear()
    get_ws_ticket_manager().clear()
    monkeypatch.setenv("MONIKA_ENABLE_WEB_PTY", "true")

    try:
        # 1. Origin allowlist includes Tauri / Android WebView origins
        ws_tauri: Any = _FakeWebSocket(headers={"origin": "tauri://localhost"})
        assert ws_common_mod.is_origin_allowed(ws_tauri, is_localhost=False) is True

        # 2. DeviceSessionAdapter registration & parallel revocation across all 4 channels (<100ms)
        adapter = ws_common_mod.DashboardDeviceWsSessionAdapter()
        s_live: Any = _FakeWebSocket()
        s_chat: Any = _FakeWebSocket()
        s_logs: Any = _FakeWebSocket()
        s_pty: Any = _FakeWebSocket()
        for ws in (s_live, s_chat, s_logs, s_pty):
            ws_common_mod.register_device_ws("dev_ws_1", ws)
        assert adapter.count_device_sockets("dev_ws_1") == 4
        closed_n = await adapter.close_device_sockets("dev_ws_1", code=1008, reason="Device revoked")
        assert closed_n == 4
        assert adapter.count_device_sockets("dev_ws_1") == 0
        assert all(s.closed_codes == [(1008, "Device revoked")] for s in (s_live, s_chat, s_logs, s_pty))
        assert await adapter.close_device_sockets("dev_ws_1") == 0

        # Also test unregister fallback without explicit device_id & partial buckets & exception fallback
        ws_common_mod.unregister_device_ws(s_live, device_id="nonexistent")
        ws_common_mod.register_device_ws("dev_ws_2", s_live)
        ws_common_mod.register_device_ws("dev_ws_2", s_chat)
        ws_common_mod.unregister_device_ws(s_live, device_id="dev_ws_2")
        ws_common_mod.unregister_device_ws(s_live)  # s_chat stays in bucket
        ws_common_mod.unregister_device_ws(s_chat)
        assert adapter.count_device_sockets("dev_ws_2") == 0

        # Valid WS ticket carries device_id onto socket security state
        ws_ticket_tok = ws_common_mod.get_ws_ticket_manager().create_ticket(
            user_id="owner", device_id="dev_ws_1", fingerprint="fp1"
        )
        ws_tkt: Any = _FakeWebSocket(query_params={"ticket": ws_ticket_tok})
        closed_early, p_uid, d_id, authed = await ws_common_mod.resolve_ws_pre_accept_auth(
            ws_tkt,
            client_host="100.64.0.22",
            is_localhost=False,
            ws_logger=ws_common_mod.logger,
            log_prefix="[TestWS]",
        )
        assert closed_early is False and p_uid == "owner" and d_id == "dev_ws_1" and authed is True

        # _verify_device_token_for_ws fails closed when store raises
        class _RaisingPairingStore(_StubPairingStore):
            async def verify_device_token(self, token: str) -> str | None:
                raise RuntimeError("db err")

        container.register_instance("device_pairing_store", _RaisingPairingStore())
        assert await ws_common_mod._verify_device_token_for_ws("mkd_ws_owner_tok") is None
        container.register_instance("device_pairing_store", stub_store)

        # 3. Pre-accept device token auth across /ws/logs & /ws/terminal & /ws/live-feed & /ws/agent-chat
        from monika.application.services.log_stream_service import LogStreamService

        class _FakeStreamer:
            log_path = Path("monika.log")

            async def tail(self, **_kw: object):
                if False:
                    yield ""

            def stop(self) -> None:
                return None

        monkeypatch.setattr(LogStreamService, "create_streamer", staticmethod(lambda **_kw: _FakeStreamer()))
        monkeypatch.setattr(
            LogStreamService,
            "read_recent_lines",
            staticmethod(AsyncMock(return_value={"lines": [], "file": "monika.log"})),
        )
        ws_logs_dev: Any = _FakeWebSocket(headers={"x-device-token": "mkd_ws_owner_tok"})
        await ws_logs_mod.websocket_system_logs(ws_logs_dev)
        assert ws_logs_dev.accepted is True and adapter.count_device_sockets("dev_ws_1") == 0

        from monika.application.services.onboarding_service import OnboardingService

        fake_pty_sess = SimpleNamespace(
            is_closed=True,
            process=None,
            get_history=lambda: "",
            drain_output=lambda: "",
        )
        fake_pty_mgr = SimpleNamespace(
            get_or_create_session=AsyncMock(return_value=fake_pty_sess),
            close_session=AsyncMock(),
        )
        monkeypatch.setattr(OnboardingService, "get_pty_bridge_manager", staticmethod(lambda: fake_pty_mgr))
        ws_pty_dev: Any = _FakeWebSocket(headers={"x-device-token": "mkd_ws_owner_tok"})
        await ws_pty_mod.websocket_terminal_pty(ws_pty_dev)
        assert ws_pty_dev.accepted is True

        # Ticket auth populates device_id on /ws/logs & /ws/terminal
        t1 = get_ws_ticket_manager().create_ticket(user_id="owner", device_id="dev_ws_1", fingerprint="fp1")
        ws_logs_tkt: Any = _FakeWebSocket(query_params={"ticket": t1})
        await ws_logs_mod.websocket_system_logs(ws_logs_tkt)
        assert ws_logs_tkt.accepted is True

        t2 = get_ws_ticket_manager().create_ticket(user_id="owner", device_id="dev_ws_1", fingerprint="fp1")
        ws_pty_tkt: Any = _FakeWebSocket(query_params={"ticket": t2})
        await ws_pty_mod.websocket_terminal_pty(ws_pty_tkt)
        assert ws_pty_tkt.accepted is True

        # In-band auth with mkd_* token on /ws/live-feed and /ws/agent-chat
        ws_live_inband: Any = _FakeWebSocket(recv_messages=['{"type":"authenticate","token":"mkd_ws_owner_tok"}'])
        await ws_live_mod.websocket_live_feed(ws_live_inband)
        assert ws_live_inband.accepted is True

        t_live = get_ws_ticket_manager().create_ticket(user_id="owner", device_id="dev_ws_1", fingerprint="fp1")
        ws_live_tkt_inband: Any = _FakeWebSocket(recv_messages=[f'{{"type":"authenticate","ticket":"{t_live}"}}'])
        await ws_live_mod.websocket_live_feed(ws_live_tkt_inband)
        assert ws_live_tkt_inband.accepted is True

        monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {})
        ws_chat_inband: Any = _FakeWebSocket(
            recv_messages=[
                '{"type":"authenticate","token":"mkd_ws_owner_tok"}',
                '{"type":"authenticate","token":"mkd_ws_owner_tok"}',
            ]
        )
        monkeypatch.setattr(ws_chat_mod, "resolve_container_dependency", lambda *_a: {"llm": {}})

        class _StubAgent:
            is_admin = False

        monkeypatch.setattr(ws_chat_mod, "authorize_ws_chat_session", lambda _s, _u: (True, "dash:owner:1", ""))
        await ws_chat_mod.websocket_agent_chat(ws_chat_inband, container=container)
        assert ws_chat_inband.accepted is True
    finally:
        ws_common_mod._DEVICE_WS_CONNECTIONS.clear()
        get_ws_ticket_manager().clear()
        container.reset()
