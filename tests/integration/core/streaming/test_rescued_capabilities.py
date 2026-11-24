# ==============================================================================
# File: tests/interfaces/test_rescued_capabilities.py
# Description: Wave 7 Tests for Rescued Capabilities (harness-audit, ACP, DeliveryLedger,
#              MessageDebouncer, BotLoopGuard, SessionKeys, TurnLease, width_budget, Notifier SSRF)
# ==============================================================================

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.application.services.acp_service import AcpServer
from monika.core.streaming.bot_loop_guard import BotLoopGuard
from monika.core.streaming.message_debouncer import MessageDebouncer
from monika.core.streaming.session_keys import (
    SessionSource,
    assert_session_owner,
    build_session_key,
    parse_session_key,
)
from monika.core.streaming.streaming_lease import StreamWriterLeaseCoordinator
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
from monika.interfaces.cli.harness_audit import main as harness_audit_main
from monika.interfaces.cli.width_budget import ColumnSpec, build_responsive_table


def test_harness_audit_cli_subcommand_and_module_compat(tmp_path: Path):
    args = parse_args(["harness-audit", "--strict", "--json", "--output", str(tmp_path / "audit.json")])
    assert args.command == "harness-audit"
    assert args.strict is True
    assert args.json is True

    out_file = Path("data") / "test_harness_audit_out.json"
    try:
        rc = harness_audit_main(["--json", "--output", str(out_file)])
        assert rc == 0
        payload = json.loads(out_file.read_text(encoding="utf-8"))
        checks = payload["checks"]
        assert len(checks) >= 1
        assert all(c["passed"] for c in checks)
    finally:
        if out_file.exists():
            out_file.unlink()

    clean_env = os.environ.copy()
    clean_env.pop("COVERAGE_PROCESS_START", None)
    clean_env.pop("COVERAGE_FILE", None)
    proc = subprocess.run(
        [sys.executable, "-m", "monika.interfaces.cli.harness_audit", "--strict"],
        capture_output=True,
        text=True,
        timeout=30,
        env=clean_env,
    )
    assert proc.returncode == 0
    assert "Harness audit" in proc.stdout


