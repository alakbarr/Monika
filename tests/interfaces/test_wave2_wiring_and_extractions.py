# ==============================================================================
# File: tests/interfaces/test_wave2_wiring_and_extractions.py
# Description: Comprehensive verification for Wave 2 (5 WIRE, 8 EXTRACT, 24 DELETE)
# ==============================================================================

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from monika.application.services.log_stream_service import (
    MAX_LOG_LINE_BYTES,
    LogStreamer,
    LogStreamService,
    resolve_safe_log_path,
)
from monika.application.services.webhook_signal_service import WebhookSignalService
from monika.core.streaming.bot_loop_guard import BotLoopGuard
from monika.core.streaming.message_debouncer import MessageDebouncer
from monika.core.streaming.session_keys import (
    SessionSource,
    assert_session_owner,
    build_session_key,
    parse_session_key,
)
from monika.domain.ports.delivery_ledger_port import DeliveryStatus
from monika.infrastructure.database.models import Base
from monika.infrastructure.database.repositories.delivery_ledger_repo import (
    SqlAlchemyDeliveryLedgerRepository,
)
from monika.infrastructure.notifications.telegram_notifier import (
    _DISCORD_ALLOWED_HOSTS,
    _SLACK_ALLOWED_HOSTS,
    AgentNotifier,
    validate_notifier_webhook_url,
)
from monika.interfaces.cli.commands.parser import parse_args
from monika.interfaces.cli.width_budget import ColumnSpec, build_responsive_table
from monika.interfaces.dashboard.api import app as dashboard_app
from monika.interfaces.dashboard.ws_ticket import get_ws_ticket_manager
from monika.interfaces.gateway.acp_server import AcpServer
from monika.interfaces.gateway.webhook_ingress import (
    WebhookIngressRouter,
    normalize_tradingview_payload,
)
from monika.interfaces.telegram.command_router import COMMAND_REGISTRY


# ------------------------------------------------------------------------------
# 1. session_keys (sanitization, parsing, anti-IDOR ownership)
# ------------------------------------------------------------------------------


def test_session_keys_sanitization_and_idor():
    src = SessionSource(
        platform="telegram:evil",
        chat_id="chat:99",
        chat_type="group",
        user_id="user:1",
        thread_id="t:4",
    )
    key = build_session_key(src, thread_sessions_per_user=True)
    assert key.count(":") == 5
    parsed = parse_session_key(key)
    assert parsed is not None
    assert parsed["platform"] == "telegram_evil"
    assert parsed["chat_id"] == "chat_99"
    assert parsed["user_id"] == "user_1"
    assert parsed["thread_id"] == "t_4"

    # Owner passes, cross-user IDOR raises PermissionError
    assert_session_owner(key, caller_user_id="user:1")
    with pytest.raises(PermissionError):
        assert_session_owner(key, caller_user_id="attacker")
    # Admin overrides safely
    assert_session_owner(key, caller_user_id="attacker", is_admin=True)


# ------------------------------------------------------------------------------
# 2. BotLoopGuard (LRU cap, blake2b, emergency bypass)
# ------------------------------------------------------------------------------


def test_bot_loop_guard_lru_and_emergency_bypass():
    guard = BotLoopGuard(window_seconds=5.0, max_messages=3, max_conversations=2)
    guard.check_and_record("telegram", "c1", "u1", "msg a")
    guard.check_and_record("telegram", "c2", "u1", "msg b")
    guard.check_and_record("telegram", "c3", "u1", "msg c")
    # c1 should be evicted when max_conversations=2
    assert len(guard._history) == 2

    # Repeat normal text triggers loop block on 3rd duplicate
    assert guard.check_and_record("telegram", "c4", "u1", "ping loop")[0] is True
    assert guard.check_and_record("telegram", "c4", "u1", "ping loop")[0] is True
    ok, reason = guard.check_and_record("telegram", "c4", "u1", "ping loop")
    assert ok is False
    assert reason is not None and "Bot loop" in reason

    # Emergency commands MUST NEVER be blocked even after repeated sends
    for _ in range(6):
        em_ok, em_reason = guard.check_and_record("telegram", "c4", "u1", "/kill")
        assert em_ok is True
        assert em_reason is None


# ------------------------------------------------------------------------------
# 3. MessageDebouncer (slash 0ms bypass & burst coalescing)
# ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_message_debouncer_slash_bypass_and_coalesce():
    debouncer = MessageDebouncer[str](window_s=0.05, max_batch_chars=256)
    calls: list[str] = []

    async def handler(text: str) -> str:
        calls.append(text)
        return f"OUT:{text}"

    # Slash command bypasses immediately without waiting window_s
    t0 = time.monotonic()
    res_cmd = await debouncer.submit("k1", "/kill", handler)
    elapsed = time.monotonic() - t0
    assert res_cmd == "OUT:/kill"
    assert elapsed < 0.04

    # Burst coalescing combines into single turn
    r1, r2 = await asyncio.gather(
        debouncer.submit("k2", "hello", handler),
        debouncer.submit("k2", "world", handler),
    )
    assert r1 == "OUT:hello\nworld"
    assert r2 == "OUT:hello\nworld"

    await debouncer.shutdown()


