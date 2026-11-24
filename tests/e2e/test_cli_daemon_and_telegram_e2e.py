"""Phase 6B: Omnichannel Supervision & Daemon Lifecycle E2E Tests.

Verifies real ProcessGuardian HTTP/heartbeat/kill-flag handling, TaskRegistry
orchestration & graceful shutdown, single-instance PID lock enforcement,
CLI `monika doctor --offline` subprocess health, and Telegram /pause, /kill,
ApprovalHub callback, and VoiceSafetyGate dispatch against a real WAL SQLite DB,
RiskControlService, TelegramCommandService, and SimulatedBrokerAdapter.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import http.server
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, AsyncIterator
import urllib.request
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import monika.core.paths as core_paths
from monika.application.agent.monitors import process_guardian as pg_mod
from monika.application.agent.task_registry import TaskRegistry
from monika.application.bootstrap import ensure_infra_ports_registered, ensure_risk_ports_registered
from monika.application.execution.execution_service import ExecutionService
from monika.application.orchestrator import entrypoints as ep_mod
from monika.core.security.estop import disarm_estop, is_estop_active
from monika.domain.risk.approval_hub import ApprovalHub, ApprovalStatus
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import RiskState, SystemConfig
from monika.interfaces.telegram.controllers.callback_dispatch import handle_callback_query
from monika.interfaces.telegram.controllers.trading_control import cmd_emergency, cmd_kill, cmd_pause
from monika.interfaces.telegram.voice_safety_gate import VoiceSafetyGate


async def _init_isolated_e2e_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, async_sessionmaker[AsyncSession]]:
    db_file = tmp_path / "phase6b_e2e.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("MONIKA_RUNTIME_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MONIKA_ESTOP_PATH", str(tmp_path / "ESTOP"))
    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(core_paths, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(core_paths, "LOGS_DIR", tmp_path / "logs")
    await db_mod.close_db()
    engine = db_mod.get_engine()
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "_async_session_factory", factory)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", factory)
    monkeypatch.setattr(db_mod, "get_sessionmaker", lambda: factory)
    await db_mod.init_db()

    @asynccontextmanager
    async def _scoped_session() -> AsyncIterator[AsyncSession]:
        async with factory() as sess:
            yield sess

    monkeypatch.setattr("monika.application.services.onboarding_service.OnboardingService.get_session", _scoped_session)
    ensure_infra_ports_registered()
    ensure_risk_ports_registered()
    return engine, factory


class _StubTelegramBot:
    """Minimal Telegram bot host wired to real settings and ExecutionService."""

    def __init__(self, admin_id: int, settings: dict[str, Any], execution_service: Any) -> None:
        self._admin_id = admin_id
        self.settings = settings
        self.execution_service = execution_service
        self._confirm_nonces: dict[str, dict[str, Any]] = {}
        self._chat_agents: dict[Any, Any] = {}
        self._rejected_calls = 0

    def _is_authorized(self, update: Any) -> bool:
        user = getattr(update, "effective_user", None)
        return bool(user and user.id in (self._admin_id, 2002))

    def _is_admin(self, update: Any) -> bool:
        user = getattr(update, "effective_user", None)
        return bool(user and user.id == self._admin_id)

    async def _reject_unauthorized(self, update: Any) -> None:
        self._rejected_calls += 1
        if getattr(update, "message", None):
            await update.message.reply_text("[AKSES DITOLAK] Unauthorized.")

    async def _reject_non_admin(self, update: Any) -> None:
        self._rejected_calls += 1
        if getattr(update, "message", None):
            await update.message.reply_text("[AKSES DITOLAK] Admin only.")


def _make_message_update(user_id: int) -> Any:
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    msg.message_thread_id = None
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id, username=f"user_{user_id}"),
        effective_chat=SimpleNamespace(id=user_id),
        message=msg,
        callback_query=None,
    )


def _make_callback_update(user_id: int, data: str) -> Any:
    query = MagicMock()
    query.data = data
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    query.message = None
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id, username=f"user_{user_id}"),
        effective_chat=SimpleNamespace(id=user_id),
        message=None,
        callback_query=query,
    )


@pytest.mark.asyncio
async def test_daemon_pid_lock_task_registry_and_guardian_http_kill_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PID single-instance lock, TaskRegistry lifecycle, and ProcessGuardian HTTP /health, /kill, /shutdown."""
    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path)
    pid_path = tmp_path / "logs" / "trading_agent.pid"
    monkeypatch.setattr(ep_mod, "PID_FILE", str(pid_path))

    # 1. Single-instance PID lock acquire, conflict fail-closed, and clean release
    assert ep_mod.acquire_single_instance_lock() is True
    assert pid_path.exists()
    assert pid_path.read_text(encoding="utf-8").strip() == str(os.getpid())

    # Simulate another active python process holding the lock -> must fail closed (False)
    fake_other_pid = os.getpid() + 99999
    pid_path.write_text(str(fake_other_pid), encoding="utf-8")
    fake_proc = MagicMock()
    fake_proc.is_running.return_value = True
    fake_proc.name.return_value = "python.exe"
    monkeypatch.setattr("psutil.pid_exists", lambda pid: pid == fake_other_pid)
    monkeypatch.setattr("psutil.Process", lambda pid: fake_proc)
    assert ep_mod.acquire_single_instance_lock() is False

    # Restore current PID and verify clean release
    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    ep_mod.release_single_instance_lock()
    assert not pid_path.exists()

    # 2. TaskRegistry orchestration + health status + graceful shutdown
    TaskRegistry.reset()
    shutdown_event = asyncio.Event()
    registry = TaskRegistry(shutdown_event=shutdown_event)
    finite_done = asyncio.Event()
    loop_started = asyncio.Event()

    async def _finite_job() -> None:
        finite_done.set()

    async def _loop_job() -> None:
        loop_started.set()
        await shutdown_event.wait()

    defn_finite = registry.register("FiniteInit", _finite_job, is_finite=True, is_core=False)
    defn_loop = registry.register("CoreWatcher", _loop_job, is_finite=False, is_core=True)

    t_finite = registry.create_asyncio_task(defn_finite)
    t_loop = registry.create_asyncio_task(defn_loop)
    await asyncio.wait_for(finite_done.wait(), timeout=5.0)
    await asyncio.wait_for(loop_started.wait(), timeout=5.0)
    await asyncio.wait_for(t_finite, timeout=5.0)

    table = registry.get_task_status_table()
    by_name = {row["name"]: row for row in table}
    assert by_name["FiniteInit"]["status"] == "COMPLETED"
    assert by_name["CoreWatcher"]["is_alive"] is True
    assert by_name["CoreWatcher"]["is_core"] is True
    formatted = TaskRegistry.get_formatted_status_table(registry)
    assert "CoreWatcher" in formatted and "[CORE]" in formatted

    shutdown_event.set()
    await asyncio.wait_for(t_loop, timeout=5.0)
    TaskRegistry.reset()

    # 3. ProcessGuardian real HTTP server on ephemeral localhost port
    hb_path = tmp_path / "monika_main.hb"
    hb_path.write_text(str(time.time()), encoding="utf-8")
    stop_flag = threading.Event()

    class _TestGuardianHandler(pg_mod.GuardianRequestHandler):
        primary_pid = os.getpid()  # Same PID ensures handler does not terminate test runner
        shutdown_flag = stop_flag
        stale_threshold = 240.0

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _TestGuardianHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}"
        health_raw = await asyncio.to_thread(lambda: urllib.request.urlopen(f"{base_url}/health", timeout=5).read())
        health = json.loads(health_raw.decode("utf-8"))
        assert health["status"] == "healthy"
        assert health["primary_alive"] is True
        assert health["kill_switch_active"] is False

        # Trigger HTTP POST /kill -> writes kill_switch.flag on disk
        kill_req = urllib.request.Request(f"{base_url}/kill", method="POST", data=b"")
        kill_raw = await asyncio.to_thread(lambda: urllib.request.urlopen(kill_req, timeout=5).read())
        kill_resp = json.loads(kill_raw.decode("utf-8"))
        assert kill_resp["status"] == "killed"
        flag_path = tmp_path / "kill_switch.flag"
        assert flag_path.exists()

        # Financial/HTTP kill flag MUST remain intact (fail-closed)
        assert pg_mod.clear_stale_heartbeat_kill_flag(flag_path) is False
        assert flag_path.exists()

        # HeartbeatStale flag IS safely archived and cleared
        flag_path.write_text(json.dumps({"source": "HeartbeatStale_245s", "active": True}), encoding="utf-8")
        assert pg_mod.clear_stale_heartbeat_kill_flag(flag_path) is True
        assert not flag_path.exists()
        assert (tmp_path / "guardian_restart.json").exists()

        # Graceful HTTP POST /shutdown sets stop_flag
        shut_req = urllib.request.Request(f"{base_url}/shutdown", method="POST", data=b"")
        shut_raw = await asyncio.to_thread(lambda: urllib.request.urlopen(shut_req, timeout=5).read())
        assert json.loads(shut_raw.decode("utf-8"))["status"] == "shutting_down"
        assert stop_flag.is_set()
    finally:
        server.shutdown()
        server.server_close()
        srv_thread.join(timeout=3.0)