def test_harness_audit_cli_main_entrypoint():
    proc_cli = subprocess.run(
        [sys.executable, "-m", "monika.interfaces.cli.main", "harness-audit", "--strict"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_cli.returncode == 0
    assert "Harness audit" in proc_cli.stdout


def test_acp_server_hardened_security_concurrency_and_lockout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ACP_AUTH_TOKEN", "acp_strong_token_xyz")
    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    server = AcpServer(workspace_root=ws_root)
    assert server.enable_permission_prompts is True
    assert hasattr(server, "_stdout_lock")

    captured: list[dict[str, object]] = []

    def _capture(request_id: object, result: object = None, error: object = None) -> None:
        captured.append({"id": request_id, "result": result, "error": error})

    server.send_response = _capture

    for i in range(6):
        server.handle_message(json.dumps({"id": f"bad_{i}", "method": "authenticate", "params": {"token": "wrong"}}))
    assert server.is_authenticated is False
    assert server._auth_locked_until > 0
    assert captured[-1]["error"] is not None

    server._auth_locked_until = 0.0
    server._auth_failures = 0
    server.handle_message(
        json.dumps({"id": "ok_1", "method": "authenticate", "params": {"token": "acp_strong_token_xyz"}})
    )
    assert server.is_authenticated is True

    assert server._resolve_safe_cwd(str(outside_dir)) is None
    assert server._resolve_safe_cwd(str(ws_root)) == ws_root.resolve()

    server.handle_message(json.dumps({"id": "ns_bad", "method": "new_session", "params": {"cwd": str(outside_dir)}}))
    assert captured[-1]["error"] is not None
    assert captured[-1]["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_delivery_ledger_repository_idempotency_429_deferral_and_dead_letter(tmp_path: Path):
    db_path = tmp_path / "ledger.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    repo = SqlAlchemyDeliveryLedgerRepository(session_factory=session_factory)
    idem_key = repo.generate_idempotency_key("telegram", "12345", "Order executed XAUUSD")
    assert len(idem_key) == 64

    try:
        should_send, entry = await repo.register_intent(
            idempotency_key=idem_key,
            platform="telegram",
            recipient_id="12345",
            payload={"text": "Order executed XAUUSD"},
            max_attempts=2,
        )
        assert should_send is True
        assert entry is not None

        # 429 flood retry deferral does NOT increment attempts toward DEAD_LETTER
        await repo.mark_failed(idem_key, "429 Too Many Requests: Retry after 15")
        rec = await repo.get_record(idem_key)
        assert rec is not None
        assert rec.attempts == 0
        assert rec.flood_not_before is not None
        assert rec.flood_not_before > 0
        assert rec.status == DeliveryStatus.PENDING

        # Two non-flood failures reach DEAD_LETTER
        st1 = await repo.mark_failed(idem_key, "Network timeout")
        assert st1 == DeliveryStatus.FAILED
        st2 = await repo.mark_failed(idem_key, "Bad gateway")
        assert st2 == DeliveryStatus.DEAD_LETTER

        # Delivered key blocks duplicates
        idem_key2 = repo.generate_idempotency_key("telegram", "12345", "Unique fill #2")
        ok_first, _ = await repo.register_intent(idem_key2, "telegram", "12345", "Unique fill #2")
        assert ok_first is True
        await repo.mark_delivered(idem_key2)
        ok_dup, dup_entry = await repo.register_intent(idem_key2, "telegram", "12345", "Unique fill #2")
        assert ok_dup is False
        assert dup_entry is not None
        assert dup_entry.status == DeliveryStatus.DELIVERED
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_message_debouncer_loop_guard_session_keys_turn_lease_width_budget_and_ssrf():
    # 1. MessageDebouncer: batch merge + 0ms slash bypass
    debouncer = MessageDebouncer(window_s=0.15)
    calls: list[str] = []

    async def _handler(text: str) -> str:
        calls.append(text)
        return f"handled:{text}"

    slash_res = await debouncer.submit("tg:1", "/kill", _handler)
    assert slash_res == "handled:/kill"
    assert calls == ["/kill"]

    t1 = asyncio.create_task(debouncer.submit("tg:2", "part1", _handler))
    t2 = asyncio.create_task(debouncer.submit("tg:2", "part2", _handler))
    r1, r2 = await asyncio.gather(t1, t2)
    assert r1 == "handled:part1\npart2"
    assert r2 == "handled:part1\npart2"
    await debouncer.shutdown()

    # 2. BotLoopGuard: monotonic bounded LRU + kill-switch bypass
    guard = BotLoopGuard(max_conversations=5, max_messages=2)
    assert guard.check_and_record("tg", "s1", "u1", "repeat me")[0] is True
    assert guard.check_and_record("tg", "s1", "u1", "repeat me")[0] is True
    blocked, reason = guard.check_and_record("tg", "s1", "u1", "repeat me")
    assert blocked is False
    assert reason
    for _ in range(5):
        ok_kill, _ = guard.check_and_record("tg", "s1", "u1", "/kill")
        assert ok_kill is True

    # 3. SessionKeys isolation
    s_tg = build_session_key(SessionSource(platform="telegram", chat_id="100", chat_type="dm", user_id="100"))
    s_dash = build_session_key(SessionSource(platform="dashboard", chat_id="adm", chat_type="dm", user_id="adm"))
    assert parse_session_key(s_tg)["platform"] == "telegram"
    assert_session_owner(s_dash, caller_user_id="adm")
    with pytest.raises(PermissionError):
        assert_session_owner(s_tg, caller_user_id="adm")
    assert_session_owner(s_tg, caller_user_id="adm", is_admin=True)

    # 4. StreamWriterLeaseCoordinator turn serialization
    coord = StreamWriterLeaseCoordinator(default_duration_sec=5.0)
    order: list[str] = []

    async def _writer(name: str) -> None:
        async with coord.acquire_lease("surface:1", owner=name, timeout_sec=2.0):
            order.append(f"{name}:start")
            await asyncio.sleep(0.02)
            order.append(f"{name}:end")

    await asyncio.gather(_writer("w1"), _writer("w2"))
    assert order in (["w1:start", "w1:end", "w2:start", "w2:end"], ["w2:start", "w2:end", "w1:start", "w1:end"])

    # 5. width_budget CLI/TUI responsive table drops lower-priority columns on narrow width
    specs = [
        ColumnSpec("sym", "Symbol", min_width=6, max_width=10, priority=1),
        ColumnSpec("note", "Details", min_width=10, max_width=40, priority=3),
    ]
    tbl_narrow = build_responsive_table("Test", specs, [{"sym": "XAUUSD", "note": "long text"}], console_width=24)
    assert len(tbl_narrow.columns) == 1
    assert tbl_narrow.columns[0].header == "Symbol"

    # 6. AgentNotifier Slack/Discord SSRF allowlist
    assert validate_notifier_webhook_url("https://hooks.slack.com/services/T/B/X", _SLACK_ALLOWED_HOSTS) is not None
    assert validate_notifier_webhook_url("https://discord.com/api/webhooks/1/tok", _DISCORD_ALLOWED_HOSTS) is not None
    assert validate_notifier_webhook_url("http://169.254.169.254/latest/meta-data", _SLACK_ALLOWED_HOSTS) is None
    assert validate_notifier_webhook_url("https://evil.example.com/hook", _DISCORD_ALLOWED_HOSTS) is None

    notifier = AgentNotifier()
    with patch.dict(
        "os.environ",
        {"SLACK_WEBHOOK_URL": "http://127.0.0.1:9999/ssrf", "DISCORD_WEBHOOK_URL": "https://evil.example/a"},
    ):
        await notifier._forward_slack("test")
        await notifier._forward_discord("test")
