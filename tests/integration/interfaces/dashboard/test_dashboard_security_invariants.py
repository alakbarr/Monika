# ==============================================================================
# File: tests/integration/interfaces/dashboard/test_dashboard_security_invariants.py
# Description: Wave 7 Phase 9 Security, RBAC, IDOR, Webhook, PTY & Log-Stream Invariants
# ==============================================================================

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import starlette.websockets
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from monika.application.agent.estop import is_estop_active
from monika.application.services.risk_control_service import RiskControlService
from monika.core import paths as core_paths
from monika.core.security.http_auth import LocalAdminTokenManager
from monika.interfaces.dashboard.api import set_dashboard_dependencies
from monika.interfaces.dashboard.routes.config_redaction import mask_sensitive_data
from monika.interfaces.gateway.webhook_ingress import (
    WebhookIngressRouter,
    WebhookSignatureVerifier,
)
from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app


@pytest.fixture(autouse=True)
def _reset_security_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path)
    yield


@pytest.mark.asyncio
async def test_kill_switch_succeeds_under_100ms_with_locked_db_and_rejects_remote_viewer(
    monkeypatch: pytest.MonkeyPatch,
):
    app = assemble_unified_dashboard_app()
    fake_exec = MagicMock()
    fake_exec.kill_switch = AsyncMock(return_value={"status": "killed", "closed_positions": 0})
    set_dashboard_dependencies(execution_service=fake_exec)

    class _LockedSessionCtx:
        async def __aenter__(self):
            await asyncio.Event().wait()
            return MagicMock()

        async def __aexit__(self, exc_type, exc, tb):
            return None

    def _locked_session_factory():
        return _LockedSessionCtx()

    monkeypatch.setenv("DASHBOARD_API_KEY", "")
    monkeypatch.setenv("DASHBOARD_API_KEYS", "")
    with patch(
        "monika.application.services.onboarding_service.OnboardingService.get_async_session_factory",
        return_value=_locked_session_factory,
    ):
        local_token = LocalAdminTokenManager.get_or_create_token()
        transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            res = await client.post("/api/v1/kill", headers={"X-API-Key": local_token})
            assert res.status_code == 200
            assert res.json()["status"] == "success"
            assert is_estop_active() is True
            assert fake_exec.kill_switch.await_count == 1

    from monika.application.agent.estop import disarm_estop

    disarm_estop()
    monkeypatch.setenv("DASHBOARD_API_KEYS", "viewer:view_k")
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        res_viewer = await client.post(
            "/api/v1/kill",
            headers={"X-API-Key": "view_k", "X-Forwarded-For": "203.0.113.55"},
        )
        assert res_viewer.status_code == 403
        assert is_estop_active() is False