@pytest.mark.asyncio
async def test_cli_doctor_offline_subprocess_e2e() -> None:
    """Verify `python -m monika.interfaces.cli.main doctor --offline` exits 0 with SYSTEM HEALTHY."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "monika.interfaces.cli.main",
        "doctor",
        "--offline",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=25.0)
    out = stdout_b.decode("utf-8", errors="replace")
    err = stderr_b.decode("utf-8", errors="replace")
    assert proc.returncode == 0, f"doctor --offline failed (rc={proc.returncode}):\nSTDOUT:\n{out}\nSTDERR:\n{err}"
    assert "SYSTEM HEALTHY" in out


@pytest.mark.asyncio
async def test_telegram_supervision_kill_pause_approval_and_voice_safety_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Telegram /pause, /kill, /emergency, ApprovalHub callbacks, and VoiceSafetyGate against real SQLite + RiskControlService."""
    engine, session_factory = await _init_isolated_e2e_db(tmp_path, monkeypatch)
    disarm_estop()
    ApprovalHub.reset_instance()

    try:
        broker = SimulatedBrokerAdapter(initial_balance=10_000.0)
        broker.set_tick("EURUSD", bid=1.1000, ask=1.1002)
        order_res = await broker.submit_order(
            {
                "symbol": "EURUSD",
                "direction": "buy",
                "volume": 0.10,
                "stop_loss": 1.0950,
                "take_profit": 1.1100,
                "comment": "E2E_TG_OPEN",
            }
        )
        assert order_res.get("success") is True
        assert len(await broker.get_open_positions()) == 1

        settings = {"paper_trading": {"enabled": True}, "trading": {"enabled": True}}
        exec_svc = ExecutionService(settings=settings, broker_adapter=broker, dry_run=True)
        bot = _StubTelegramBot(admin_id=1001, settings=settings, execution_service=exec_svc)

        # 1. Non-admin viewer rejected fail-closed on /pause and /kill
        viewer_upd = _make_message_update(user_id=2002)
        await cmd_pause(bot, viewer_upd, SimpleNamespace(args=["2h", "test"]))
        await cmd_kill(bot, viewer_upd, SimpleNamespace(args=[]))
        assert viewer_upd.message.reply_text.await_count >= 2
        assert is_estop_active() is False

        # 2. Admin /pause generates nonce keyboard -> confirm callback persists pause in real SQLite DB
        admin_pause_upd = _make_message_update(user_id=1001)
        await cmd_pause(bot, admin_pause_upd, SimpleNamespace(args=["2h", "FOMC", "blackout"]))
        markup = admin_pause_upd.message.reply_text.call_args.kwargs["reply_markup"]
        pause_cb_data = markup.inline_keyboard[0][0].callback_data
        assert pause_cb_data.startswith("pause:confirm:")

        cb_pause_upd = _make_callback_update(user_id=1001, data=pause_cb_data)
        await handle_callback_query(bot, cb_pause_upd, SimpleNamespace(args=[]))
        assert "dijeda" in cb_pause_upd.callback_query.edit_message_text.call_args.args[0].lower()

        async with session_factory() as check_sess:
            rs_row = (await check_sess.execute(select(RiskState).order_by(RiskState.id.desc()))).scalars().first()
            assert rs_row is not None and rs_row.trading_paused is True
            assert "fomc blackout" in (rs_row.reason or "").lower()

        # 3. ApprovalHub interactive callback: non-admin blocked, admin approves pending trade token
        hub = ApprovalHub.get_instance()
        req = hub.create_request(
            request_id="tok_e2e_buy_xau",
            symbol="XAUUSD",
            action="BUY",
            details={"lots": 0.10, "sl": 2300.0, "tp": 2360.0},
            ttl_seconds=120.0,
        )
        assert req.status == ApprovalStatus.PENDING

        viewer_appr = _make_callback_update(user_id=2002, data="appr_yes:tok_e2e_buy_xau")
        await handle_callback_query(bot, viewer_appr, SimpleNamespace(args=[]))
        assert hub.get_request("tok_e2e_buy_xau").status == ApprovalStatus.PENDING

        admin_appr = _make_callback_update(user_id=1001, data="appr_yes:tok_e2e_buy_xau")
        await handle_callback_query(bot, admin_appr, SimpleNamespace(args=[]))
        resolved = hub.get_request("tok_e2e_buy_xau")
        assert resolved is not None and resolved.status == ApprovalStatus.APPROVED

        # 4. Admin /kill -> confirm callback -> real RiskControlService + ESTOP + disk flag + broker liquidation
        admin_kill_upd = _make_message_update(user_id=1001)
        await cmd_kill(bot, admin_kill_upd, SimpleNamespace(args=[]))
        kill_markup = admin_kill_upd.message.reply_text.call_args.kwargs["reply_markup"]
        kill_cb_data = kill_markup.inline_keyboard[0][0].callback_data
        assert kill_cb_data.startswith("killswitch:confirm:")

        cb_kill_upd = _make_callback_update(user_id=1001, data=kill_cb_data)
        await handle_callback_query(bot, cb_kill_upd, SimpleNamespace(args=[]))
        assert is_estop_active() is True
        assert (tmp_path / "kill_switch.flag").exists()
        assert len(await broker.get_open_positions()) == 0

        async with session_factory() as check_sess:
            ks_row = (
                await check_sess.execute(select(SystemConfig).where(SystemConfig.key == "kill_switch_active"))
            ).scalar_one_or_none()
            rs_kill = (await check_sess.execute(select(RiskState).order_by(RiskState.id.desc()))).scalars().first()
            assert (ks_row is not None and str(ks_row.value).lower() == "true") or (
                rs_kill is not None and rs_kill.trading_paused is True
            )

        # Also exercise instant /emergency path cleanly
        disarm_estop()
        emerg_upd = _make_message_update(user_id=1001)
        await cmd_emergency(bot, emerg_upd, SimpleNamespace(args=[]))
        assert is_estop_active() is True

        # 5. VoiceSafetyGate deterministic enforcement (never auto-executes, blocks emergency voice controls)
        blocked_ctrl = VoiceSafetyGate.extract_trade_intent("emergency kill switch sekarang")
        assert blocked_ctrl.is_trade_command is True
        assert blocked_ctrl.action == "CONTROL_BLOCKED"
        assert blocked_ctrl.error is not None and "/kill" in blocked_ctrl.error

        question = VoiceSafetyGate.extract_trade_intent("apakah sebaiknya saya buy gold sekarang?")
        assert question.is_trade_command is False

        proposal = VoiceSafetyGate.extract_trade_intent("buy gold 0.10 lot sl 2300 tp 2360")
        assert proposal.is_trade_command is True
        assert proposal.action == "BUY"
        assert proposal.symbol == "XAUUSD"
        assert proposal.lots == pytest.approx(0.10)
    finally:
        disarm_estop()
        ApprovalHub.reset_instance()
        await db_mod.close_db()