# ------------------------------------------------------------------------------
# 4. DeliveryLedgerRepository (canonical delivery_records + flood + dead-letter)
# ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delivery_ledger_repo_dead_letter_and_flood():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        repo = SqlAlchemyDeliveryLedgerRepository(session_factory=maker)
        key = repo.generate_idempotency_key("telegram", "999", "Risk Alert")
        is_new, entry = await repo.register_intent(key, "telegram", "999", {"text": "Risk Alert"}, max_attempts=2)
        assert is_new is True
        assert entry.status == DeliveryStatus.PENDING

        await repo.mark_flood_delayed(key, wait_seconds=12.0)
        assert (await repo.get_pending_deliveries()) == []

        await repo.mark_failed(key, "network err 1")
        rec1 = await repo.get_record(key)
        assert rec1 is not None and rec1.status == DeliveryStatus.FAILED

        await repo.mark_failed(key, "network err 2")
        rec2 = await repo.get_record(key)
        assert rec2 is not None and rec2.status == DeliveryStatus.DEAD_LETTER
        assert await repo.count_dead_letters() == 1
    finally:
        await engine.dispose()


# ------------------------------------------------------------------------------
# 5. Notifier SSRF allowlist & _forward_slack
# ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_notifier_ssrf_allowlist_and_slack_forward(monkeypatch: pytest.MonkeyPatch):
    assert validate_notifier_webhook_url("http://hooks.slack.com/services/a/b", _SLACK_ALLOWED_HOSTS) is None
    assert validate_notifier_webhook_url("https://169.254.169.254/latest", _SLACK_ALLOWED_HOSTS) is None
    assert validate_notifier_webhook_url("https://evil.com/webhook", _DISCORD_ALLOWED_HOSTS) is None
    assert (
        validate_notifier_webhook_url("https://hooks.slack.com/services/T/B/X", _SLACK_ALLOWED_HOSTS)
        == "https://hooks.slack.com/services/T/B/X"
    )
    assert (
        validate_notifier_webhook_url("https://discord.com/api/webhooks/1/2", _DISCORD_ALLOWED_HOSTS)
        == "https://discord.com/api/webhooks/1/2"
    )

    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T1/B1/SECRET")
    notifier = AgentNotifier()
    notifier.token = ""
    notifier.admin_id = ""

    mock_resp = MagicMock(status=200)
    mock_post_cm = MagicMock()
    mock_post_cm.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_post_cm.__aexit__ = AsyncMock(return_value=False)
    mock_session = MagicMock()
    mock_session.post = MagicMock(return_value=mock_post_cm)
    mock_factory = MagicMock()
    mock_factory.get_session = AsyncMock(return_value=mock_session)

    with patch(
        "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
        return_value=mock_factory,
    ):
        await notifier._forward_slack("API_KEY=sk-1234567890abcdef alert")
    mock_session.post.assert_called_once()
    sent_json = mock_session.post.call_args.kwargs["json"]
    assert "sk-1234567890abcdef" not in sent_json["text"]


# ------------------------------------------------------------------------------
# 6. LogStreamService (path confinement, redaction, line cap, CancelledError)
# ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_log_stream_service_security_and_cancellation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("monika.application.services.log_stream_service.get_logs_dir", lambda: tmp_path)
    secret_tok = "sk-secretkey9999999999abcdef12"
    (tmp_path / "monika.log").write_text(f"2026-11-22 [INFO] {secret_tok}\n", encoding="utf-8")

    # Traversal & disallowed extension must fail closed
    with pytest.raises((PermissionError, ValueError)):
        resolve_safe_log_path("../../etc/passwd")
    with pytest.raises((PermissionError, ValueError)):
        resolve_safe_log_path("secret.db")

    snapshot = await LogStreamService.read_recent_lines(filename="monika.log", min_level="INFO", limit=10)
    assert snapshot["file"] == "monika.log"
    raw_entries = snapshot["lines"]
    assert isinstance(raw_entries, list)
    lines_joined = "\n".join(str(entry["line"]) for entry in raw_entries if isinstance(entry, dict))
    assert secret_tok not in lines_joined

    # Rotation/truncation & 4KB line cap + CancelledError re-raise
    long_log = tmp_path / "rotate.log"
    long_log.write_text("2026-11-22 [ERROR] " + ("X" * (MAX_LOG_LINE_BYTES + 200)) + "\n", encoding="utf-8")
    streamer = LogStreamer(long_log, min_level="INFO")
    gen = streamer.tail(poll_interval_seconds=0.02)
    task = asyncio.create_task(gen.__anext__())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    streamer.stop()
    await gen.aclose()


