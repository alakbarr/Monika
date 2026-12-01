from __future__ import annotations

import hmac
import hashlib
import logging
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import starlette.websockets
from fastapi.testclient import TestClient

from monika.core.security.http_auth import resolve_client_locality
from monika.interfaces.cli.context import validate_cli_export_path
from monika.interfaces.dashboard.api import app as dashboard_app
from monika.interfaces.dashboard.routes.config import _mask_sensitive_data, _mask_yaml_text
from monika.interfaces.gateway.api_server import _webhook_http_status
from monika.application.services.pairing_service import PairingManager
from monika.interfaces.gateway.webhook_ingress import (
    WebhookIngressRouter,
    WebhookIngressStatus,
    WebhookSignatureVerifier,
    get_webhook_router,
)


def test_static_extension_bypass_and_query_token_blocked() -> None:
    from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app

    client = TestClient(assemble_unified_dashboard_app())
    with patch.dict("os.environ", {"DASHBOARD_API_KEY": "adm_secret", "DASHBOARD_API_KEYS": ""}):
        res_bypass = client.get("/api/v1/overview.js")
        assert res_bypass.status_code == 401

        res_query = client.get("/api/v1/overview?token=adm_secret")
        assert res_query.status_code == 401


def test_resolve_client_locality_rejects_forwarded_localhost() -> None:
    host, is_local = resolve_client_locality("127.0.0.1", {"X-Forwarded-For": "203.0.113.99"})
    assert host == "203.0.113.99"
    assert is_local is False

    host_ok, is_local_ok = resolve_client_locality("127.0.0.1", {})
    assert host_ok == "127.0.0.1"
    assert is_local_ok is True


def test_ws_agent_chat_rbac_and_idor_enforced() -> None:
    from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app

    client = TestClient(assemble_unified_dashboard_app())
    env = {"DASHBOARD_API_KEYS": "viewer:view_k,operator:ops_k,admin:adm_k", "DASHBOARD_API_KEY": ""}
    with patch.dict("os.environ", env):
        # 1. VIEWER cannot reset_session or interrupt
        with client.websocket_connect("/ws/agent-chat", headers={"X-API-Key": "view_k"}) as ws:
            init_msg = ws.receive_json()
            assert init_msg["role"] == "viewer"
            ws.send_json({"type": "reset_session"})
            err = ws.receive_json()
            assert err["type"] == "error"
            assert "Forbidden" in err["message"]

            ws.send_json({"type": "interrupt"})
            err2 = ws.receive_json()
            assert err2["type"] == "error"
            assert "Forbidden" in err2["message"]

        # 2. Non-ADMIN cannot access telegram:* cross-channel session_id
        with pytest.raises(starlette.websockets.WebSocketDisconnect) as exc_idor:
            with client.websocket_connect(
                "/ws/agent-chat?session_id=telegram:12345",
                headers={"X-API-Key": "ops_k"},
            ):
                pass
        assert exc_idor.value.code == 1008


def test_ws_terminal_disabled_by_default_and_no_task_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app

    client = TestClient(assemble_unified_dashboard_app())
    monkeypatch.delenv("MONIKA_ENABLE_WEB_PTY", raising=False)
    with patch.dict("os.environ", {"DASHBOARD_API_KEY": "adm_k"}):
        with pytest.raises(starlette.websockets.WebSocketDisconnect) as exc:
            with client.websocket_connect("/ws/terminal", headers={"X-API-Key": "adm_k"}):
                pass
        assert exc.value.code == 1008

    monkeypatch.setenv("MONIKA_ENABLE_WEB_PTY", "true")
    close_calls: list[str] = []

    class FakePtySession:
        is_closed = False
        process = None

        def get_history(self) -> str:
            return ""

        async def write_input(self, _data: str) -> None:
            return None

        def append_output(self, _data: str) -> list[bytes]:
            return []

        def drain_output(self) -> str:
            return ""

        async def resize(self, _c: int, _r: int) -> None:
            return None

    class FakePtyMgr:
        async def get_or_create_session(self, _sid: str) -> FakePtySession:
            return FakePtySession()

        async def close_session(self, sid: str) -> None:
            close_calls.append(sid)

    with (
        patch.dict("os.environ", {"DASHBOARD_API_KEY": "adm_k"}),
        patch("monika.infrastructure.sandboxes.pty_bridge.get_pty_bridge_manager", return_value=FakePtyMgr()),
    ):
        with client.websocket_connect("/ws/pty/test_pty_1", headers={"X-API-Key": "adm_k"}) as ws:
            banner = ws.receive_text()
            assert "test_pty_1" in banner
        assert close_calls == ["test_pty_1"]


