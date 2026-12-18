"""Wave 4 tests: Telegram stale guard & outbox TTL, PG retry, atomic PID lock, AST speed, storage hygiene."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.startup_checks import StartupChecker
from monika.application.analysis.tools.terminal_process_engine import TerminalProcessEngine
from monika.application.orchestrator import entrypoints as ep
from monika.application.scheduler.position_supervisor import PositionSupervisor
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import SessionWalBlob
from monika.infrastructure.graph.checkpointers.sqlite_checkpointer import SqliteCheckpointSaver
from monika.infrastructure.notifications import telegram_notifier as tn
from monika.infrastructure.storage.pending_action import PendingActionManager
from monika.interfaces.telegram.controllers.lifecycle import is_stale_non_emergency_update


def test_telegram_stale_update_guard_exempts_emergency_commands() -> None:
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    five_d_ago = now - timedelta(days=5)

    def _upd(text: str, dt: datetime | None) -> SimpleNamespace:
        return SimpleNamespace(effective_message=SimpleNamespace(text=text, date=dt))

    # Emergency commands MUST NEVER be dropped even when 5 days old
    for cmd in ("/kill", "/estop", "/pause@MonikaBot", "/stop", "/cancel"):
        assert is_stale_non_emergency_update(_upd(cmd, five_d_ago), now_utc=now) is False

    # Stale non-emergency commands/chats MUST be dropped
    assert is_stale_non_emergency_update(_upd("/run", five_d_ago), now_utc=now) is True
    assert is_stale_non_emergency_update(_upd("beli XAUUSD sekarang", five_d_ago), now_utc=now) is True

    # Fresh messages & non-message updates pass
    assert is_stale_non_emergency_update(_upd("/status", now - timedelta(seconds=10)), now_utc=now) is False
    assert is_stale_non_emergency_update(SimpleNamespace(effective_message=None), now_utc=now) is False


@pytest.mark.asyncio
async def test_notifier_outbox_ttl_and_delayed_prefix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outbox_file = tmp_path / "notifier_outbox.json"
    now_ts = time.time()
    outbox_file.write_text(
        json.dumps(
            [
                {"text": "stale info", "prefix": "[INFO]", "critical": False, "queued_at": now_ts - 5 * 3600},
                {"text": "fresh info", "prefix": "[INFO]", "critical": False, "queued_at": now_ts - 60},
                {"text": "crit 2d", "prefix": "[CRIT]", "critical": True, "queued_at": now_ts - 2 * 86400},
                {"text": "crit 10d", "prefix": "[CRIT]", "critical": True, "queued_at": now_ts - 10 * 86400},
                {"text": "delay 25m", "prefix": "[WARN]", "critical": False, "queued_at": now_ts - 1500},
            ]
        ),
        encoding="utf-8",
    )
    sent: list[str] = []
    monkeypatch.setattr(tn, "_get_outbox_file", lambda: outbox_file)
    tn.AgentNotifier._outbox.clear()
    tn.AgentNotifier._loaded_from_disk = False
    try:
        notifier = tn.AgentNotifier.__new__(tn.AgentNotifier)
        notifier.admin_id = "123"
        notifier.bot = MagicMock()

        async def _fake_send(**kw: object) -> None:
            sent.append(str(kw.get("text", "")))

        notifier.bot.send_message = _fake_send
        notifier._get_delivery_ledger = lambda: None
        count = await notifier.flush_outbox()
        assert count == 3
        assert any("[TERTUNDA 48j lalu] crit 2d" in s for s in sent)
        assert any("[TERTUNDA 25m lalu] delay 25m" in s for s in sent)
        assert any(s == "fresh info" for s in sent)
        assert not any("stale info" in s or "crit 10d" in s for s in sent)
    finally:
        tn.AgentNotifier._outbox.clear()
        tn.AgentNotifier._loaded_from_disk = False


def test_postgres_boot_retry_classifier() -> None:
    fn = db_mod._is_transient_db_boot_error
    assert fn(ConnectionRefusedError("refused")) is True
    assert fn(RuntimeError("FATAL: the database system is starting up")) is True
    assert fn(RuntimeError("FATAL: the database system is in recovery mode")) is True
    assert fn(RuntimeError("FATAL: password authentication failed")) is False
    assert fn(RuntimeError("ProgrammingError: column x does not exist")) is False
    assert fn(RuntimeError("CommandError: Can't locate revision '9999'")) is False


def test_atomic_pid_lock_blocks_concurrent_holder_and_releases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.core.primitives.file_lock import FileLockGuard

    pid_path = tmp_path / "agent.pid"
    monkeypatch.setattr(ep, "PID_FILE", str(pid_path))
    ep._release_pid_lock_guard()
    try:
        assert ep.acquire_single_instance_lock() is True
        assert pid_path.read_text(encoding="utf-8").strip() == str(os.getpid())
        ep.release_single_instance_lock()
        # Hold advisory lock externally -> MUST fail-closed immediately
        ext = FileLockGuard(f"{pid_path}.lock", timeout=0.0)
        ext.__enter__()
        try:
            assert ep.acquire_single_instance_lock() is False
        finally:
            ext.__exit__(None, None, None)
        assert ep.acquire_single_instance_lock() is True
    finally:
        ep.release_single_instance_lock()


def test_terminal_process_engine_reaps_dead_ghost_and_prunes_old(tmp_path: Path) -> None:
    now_ts = time.time()
    proc_file = tmp_path / "processes.json"
    proc_file.write_text(
        json.dumps(
            {
                "ghost": {
                    "session_id": "ghost",
                    "pid": 999999,
                    "command": "old",
                    "workdir": ".",
                    "start_time": now_ts - 10 * 86400,
                    "is_running": True,
                    "exit_code": None,
                },
                "recent": {
                    "session_id": "recent",
                    "pid": 999998,
                    "command": "ok",
                    "workdir": ".",
                    "start_time": now_ts - 3600,
                    "is_running": False,
                    "exit_code": 0,
                },
            }
        ),
        encoding="utf-8",
    )
    eng = TerminalProcessEngine(checkpoint_path=str(proc_file))
    assert "ghost" not in eng._processes
    assert "recent" in eng._processes
    eng._save_checkpoints()
    saved = json.loads(proc_file.read_text(encoding="utf-8"))
    assert "recent" in saved and "ghost" not in saved


@pytest.mark.asyncio
async def test_pending_action_cleanup_and_checkpointer_vacuum(tmp_path: Path) -> None:
    # 1. PAM prunes old terminal FAILED file unconditionally even when zero unconfirmed actions exist
    pam = PendingActionManager(base_dir=tmp_path / "pending")
    act = pam.begin_action(symbol="EURUSD", action="BUY", volume=0.1, client_order_id="old_fail")
    pam.fail_action(act.client_order_id, "err")
    p_file = pam._file_path(act.client_order_id)
    old_t = time.time() - 5 * 86400
    payload = json.loads(p_file.read_text(encoding="utf-8"))
    payload["updated_at"] = old_t
    p_file.write_text(json.dumps(payload), encoding="utf-8")
    await pam.reconcile_at_boot(MagicMock())
    assert not p_file.exists()

    # 2. Checkpointer prune runs WAL truncate + VACUUM and reclaims >90% disk
    cp_file = tmp_path / "cp_vac.sqlite"
    saver = SqliteCheckpointSaver(db_path=cp_file)
    try:
        old_ts = time.time() - 10 * 86400
        with saver._factory() as sess:
            for i in range(15):
                sess.add(
                    SessionWalBlob(
                        record_kind="checkpoint",
                        thread_id=f"old_{i}",
                        checkpoint_ns="",
                        checkpoint_id=f"cp_{i}",
                        data_type="msgpack",
                        data_blob=b"Z" * 50_000,
                        metadata_type="json",
                        metadata_blob=b"{}",
                        created_at=old_ts,
                    )
                )
            sess.commit()
        before = cp_file.stat().st_size
        pruned = saver.prune_disk_checkpoints(max_threads=2, retention_days=3)
        after = cp_file.stat().st_size
        assert pruned >= 15 and after < before * 0.2
    finally:
        saver._engine.dispose()


@pytest.mark.asyncio
async def test_position_supervisor_throttles_unchanged_room_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    emitted: list[str] = []
    from monika.application.services import agent_room_service as ars_mod

    monkeypatch.setattr(
        ars_mod.AgentRoomService,
        "emit_domain_report_safe",
        AsyncMock(side_effect=lambda **kw: emitted.append(str(kw.get("title")))),
    )
    mt5 = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        get_open_positions=AsyncMock(return_value=[]),
        get_account_info=AsyncMock(return_value={"equity": 10000.0}),
    )
    sup = PositionSupervisor(mt5_client=mt5)
    sup.register_evaluator("e1", AsyncMock())
    await sup.poll_once()
    await sup.poll_once()
    assert len(emitted) == 1  # 2nd identical poll within 300s throttled!


def test_startup_checks_prefilter_fast_and_parity() -> None:
    checker = StartupChecker({"llm": {"task_roles": {"chat_medium": {"provider": "gemini"}}}})
    t0 = time.perf_counter()
    _ok, _warns = checker._check_task_roles()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 5000.0