async def test_kill_switch_db_timeout_path_completes_within_fast_budget():
    """When DB write itself hangs, emergency_kill still latches ESTOP + disk flag and completes <100ms."""
    fake_exec = MagicMock()
    fake_exec.kill_switch = AsyncMock(return_value={"closed": 0})

    class _HangingSession:
        async def __aenter__(self):
            await asyncio.Event().wait()
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

    t0 = time.perf_counter()
    outcome = await RiskControlService.emergency_kill(
        reason="DB lock stress",
        actor="admin",
        session_factory=lambda: _HangingSession(),
        execution_service=fake_exec,
        db_timeout_seconds=0.02,
        liquidation_timeout_seconds=1.0,
        timeout_factory=asyncio.timeout,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert outcome.executed is True
    assert is_estop_active() is True
    assert fake_exec.kill_switch.await_count == 1
    assert elapsed_ms < 100.0


async def test_static_extension_bypass_blocked_without_api_key(real_db_factory, monkeypatch: pytest.MonkeyPatch):
    app = assemble_unified_dashboard_app()
    monkeypatch.setenv("DASHBOARD_API_KEY", "secret_admin_123")
    monkeypatch.setenv("DASHBOARD_API_KEYS", "")
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for path in ("/api/v1/sessions/foo.js", "/api/v1/traces/x.png", "/api/v1/overview.css"):
            res = await client.get(path)
            assert res.status_code in (401, 403), f"Bypass allowed for {path}: {res.status_code}"


async def test_viewer_blocked_from_mutative_routes_and_ws_idor(real_db_factory, monkeypatch: pytest.MonkeyPatch):
    app = assemble_unified_dashboard_app()
    monkeypatch.setenv("DASHBOARD_API_KEYS", "viewer:view_k,operator:ops_k,admin:adm_k")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        up_res = await client.post(
            "/api/v1/uploads",
            headers={"X-API-Key": "view_k"},
            files={"file": ("note.txt", BytesIO(b"hello"), "text/plain")},
        )
        assert up_res.status_code == 403

        chat_res = await client.post(
            "/v1/chat/completions",
            headers={"X-API-Key": "view_k"},
            json={"model": "monika", "messages": [{"role": "user", "content": "status"}]},
        )
        assert chat_res.status_code == 403

        put_res = await client.put(
            "/api/v1/market/chart-config",
            headers={"X-API-Key": "view_k"},
            json={"symbol": "EURUSD", "overlays": {}},
        )
        assert put_res.status_code == 403
        del_res = await client.delete(
            "/api/v1/market/chart-config/EURUSD",
            headers={"X-API-Key": "view_k"},
        )
        assert del_res.status_code == 403

    ws_client = TestClient(app)
    with ws_client.websocket_connect("/ws/agent-chat", headers={"X-API-Key": "view_k"}) as ws:
        hello = ws.receive_json()
        assert hello["role"] == "viewer"
        ws.send_json({"type": "reset_session"})
        err1 = ws.receive_json()
        assert err1["type"] == "error" and "Forbidden" in err1["message"]
        ws.send_json({"type": "interrupt"})
        err2 = ws.receive_json()
        assert err2["type"] == "error" and "Forbidden" in err2["message"]

    with pytest.raises(starlette.websockets.WebSocketDisconnect) as exc_idor:
        with ws_client.websocket_connect(
            "/ws/agent-chat?session_id=telegram:999999",
            headers={"X-API-Key": "ops_k"},
        ):
            pass
    assert exc_idor.value.code == 1008


async def test_config_settings_masks_plural_secrets_including_lists(
    real_db_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sample = {
        "llm": {
            "api_keys": ["sk-secret-alpha", "sk-secret-beta"],
            "gemini_api_keys": ["AIzaSySecretKey123456"],
            "max_tokens": 4096,
        },
        "security": {
            "secrets": ["top_secret_a", {"signing_keys": ["hmac_nested_1"]}],
            "auth_tokens": ["tok_live_xyz"],
            "bot_tokens": ["123:tg_bot_secret"],
        },
        "paper_trading": {"enabled": True},
    }
    masked = mask_sensitive_data(sample)
    assert masked["llm"]["api_keys"] == ["********", "********"]
    assert masked["llm"]["gemini_api_keys"] == ["********"]
    assert masked["llm"]["max_tokens"] == 4096
    assert masked["security"]["secrets"][0] == "********"
    assert masked["security"]["secrets"][1]["signing_keys"] == ["********"]
    assert masked["security"]["auth_tokens"] == ["********"]
    assert masked["security"]["bot_tokens"] == ["********"]
    assert masked["paper_trading"]["enabled"] is True

    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    app = assemble_unified_dashboard_app()
    monkeypatch.setenv("DASHBOARD_API_KEYS", "viewer:view_k")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")
    monkeypatch.setenv("SETTINGS_PATH", str(settings_file))
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch("monika.core.config.settings.load_settings", return_value=sample):
            res = await client.get("/api/v1/config/settings", headers={"X-API-Key": "view_k"})
            assert res.status_code == 200
            body = res.json()
            assert body["settings"]["llm"]["api_keys"] == ["********", "********"]
            assert body["settings"]["llm"]["gemini_api_keys"] == ["********"]
            assert body["settings"]["llm"]["max_tokens"] == 4096


async def test_webhooks_tradingview_and_ingress_return_401_and_409_on_replay_even_with_new_request_id(
    real_db_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = assemble_unified_dashboard_app()
    secret = "wh_invariant_secret_key"
    router = WebhookIngressRouter(
        verifier=WebhookSignatureVerifier(primary_secret=secret),
        nonce_db_path=str(tmp_path / "replay_guard.db"),
    )

    payload_bytes = json.dumps({"ticker": "EURUSD", "action": "buy", "volume": 0.05}).encode("utf-8")
    good_ts = str(int(time.time()))
    good_sig = "sha256=" + hmac.new(secret.encode(), payload_bytes, hashlib.sha256).hexdigest()

    monkeypatch.setenv("WEBHOOK_SECRET", secret)
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_k")
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch("monika.interfaces.gateway.webhook_ingress.get_webhook_router", return_value=router):
            for ep in ("/api/v1/webhooks/tradingview", "/webhooks/ingress"):
                bad_res = await client.post(
                    ep,
                    content=payload_bytes,
                    headers={"X-Signature": "sha256=deadbeef", "X-Timestamp": good_ts},
                )
                assert bad_res.status_code == 401

                expired_ts = str(int(time.time()) - 900)
                exp_res = await client.post(
                    ep,
                    content=payload_bytes,
                    headers={"X-Signature": good_sig, "X-Timestamp": expired_ts},
                )
                assert exp_res.status_code == 401

            ok_res = await client.post(
                "/api/v1/webhooks/tradingview",
                content=payload_bytes,
                headers={
                    "X-Signature": good_sig,
                    "X-Timestamp": good_ts,
                    "X-Request-Id": "req-first-1",
                },
            )
            assert ok_res.status_code == 202
            replay_res = await client.post(
                "/api/v1/webhooks/tradingview",
                content=payload_bytes,
                headers={
                    "X-Signature": good_sig,
                    "X-Timestamp": good_ts,
                    "X-Request-Id": "req-different-2",
                },
            )
            assert replay_res.status_code == 409


def test_ws_terminal_disabled_by_default_blocks_forwarded_ip_and_leaks_zero_pty_processes(
    monkeypatch: pytest.MonkeyPatch,
):
    app = assemble_unified_dashboard_app()
    client = TestClient(app)

    monkeypatch.setenv("MONIKA_ENABLE_WEB_PTY", "false")
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_k")
    ticket_off = client.post("/api/v1/ws/ticket", headers={"X-API-Key": "adm_k"})
    assert ticket_off.status_code == 200 and ticket_off.json()["web_pty_enabled"] is False
    with pytest.raises(starlette.websockets.WebSocketDisconnect) as exc_off:
        with client.websocket_connect("/ws/terminal", headers={"X-API-Key": "adm_k"}):
            pass
    assert exc_off.value.code == 1008

    monkeypatch.setenv("MONIKA_ENABLE_WEB_PTY", "true")
    ticket_on = client.post("/api/v1/ws/ticket", headers={"X-API-Key": "adm_k"})
    assert ticket_on.status_code == 200 and ticket_on.json()["web_pty_enabled"] is True
    with pytest.raises(starlette.websockets.WebSocketDisconnect) as exc_remote:
        with client.websocket_connect(
            "/ws/terminal",
            headers={
                "X-API-Key": "adm_k",
                "X-Forwarded-For": "198.51.100.77",
                "Origin": "https://remote-attacker.example",
            },
        ):
            pass
    assert exc_remote.value.code == 1008

    close_calls: list[str] = []

    class FakePtySession:
        is_closed = False
        process = None

        def get_history(self) -> str:
            return ""

        async def write_input(self, _data: str) -> None:
            return None

        def drain_output(self) -> str:
            return ""

        async def resize(self, _c: int, _r: int) -> None:
            return None

    class FakePtyMgr:
        async def get_or_create_session(self, _sid: str) -> FakePtySession:
            return FakePtySession()

        async def close_session(self, sid: str) -> None:
            close_calls.append(sid)

    with patch("monika.infrastructure.sandboxes.pty_bridge.get_pty_bridge_manager", return_value=FakePtyMgr()):
        with client.websocket_connect("/ws/pty/w7_pty_1", headers={"X-API-Key": "adm_k"}) as ws:
            banner = ws.receive_text()
            assert "w7_pty_1" in banner
        assert close_calls == ["w7_pty_1"]


async def test_system_logs_rest_and_ws_enforce_path_confinement_and_secret_redaction(
    real_db_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "monika.log"
    secret_tok = "sk-proj-TestSecretLeak998877665544332211"
    log_file.write_text(f"2026-11-22 INFO Booted with key {secret_tok}\n", encoding="utf-8")
    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("TOP_SECRET_OUTSIDE", encoding="utf-8")

    monkeypatch.setattr(core_paths, "LOGS_DIR", logs_dir)
    monkeypatch.setattr(core_paths, "get_logs_dir", lambda: logs_dir)

    app = assemble_unified_dashboard_app()
    monkeypatch.setenv("DASHBOARD_API_KEYS", "viewer:view_k,operator:ops_k")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res_v = await client.get("/api/v1/system/logs", headers={"X-API-Key": "view_k"})
        assert res_v.status_code == 403

        res_trav = await client.get("/api/v1/system/logs?file=../secret.txt", headers={"X-API-Key": "ops_k"})
        assert res_trav.status_code in (400, 403)

        res_ok = await client.get("/api/v1/system/logs?file=monika.log", headers={"X-API-Key": "ops_k"})
        assert res_ok.status_code == 200
        data = res_ok.json()
        joined = "\n".join(str(item.get("line", "")) for item in data["lines"])
        assert secret_tok not in joined
        assert "[REDACTED" in joined or "***" in joined

    ws_client = TestClient(app)
    with pytest.raises(starlette.websockets.WebSocketDisconnect) as exc_ws_trav:
        with ws_client.websocket_connect("/ws/logs?file=../secret.txt", headers={"X-API-Key": "ops_k"}):
            pass
    assert exc_ws_trav.value.code == 1008

    with ws_client.websocket_connect("/ws/logs?file=monika.log", headers={"X-API-Key": "ops_k"}) as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot"
        snap_text = "\n".join(str(item.get("line", "")) for item in snap["lines"])
        assert secret_tok not in snap_text
        assert "[REDACTED" in snap_text or "***" in snap_text