@pytest.mark.asyncio
async def test_uploads_chart_config_and_memory_rbac(db_session) -> None:
    import httpx
    from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app

    transport = httpx.ASGITransport(app=assemble_unified_dashboard_app())
    env = {"DASHBOARD_API_KEYS": "viewer:view_k,operator:ops_k", "DASHBOARD_API_KEY": ""}
    with patch.dict("os.environ", env):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # VIEWER blocked on POST /uploads
            res_up = await client.post(
                "/api/v1/uploads",
                headers={"X-API-Key": "view_k"},
                files={"file": ("test.png", b"\x89PNG\r\n\x1a\n", "image/png")},
            )
            assert res_up.status_code == 403

            # VIEWER blocked on PUT /market/chart-config
            res_cc = await client.put(
                "/api/v1/market/chart-config",
                headers={"X-API-Key": "view_k"},
                json={"scope": "global", "config": {}},
            )
            assert res_cc.status_code == 403

            # Unauthenticated blocked on GET /memory/reflections and POST /memory/search
            res_get = await client.get("/api/v1/memory/reflections")
            assert res_get.status_code == 401
            res_search = await client.post("/api/v1/memory/search", json={"query": "gold"})
            assert res_search.status_code == 401


def test_config_masking_handles_plural_keys_and_lists() -> None:
    raw = {
        "api_keys": ["secret-1", "secret-2"],
        "gemini_api_keys": ["AIzaTest1234567890"],
        "secrets": {"signing_key": "topsecret"},
        "max_tokens": 4096,
        "tokens": 1200,
    }
    masked = _mask_sensitive_data(raw)
    assert masked["api_keys"] == ["********", "********"]
    assert masked["gemini_api_keys"] == ["********"]
    assert masked["secrets"]["signing_key"] == "********"
    assert masked["max_tokens"] == 4096
    assert masked["tokens"] == 1200

    yaml_text = "gemini_api_keys:\n  - key_alpha\n  - key_beta\nmax_tokens: 4096\n"
    masked_yaml = _mask_yaml_text(yaml_text)
    assert "key_alpha" not in masked_yaml
    assert "key_beta" not in masked_yaml
    assert "max_tokens: 4096" in masked_yaml


def test_skill_deprecate_and_plugin_uninstall_reject_injection() -> None:
    from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app

    client = TestClient(assemble_unified_dashboard_app())
    with patch.dict("os.environ", {"DASHBOARD_API_KEY": "adm_k"}):
        res_skill = client.post(
            "/api/v1/skills/..%5C..%5Csecrets/deprecate",
            headers={"X-API-Key": "adm_k"},
            json={"reason": "test"},
        )
        assert res_skill.status_code in (400, 404)

        res_pkg = client.post(
            "/api/v1/plugins/uninstall",
            headers={"X-API-Key": "adm_k"},
            json={"package_name": "evil; rm -rf /"},
        )
        assert res_pkg.status_code == 400