# ------------------------------------------------------------------------------
# 7. WebhookSignalService (proposal-first, no RiskGate bypass, fail-closed volume)
# ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_webhook_signal_service_proposal_first_and_fail_closed():
    norm_no_vol = normalize_tradingview_payload({"ticker": "EURUSD", "action": "buy"})
    assert norm_no_vol["volume"] is None

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        ingress = WebhookIngressRouter(enforce_signature=False, enforce_timestamp=False)
        svc = WebhookSignalService(session_factory=maker)
        svc.register_with_router(ingress)

        body = json.dumps(
            {
                "event_type": "trade_signal",
                "symbol": "XAUUSD",
                "direction": "BUY",
                "price": 2700.0,
                "sl": 2685.0,
                "tp": 2730.0,
            }
        ).encode()
        res = await ingress.process_event(raw_body=body, headers={"x-event-id": "ev_tv_1"})
        assert res.is_success is True
        assert res.data is not None
        handler_res = res.data["handler_results"][0]
        assert handler_res["status"] == "pending_approval"
        assert handler_res["trigger_id"] is not None

        # Close signal is advisory-only by default (fail-closed)
        close_body = json.dumps({"event_type": "close_signal", "symbol": "XAUUSD"}).encode()
        res_close = await ingress.process_event(raw_body=close_body, headers={"x-event-id": "ev_tv_2"})
        assert res_close.is_success is True
        assert res_close.data["handler_results"][0]["status"] == "advisory"
    finally:
        await engine.dispose()


# ------------------------------------------------------------------------------
# 8. AcpServer hardening & CLI/Dashboard log endpoints
# ------------------------------------------------------------------------------


def test_acp_server_hardening_and_lockout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ACP_AUTH_TOKEN", "acp-secret-xyz")
    srv = AcpServer(workspace_root=tmp_path)
    responses: list[tuple] = []
    srv.send_response = lambda req_id, result=None, error=None: responses.append((req_id, result, error))
    assert srv.enable_permission_prompts is True

    # cwd escape outside workspace_root returns None -> fails closed
    assert srv._resolve_safe_cwd("../outside") is None

    # Auth failure lockout after 5 bad attempts
    for i in range(5):
        srv._handle_authenticate(i, {"token": "wrong"})
    srv._handle_authenticate(99, {"token": "acp-secret-xyz"})
    req_id, res, err = responses[-1]
    assert req_id == 99
    assert res["authenticated"] is False
    assert err is not None and err["code"] == -32002

    # Permission response wakes pending waiter
    ev = threading.Event()
    srv._pending_client_requests["req_1"] = {"event": ev, "result": None, "error": None}
    srv._handle_permission_response("p1", {"permission_id": "req_1", "decision": "allow_once"})
    assert ev.is_set() is True
    assert srv._pending_client_requests["req_1"]["result"]["granted"] is True


def test_cli_registration_and_width_budget():
    ns_audit = parse_args(["harness-audit", "--strict", "--json"])
    assert ns_audit.command == "harness-audit"
    assert ns_audit.strict is True
    assert ns_audit.json is True

    ns_acp = parse_args(["acp"])
    assert ns_acp.command == "acp"

    table = build_responsive_table(
        "Test",
        [
            ColumnSpec("sym", "Symbol", min_width=8, max_width=14, priority=1, flex=1),
            ColumnSpec("px", "Price", min_width=10, max_width=16, priority=1, flex=1),
            ColumnSpec("det", "Details", min_width=12, max_width=40, priority=3, flex=2),
        ],
        [{"sym": "XAUUSD", "px": "2700.00", "det": "note"}],
        console_width=70,
    )
    assert len(table.columns) == 2  # priority 3 dropped when width < 85


@pytest.mark.asyncio
async def test_dashboard_logs_http_and_ws_rbac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:admin-test-key,operator:op-test-key,viewer:view-test-key")
    monkeypatch.setattr("monika.application.services.log_stream_service.get_logs_dir", lambda: tmp_path)
    (tmp_path / "monika.log").write_text("2026-11-22 [INFO] line ok\n", encoding="utf-8")

    transport = ASGITransport(app=dashboard_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res_viewer = await client.get("/api/v1/system/logs", headers={"X-API-Key": "view-test-key"})
        assert res_viewer.status_code == 403

        res_op = await client.get("/api/v1/system/logs", headers={"X-API-Key": "op-test-key"})
        assert res_op.status_code == 200
        assert res_op.json()["file"] == "monika.log"

    client_ws = TestClient(dashboard_app)
    viewer_ticket = get_ws_ticket_manager().create_ticket(user_id="v1", role="viewer")
    with pytest.raises(WebSocketDisconnect) as exc_ws:
        with client_ws.websocket_connect("/ws/logs", headers={"X-WS-Ticket": viewer_ticket}):
            pass
    assert exc_ws.value.code == 1008


def test_command_registry_ssot_completeness():
    for cmd in ("kill", "emergency", "pause", "trailing", "override", "pair"):
        assert COMMAND_REGISTRY.get(cmd) is not None
    assert COMMAND_REGISTRY.get("trailing").admin_only is True
    assert COMMAND_REGISTRY.get("kill").bypass_guards is True
    assert COMMAND_REGISTRY.get("pair").allow_unauthorized is True