def test_gateway_chat_completions_rbac_and_webhook_status() -> None:
    assert _webhook_http_status(WebhookIngressStatus.INVALID_SIGNATURE) == 401
    assert _webhook_http_status(WebhookIngressStatus.EXPIRED_TIMESTAMP) == 401
    assert _webhook_http_status(WebhookIngressStatus.REPLAY_DETECTED) == 409
    assert _webhook_http_status(WebhookIngressStatus.INVALID_PAYLOAD) == 400
    assert _webhook_http_status(WebhookIngressStatus.HANDLER_ERROR) == 500
    assert _webhook_http_status(WebhookIngressStatus.SUCCESS) == 202

    from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app

    client = TestClient(assemble_unified_dashboard_app())
    env = {"DASHBOARD_API_KEYS": "viewer:view_k,operator:ops_k", "DASHBOARD_API_KEY": ""}
    with patch.dict("os.environ", env):
        res_viewer = client.post(
            "/v1/chat/completions",
            headers={"X-API-Key": "view_k"},
            json={"model": "monika-trader", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert res_viewer.status_code == 403


@pytest.mark.asyncio
async def test_webhook_body_ts_replay_future_skew_and_secret_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = b'{"event_type":"ping"}'
    now = 1_700_000_000.0
    verifier = WebhookSignatureVerifier(primary_secret="sec_one")
    sig = hmac.new(b"sec_one", body, hashlib.sha256).hexdigest()

    router = WebhookIngressRouter(verifier=verifier, nonce_db_path=tmp_path / "nonces.db")

    # Future skew > 30s rejected
    res_future = await router.process_event(
        body,
        {"X-Signature": sig, "X-Timestamp": str(now + 45.0)},
        now=now,
    )
    assert res_future.status == WebhookIngressStatus.EXPIRED_TIMESTAMP

    # Replay detected even if attacker swaps X-Nonce / X-Request-Id
    res_ok = await router.process_event(
        body,
        {"X-Signature": sig, "X-Timestamp": str(now), "X-Nonce": "nonce-a"},
        now=now,
    )
    assert res_ok.status in (WebhookIngressStatus.SUCCESS, WebhookIngressStatus.UNHANDLED_EVENT)

    res_replay = await router.process_event(
        body,
        {"X-Signature": sig, "X-Timestamp": str(now), "X-Nonce": "nonce-attacker-b"},
        now=now,
    )
    assert res_replay.status == WebhookIngressStatus.REPLAY_DETECTED

    # Dynamic secret rotation updates verifier
    WebhookIngressRouter.reset()
    try:
        monkeypatch.setenv("WEBHOOK_SECRET", "rot_1")
        r_rot = get_webhook_router()
        assert r_rot.verifier is not None and r_rot.verifier.primary_secret == b"rot_1"
        monkeypatch.setenv("WEBHOOK_SECRET", "rot_2")
        r_rot2 = get_webhook_router()
        assert r_rot2.verifier is not None and r_rot2.verifier.primary_secret == b"rot_2"
    finally:
        WebhookIngressRouter.reset()


def test_pairing_cooldown_lockout_and_no_cleartext_otp_log(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    mgr = PairingManager(store_path=str(tmp_path / "paired.json"))
    with caplog.at_level(logging.INFO):
        msg1, otp1 = mgr.create_pairing_request("telegram", "u_sec_1", username="alice")
        assert otp1 != ""
        assert "AUTHORIZATION" in msg1
        # Cleartext OTP must NEVER appear in logs
        assert all(otp1 not in rec.getMessage() for rec in caplog.records)

        # Immediate re-request during cooldown blocked (prevents resetting attempts)
        msg_cd, otp_cd = mgr.create_pairing_request("telegram", "u_sec_1", username="alice")
        assert otp_cd == ""
        assert "already pending" in msg_cd.lower()

        # Exhaust attempts -> triggers lockout
        for _ in range(3):
            ok, _ = mgr.verify_pairing_code("telegram", "u_sec_1", "0000-0000")
            assert ok is False
        msg_lock, otp_lock = mgr.create_pairing_request("telegram", "u_sec_1", username="alice")
        assert otp_lock == ""
        assert "temporarily locked" in msg_lock.lower()


def test_cli_export_boundary_check(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        validate_cli_export_path("../outside_repo.json")
    with pytest.raises(ValueError):
        validate_cli_export_path(".env")
    safe = validate_cli_export_path("report_safe.json")
    assert safe.name == "report_safe.json"
